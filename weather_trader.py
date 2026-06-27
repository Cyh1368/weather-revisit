#!/usr/bin/env python3
"""
Kalshi weather settlement-lag LIVE trader.

STRATEGY (deterministic edge — NOT a forecast):
  Kalshi daily-temperature buckets settle on the NWS Climatological Report (Daily) =
  the day's MAX (or MIN) in whole degrees F. The CLI daily max is ALWAYS >= the rounded
  hourly METAR max (it catches between-ob peaks and rounds up), so:
    * a bucket the realized obs has already EXCEEDED  -> guaranteed to resolve NO  (own NO)
    * an "X or above" bucket the obs has already HIT  -> guaranteed to resolve YES (own YES)
  When such a contract is still buyable below 100c, that residual is risk-free edge
  (validated: 0 dangerous settlements in 147 city-days). We buy ONE contract per such
  opportunity and hold to settlement.

SAFETY:
  * Only acts on a bucket locked with >= MIN_MARGIN_F degrees of slack (bad-tick guard).
  * Buys at most 1 contract per ticker, ever (dedup via state).
  * Default DRY-RUN. Pass --live to actually place orders.
  * Logs every observation and decision to events.jsonl + state.json + trades.json.

USAGE:
  python3 weather_trader.py            # dry-run (logs intended trades, places nothing)
  python3 weather_trader.py --live     # ARMED: places real 1-contract orders
  options: --interval 30  --margin 1  --maxprice 99
"""
import argparse, datetime, json, math, os, re, sys, time, uuid
from zoneinfo import ZoneInfo
import requests
from kalshi_auth import Kalshi

HERE = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(HERE, "events.jsonl")
STATE  = os.path.join(HERE, "state.json")
TRADES = os.path.join(HERE, "trades.json")
NWS_TXT = "https://tgftp.nws.noaa.gov/data/observations/metar/stations/{icao}.TXT"  # raw NWS, ~0s lag
AW_HIST  = "https://aviationweather.gov/api/data/metar"  # historical backfill (hours>1)

# series -> (ICAO settlement station, IANA tz, is_low_temp)
# Station = "K" + the NWS CLI `issuedby` code from each series' settlement source
# (NYC is the exception: CLI NYC = Central Park = KNYC, not an airport).
CITY = {
    # --- daily HIGH temperature ---
    "KXHIGHNY":    ("KNYC", "America/New_York",    False),
    "KXHIGHCHI":   ("KMDW", "America/Chicago",     False),
    "KXHIGHLAX":   ("KLAX", "America/Los_Angeles", False),
    "KXHIGHDEN":   ("KDEN", "America/Denver",      False),
    "KXHIGHMIA":   ("KMIA", "America/New_York",    False),
    "KXHIGHAUS":   ("KAUS", "America/Chicago",     False),
    "KXHIGHPHIL":  ("KPHL", "America/New_York",    False),
    "KXHIGHTNOLA": ("KMSY", "America/Chicago",     False),
    "KXHIGHTHOU":  ("KHOU", "America/Chicago",     False),
    "KXHIGHTATL":  ("KATL", "America/New_York",    False),
    "KXHIGHTDAL":  ("KDFW", "America/Chicago",     False),
    "KXHIGHTDC":   ("KDCA", "America/New_York",    False),
    "KXHIGHTLV":   ("KLAS", "America/Los_Angeles", False),
    "KXHIGHTMIN":  ("KMSP", "America/Chicago",     False),
    "KXHIGHTOKC":  ("KOKC", "America/Chicago",     False),
    "KXHIGHTPHX":  ("KPHX", "America/Phoenix",     False),
    "KXHIGHTSATX": ("KSAT", "America/Chicago",     False),
    "KXHIGHTSEA":  ("KSEA", "America/Los_Angeles", False),
    "KXHIGHTSFO":  ("KSFO", "America/Los_Angeles", False),
    "KXHIGHTBOS":  ("KBOS", "America/New_York",    False),
    # --- daily LOW temperature ---
    "KXLOWTBOS":   ("KBOS", "America/New_York",    True),
    "KXLOWTNYC":   ("KNYC", "America/New_York",    True),
    "KXLOWTCHI":   ("KMDW", "America/Chicago",     True),
    "KXLOWTDC":    ("KDCA", "America/New_York",    True),
    "KXLOWTLAX":   ("KLAX", "America/Los_Angeles", True),
    "KXLOWTMIA":   ("KMIA", "America/New_York",    True),
    "KXLOWTSFO":   ("KSFO", "America/Los_Angeles", True),
    "KXLOWTSEA":   ("KSEA", "America/Los_Angeles", True),
    "KXLOWTPHX":   ("KPHX", "America/Phoenix",     True),
}
MONTHS = {1:'JAN',2:'FEB',3:'MAR',4:'APR',5:'MAY',6:'JUN',7:'JUL',8:'AUG',9:'SEP',10:'OCT',11:'NOV',12:'DEC'}

def now_utc(): return datetime.datetime.now(datetime.timezone.utc)
def iso(dt): return dt.isoformat()

def log_event(etype, **data):
    rec = {"ts": iso(now_utc()), "type": etype, **data}
    with open(EVENTS, "a") as f:
        f.write(json.dumps(rec) + "\n")
    return rec

def load_json(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception:
        return default

def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(obj, f, indent=2, default=str)
    os.replace(tmp, path)

def fee_cents(price_cents):
    """Kalshi trading fee per contract, in cents (continuous, not whole-cent rounded)."""
    p = price_cents / 100.0
    return 0.07 * p * (1 - p) * 100

def parse_bucket(sub):
    """Parse a yes_sub_title into ('ge'|'le'|'rng', lo, hi)."""
    if not sub: return None
    s = sub.replace("°", "").strip()
    m = re.match(r"(\d+)\s*or above", s)
    if m: return ("ge", int(m.group(1)), None)
    m = re.match(r"(\d+)\s*or below", s)
    if m: return ("le", None, int(m.group(1)))
    m = re.match(r"(\d+)\s*to\s*(\d+)", s)
    if m: return ("rng", int(m.group(1)), int(m.group(2)))
    return None

class MetarFeed:
    """Fetches recent METAR and exposes per-(station,date) running extreme of integer-F temps."""
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "weather-trader research"

    @staticmethod
    def _parse_tgroup(raw):
        """Extract temp °C (tenths precision) from METAR T-group e.g. T02610133 → 26.1."""
        for tok in raw.split():
            if len(tok) == 9 and tok[0] == "T" and tok[1] in "01" and tok[5] in "01":
                sign = -1 if tok[1] == "1" else 1
                return sign * int(tok[2:5]) / 10.0
        return None

    @staticmethod
    def _parse_nws_txt(text):
        """Parse raw NWS .TXT file → (obs_dt_utc, temp_C) or raise."""
        lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
        if len(lines) < 2:
            raise ValueError("unexpected NWS TXT format")
        # Line 0: "YYYY/MM/DD HH:MM"
        obs_dt = datetime.datetime.strptime(lines[0], "%Y/%m/%d %H:%M").replace(
            tzinfo=datetime.timezone.utc)
        raw = lines[1]
        t = MetarFeed._parse_tgroup(raw)
        if t is None:
            raise ValueError(f"no T-group in: {raw}")
        return obs_dt, t, raw

    def fetch(self, icao, tz):
        """Return dict: local_date -> {'temps':[(dt,F)], 'ext_max':int, 'ext_min':int,
        'latest_dt':dt, 'latest_F':int, 'n':int}.

        Strategy: fetch current obs from raw NWS .TXT (zero propagation lag), then
        backfill today's history from aviationweather.gov so the daily extreme is accurate."""
        z = ZoneInfo(tz)
        by = {}

        # 1) Historical backfill via aviationweather.gov (hours=30 gives today + yesterday)
        try:
            r = self.s.get(AW_HIST,
                           params={"ids": icao, "format": "json", "hours": 30, "taf": "false"},
                           timeout=20)
            r.raise_for_status()
            for o in r.json():
                t = o.get("temp"); ts = o.get("obsTime")
                if t is None or ts is None: continue
                dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).astimezone(z)
                F = int(t * 9 / 5 + 32 + 0.5)
                d = dt.date()
                by.setdefault(d, {"temps": []})["temps"].append((dt, F))
        except Exception:
            pass  # backfill failed; raw obs below still runs

        # 2) Current obs from raw NWS .TXT — zero propagation lag, overwrites stale API entry
        for attempt in range(3):
            try:
                r = self.s.get(NWS_TXT.format(icao=icao), timeout=10)
                r.raise_for_status()
                obs_dt, t_c, _ = MetarFeed._parse_nws_txt(r.text)
                F = int(t_c * 9 / 5 + 32 + 0.5)
                dt = obs_dt.astimezone(z)
                d = dt.date()
                by.setdefault(d, {"temps": []})
                # replace any existing entry at this exact minute
                by[d]["temps"] = [(x, f) for x, f in by[d]["temps"] if x != dt]
                by[d]["temps"].append((dt, F))
                break
            except Exception as e:
                if attempt == 2: raise
                time.sleep(1)

        for d, v in by.items():
            v["temps"].sort()
            fs = [f for _, f in v["temps"]]
            v["ext_max"] = max(fs); v["ext_min"] = min(fs); v["n"] = len(fs)
            v["latest_dt"] = v["temps"][-1][0]; v["latest_F"] = v["temps"][-1][1]
        return by

def evaluate_lock(kind, lo, hi, day_obs, is_low, min_margin):
    """Given parsed bucket + a day's obs dict, decide if it's GUARANTEED.
    Returns (lock_type, margin, support_count) or (None, margin_int, None).
    margin is always numeric: positive = degrees of lock slack, negative/zero = degrees away from locking."""
    if not day_obs:
        return None, None, None
    ext = day_obs["ext_min"] if is_low else day_obs["ext_max"]
    fs = [f for _, f in day_obs["temps"]]
    if is_low:
        # low temp: settlement low <= observed min always (continuous min / round-down)
        if kind == "le" and hi is not None:
            margin = hi - ext  # positive when locked (ext<=hi), negative when not
            if ext <= hi:
                return "LOCKED_YES", margin, sum(1 for f in fs if f <= hi)
            return None, margin, None
        if kind in ("rng", "ge") and lo is not None:
            margin = lo - ext  # positive when locked (ext<lo), negative when not
            if ext < lo:
                return "DEAD_NO", margin, sum(1 for f in fs if f < lo)
            return None, margin, None
    else:
        # high temp: settlement high >= observed max always (continuous max / round-up)
        if kind == "ge" and lo is not None:
            margin = ext - lo  # positive when locked (ext>=lo), negative when not
            if ext >= lo:
                return "LOCKED_YES", margin, sum(1 for f in fs if f >= lo)
            return None, margin, None
        if kind in ("rng", "le") and hi is not None:
            margin = ext - hi  # positive when locked (ext>hi), negative when not
            if ext > hi:
                return "DEAD_NO", margin, sum(1 for f in fs if f > hi)
            return None, margin, None
    return None, None, None

class Trader:
    def __init__(self, args):
        self.args = args
        self.k = Kalshi()
        self.feed = MetarFeed()
        self.trades = load_json(TRADES, {})   # ticker -> trade record
        self.tick_n = 0
        self._locked_since = {}  # ticker -> ISO timestamp when lock first detected

    # ---------- orders ----------
    def place_order(self, ticker, own_side, yes_leg_cents):
        """Buy 1 contract of own_side ('yes'|'no') via the Kalshi V2 endpoint.
        Price is ALWAYS quoted on the YES leg (in dollars):
          own 'yes' -> side='bid', buy YES at yes_leg_cents (= the yes_ask)
          own 'no'  -> side='ask', sell YES at yes_leg_cents (= the yes_bid) == buy NO at 1-price
        fill_or_kill: take the guaranteed contract now or nothing (never rests)."""
        side = "bid" if own_side == "yes" else "ask"
        body = {"ticker": ticker, "client_order_id": uuid.uuid4().hex, "side": side,
                "count": "1.00", "price": f"{yes_leg_cents/100:.4f}",
                "time_in_force": "fill_or_kill", "self_trade_prevention_type": "taker_at_cross"}
        log_event("order_request", ticker=ticker, body=body)
        resp = self.k.req("POST", "/portfolio/events/orders", json=body)
        log_event("order_response", ticker=ticker, response=resp)
        return resp

    # ---------- settlement reconciliation ----------
    def reconcile(self):
        for tk, tr in self.trades.items():
            if tr.get("settled"): continue
            if tr.get("status") not in ("FILLED", "PLACED"): continue
            try:
                m = self.k.req("GET", f"/markets/{tk}")["market"]
            except Exception as e:
                log_event("reconcile_error", ticker=tk, error=str(e)); continue
            if m.get("status") in ("settled", "finalized") and m.get("result") in ("yes", "no"):
                result = m["result"]
                won = (result == tr["own_side"])
                price = tr["price_cents"]
                fee = tr.get("fee_cents_est", fee_cents(price))
                pnl = (100 - price - fee) if won else (-price - fee)
                tr["settled"] = True; tr["result"] = result; tr["won"] = won
                tr["pnl_cents"] = round(pnl, 3)
                tr["settled_ts"] = iso(now_utc())
                log_event("settlement", ticker=tk, result=result, won=won, pnl_cents=tr["pnl_cents"])
        save_json(TRADES, self.trades)

    # ---------- main tick ----------
    def tick(self):
        self.tick_n += 1
        t0 = now_utc()
        log_event("tick_start", tick=self.tick_n, mode="LIVE" if self.args.live else "DRY")
        try:
            bal = self.k.balance()
        except Exception as e:
            bal = {"error": str(e)}; log_event("balance_error", error=str(e))
        snapshot = {"updated": iso(t0), "tick": self.tick_n,
                    "mode": "LIVE" if self.args.live else "DRY-RUN",
                    "balance_dollars": bal.get("balance_dollars"),
                    "params": {"margin_F": self.args.margin, "max_price_c": self.args.maxprice,
                               "interval_s": self.args.interval},
                    "stations": [], "monitored": [], "errors": []}

        for series, (icao, tz, is_low) in CITY.items():
            # 1) fresh METAR
            try:
                by = self.feed.fetch(icao, tz)
            except Exception as e:
                snapshot["errors"].append(f"{series} metar: {e}")
                log_event("metar_error", series=series, error=str(e)); continue

            latest_day = max(by) if by else None
            if latest_day:
                d = by[latest_day]
                age_min = round((t0 - d["latest_dt"].astimezone(datetime.timezone.utc)).total_seconds() / 60, 1)
                snapshot["stations"].append({
                    "series": series, "station": icao, "kind": "LOW" if is_low else "HIGH",
                    "date": str(latest_day), "ext": (d["ext_min"] if is_low else d["ext_max"]),
                    "latest_F": d["latest_F"], "n_obs": d["n"], "latest_ob_age_min": age_min})

            # 2) fresh market prices
            try:
                ms = self.k.req("GET", "/markets",
                                params={"series_ticker": series, "status": "open", "limit": 200}).get("markets", [])
            except Exception as e:
                snapshot["errors"].append(f"{series} markets: {e}")
                log_event("markets_error", series=series, error=str(e)); continue

            for m in ms:
                tk = m["ticker"]
                code = tk.split("-")[1]
                try:
                    yy = 2000 + int(code[:2]); mm = [k for k, v in MONTHS.items() if v == code[2:5]][0]
                    mdate = datetime.date(yy, mm, int(code[5:]))
                except Exception:
                    continue
                day_obs = by.get(mdate)
                bk = parse_bucket(m.get("yes_sub_title") or "")
                if not bk:
                    continue
                kind, lo, hi = bk
                lock_type, margin_or_reason, support = evaluate_lock(kind, lo, hi, day_obs, is_low, self.args.margin)
                yb = round(float(m.get("yes_bid_dollars") or 0) * 100)
                ya = round(float(m.get("yes_ask_dollars") or 0) * 100)

                if lock_type is not None:
                    if tk not in self._locked_since:
                        self._locked_since[tk] = now_utc().isoformat()
                else:
                    self._locked_since.pop(tk, None)

                mon = {"ticker": tk, "sub": m.get("yes_sub_title"), "date": str(mdate),
                       "yes_bid": yb, "yes_ask": ya,
                       "obs_ext": (day_obs["ext_min"] if (day_obs and is_low) else day_obs["ext_max"]) if day_obs else None,
                       "lock": lock_type, "margin": margin_or_reason, "support_obs": support,
                       "locked_at": self._locked_since.get(tk),
                       "decision": None, "reason": None}

                if lock_type is None:
                    # For not-locked contracts, show the expected buy side/price only when
                    # the market has already pre-priced it near the lock value (buy@ > 90).
                    # This avoids showing misleading prices for the "active" bucket
                    # (where the temperature currently sits and YES is correctly priced high).
                    if is_low:
                        exp_side = "yes" if kind == "le" else "no"
                    else:
                        exp_side = "yes" if kind == "ge" else "no"
                    exp_price = ya if exp_side == "yes" else (100 - yb)
                    if exp_price > 90:
                        mon.update({"own_side": exp_side, "buy_price": exp_price})
                    mon["decision"] = "monitor"
                    mon["reason"] = "no_obs" if margin_or_reason is None else "not_locked"
                    snapshot["monitored"].append(mon); continue

                margin = margin_or_reason
                if lock_type == "LOCKED_YES":
                    own_side, buy_price = "yes", ya
                else:
                    own_side, buy_price = "no", (100 - yb)
                edge = 100 - buy_price
                fee = fee_cents(buy_price)
                net = edge - fee
                mon.update({"own_side": own_side, "buy_price": buy_price,
                            "edge_c": edge, "fee_c": round(fee, 3), "net_c": round(net, 3)})

                locked_since_iso = self._locked_since.get(tk)
                locked_for_s = 0
                if locked_since_iso:
                    locked_since_dt = datetime.datetime.fromisoformat(locked_since_iso)
                    locked_for_s = (now_utc() - locked_since_dt).total_seconds()
                mon["locked_for_s"] = round(locked_for_s)

                # ---- decision gates ----
                if tk in self.trades:
                    mon["decision"] = "skip"; mon["reason"] = "already_traded"
                elif margin < self.args.margin:
                    mon["decision"] = "skip"; mon["reason"] = f"margin {margin}<{self.args.margin}"
                elif buy_price > self.args.maxprice:
                    mon["decision"] = "skip"; mon["reason"] = f"price {buy_price}>{self.args.maxprice}"
                elif buy_price >= 100 or buy_price < 1:
                    mon["decision"] = "skip"; mon["reason"] = f"no_liquidity (price {buy_price})"
                elif net <= 0:
                    mon["decision"] = "skip"; mon["reason"] = f"net {net:.2f}c<=0"
                else:
                    mon["decision"] = "TRADE"
                    mon["reason"] = (f"GUARANTEED {lock_type} margin={margin}F support={support}obs; "
                                     f"buy {own_side}@{buy_price}c edge={edge}c net={net:.2f}c")
                    self._execute(tk, m, own_side, buy_price, edge, fee, net, lock_type, margin, support, day_obs, is_low)

                snapshot["monitored"].append(mon)

        self.reconcile()
        snapshot["trades"] = list(self.trades.values())
        n_trade = sum(1 for x in snapshot["monitored"] if x["decision"] == "TRADE")
        n_lock = sum(1 for x in snapshot["monitored"] if x["lock"])
        save_json(STATE, snapshot)
        log_event("tick_end", tick=self.tick_n, n_markets=len(snapshot["monitored"]),
                  n_locked=n_lock, n_trades_fired=n_trade,
                  elapsed_s=round((now_utc() - t0).total_seconds(), 1))
        print(f"[{t0:%H:%M:%S}] tick {self.tick_n} mode={'LIVE' if self.args.live else 'DRY'} "
              f"markets={len(snapshot['monitored'])} locked={n_lock} fired={n_trade} "
              f"bal={bal.get('balance_dollars')} trades_total={len(self.trades)}", flush=True)

    def _execute(self, tk, m, own_side, buy_price, edge, fee, net, lock_type, margin, support, day_obs, is_low):
        rec = {"ticker": tk, "sub": m.get("yes_sub_title"), "own_side": own_side,
               "price_cents": buy_price, "edge_cents": edge, "fee_cents_est": round(fee, 3),
               "net_cents_est": round(net, 3), "lock_type": lock_type, "margin_F": margin,
               "support_obs": support, "obs_ext": (day_obs["ext_min"] if is_low else day_obs["ext_max"]),
               "intended_ts": iso(now_utc()), "mode": "LIVE" if self.args.live else "DRY",
               "settled": False}
        log_event("trade_decision", **rec)
        if not self.args.live:
            rec["status"] = "DRY_RUN"
            self.trades[tk] = rec
            save_json(TRADES, self.trades)
            print(f"   DRY would buy {own_side}@{buy_price}c {tk} (net {net:.2f}c)", flush=True)
            return
        # YES-leg price for V2: own yes -> buy at yes_ask; own no -> sell at yes_bid (=100-buy_price)
        yes_leg = buy_price if own_side == "yes" else (100 - buy_price)
        try:
            resp = self.place_order(tk, own_side, yes_leg)
            rec["order_id"] = resp.get("order_id")
            filled = float(resp.get("fill_count", 0) or 0)
            rec["status"] = "FILLED" if filled >= 1 else "UNFILLED"
            if resp.get("average_fill_price") is not None:
                rec["fill_price_cents"] = round(float(resp["average_fill_price"]) * 100, 2)
            if resp.get("average_fee_paid") is not None:
                rec["fee_cents_actual"] = round(float(resp["average_fee_paid"]) * 100, 4)
            if filled >= 1:
                # only filled trades dedup the ticker; FOK-unfilled may retry next tick
                self.trades[tk] = rec
                save_json(TRADES, self.trades)
                print(f"   *** LIVE bought {own_side}@{buy_price}c {tk} fee={rec.get('fee_cents_actual')}c "
                      f"order={rec.get('order_id')}", flush=True)
            else:
                log_event("order_unfilled", ticker=tk, response=resp)
                print(f"   FOK unfilled {tk} (liquidity gone) — will retry next tick", flush=True)
        except Exception as e:
            err = str(e)
            # FOK insufficient volume = liquidity gone, not a real error — retry next tick
            if "fill_or_kill_insufficient_resting_volume" in err:
                log_event("order_unfilled", ticker=tk, error=err)
                print(f"   FOK unfilled {tk} (no resting volume) — will retry next tick", flush=True)
            else:
                rec["status"] = "ERROR"; rec["error"] = err
                self.trades[tk] = rec
                save_json(TRADES, self.trades)
                log_event("order_error", ticker=tk, error=err)
                print(f"   !!! ORDER ERROR {tk}: {err}", flush=True)

    def _sleep_until_next_tick(self):
        """Sleep until the next interval-second boundary UTC."""
        now = now_utc()
        interval = self.args.interval
        total_secs = now.minute * 60 + now.second + now.microsecond / 1e6
        wait = interval - (total_secs % interval)
        if wait < 2:
            wait += interval
        target = now + datetime.timedelta(seconds=wait)
        unit = f"{interval}s" if interval < 60 else f"{interval//60}min"
        print(f"  sleeping {wait:.0f}s until {target.strftime('%H:%M:%S')} UTC (every {unit})", flush=True)
        time.sleep(max(wait, 1))

    def run(self):
        log_event("startup", mode=("LIVE" if self.args.live else "DRY"),
                  params=vars(self.args), cities=list(CITY))
        print(f"weather_trader started  mode={'LIVE' if self.args.live else 'DRY-RUN'}  "
              f"interval={self.args.interval}s  margin={self.args.margin}F  maxprice={self.args.maxprice}c", flush=True)
        while True:
            try:
                self.tick()
            except Exception as e:
                log_event("tick_fatal", error=repr(e))
                print("TICK FATAL:", repr(e), flush=True)
            if self.args.once: break
            self._sleep_until_next_tick()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="ARM: place real 1-contract orders")
    ap.add_argument("--interval", type=int, default=30, help="seconds between ticks (default 30)")
    ap.add_argument("--margin", type=int, default=1, help="min degrees F of lock slack (bad-tick guard)")
    ap.add_argument("--maxprice", type=int, default=99, help="max buy price in cents")
    ap.add_argument("--once", action="store_true", help="single tick then exit")
    Trader(ap.parse_args()).run()

if __name__ == "__main__":
    main()
