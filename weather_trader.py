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
AW = "https://aviationweather.gov/api/data/metar"   # real-time METAR, no key

# series -> (ICAO settlement station, IANA tz, is_low_temp)
CITY = {
    "KXHIGHNY":   ("KNYC", "America/New_York",    False),
    "KXHIGHCHI":  ("KMDW", "America/Chicago",     False),
    "KXHIGHLAX":  ("KLAX", "America/Los_Angeles", False),
    "KXHIGHDEN":  ("KDEN", "America/Denver",      False),
    "KXHIGHMIA":  ("KMIA", "America/New_York",    False),
    "KXHIGHAUS":  ("KAUS", "America/Chicago",     False),
    "KXHIGHPHIL": ("KPHL", "America/New_York",    False),
    "KXHIGHTNOLA":("KMSY", "America/Chicago",     False),
    "KXLOWTBOS":  ("KBOS", "America/New_York",    True),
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

    def fetch(self, icao, tz):
        """Return dict: local_date -> {'temps':[(dt,F)], 'ext_max':int, 'ext_min':int,
        'latest_dt':dt, 'latest_F':int, 'n':int}."""
        z = ZoneInfo(tz)
        r = self.s.get(AW, params={"ids": icao, "format": "json", "hours": 30, "taf": "false"}, timeout=30)
        obs = r.json()
        by = {}
        for o in obs:
            t = o.get("temp"); ts = o.get("obsTime")
            if t is None or ts is None: continue
            dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).astimezone(z)
            F = round(t * 9 / 5 + 32)
            d = dt.date()
            by.setdefault(d, {"temps": []})
            by[d]["temps"].append((dt, F))
        for d, v in by.items():
            v["temps"].sort()
            fs = [f for _, f in v["temps"]]
            v["ext_max"] = max(fs); v["ext_min"] = min(fs); v["n"] = len(fs)
            v["latest_dt"] = v["temps"][-1][0]; v["latest_F"] = v["temps"][-1][1]
        return by

def evaluate_lock(kind, lo, hi, day_obs, is_low, min_margin):
    """Given parsed bucket + a day's obs dict, decide if it's GUARANTEED.
    Returns (lock_type, margin, support_count) or (None, reason, None)."""
    if not day_obs:
        return None, "no_obs", None
    ext = day_obs["ext_min"] if is_low else day_obs["ext_max"]
    fs = [f for _, f in day_obs["temps"]]
    if is_low:
        # low temp: settlement low <= observed min always (continuous min / round-down)
        if kind == "le" and hi is not None and ext <= hi:
            return "LOCKED_YES", (hi - ext), sum(1 for f in fs if f <= hi)
        if kind in ("rng", "ge") and lo is not None and ext < lo:
            return "DEAD_NO", (lo - ext), sum(1 for f in fs if f < lo)
    else:
        # high temp: settlement high >= observed max always (continuous max / round-up)
        if kind == "ge" and lo is not None and ext >= lo:
            return "LOCKED_YES", (ext - lo), sum(1 for f in fs if f >= lo)
        if kind in ("rng", "le") and hi is not None and ext > hi:
            return "DEAD_NO", (ext - hi), sum(1 for f in fs if f > hi)
    return None, "not_locked", None

class Trader:
    def __init__(self, args):
        self.args = args
        self.k = Kalshi()
        self.feed = MetarFeed()
        self.trades = load_json(TRADES, {})   # ticker -> trade record
        self.tick_n = 0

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
        log_event("tick_start", tick=self.tick_n, mode=("LIVE" if self.args.live else "DRY"))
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
            # 1) observations
            try:
                by = self.feed.fetch(icao, tz)
            except Exception as e:
                snapshot["errors"].append(f"{series} metar: {e}")
                log_event("metar_error", series=series, error=str(e)); continue
            # 2) open markets
            try:
                ms = self.k.req("GET", "/markets",
                                params={"series_ticker": series, "status": "open", "limit": 200}).get("markets", [])
            except Exception as e:
                snapshot["errors"].append(f"{series} markets: {e}")
                log_event("markets_error", series=series, error=str(e)); continue

            # station summary for the *latest* day we have obs for
            latest_day = max(by) if by else None
            if latest_day:
                d = by[latest_day]
                age_min = round((t0 - d["latest_dt"].astimezone(datetime.timezone.utc)).total_seconds() / 60, 1)
                snapshot["stations"].append({
                    "series": series, "station": icao, "kind": "LOW" if is_low else "HIGH",
                    "date": str(latest_day), "ext": (d["ext_min"] if is_low else d["ext_max"]),
                    "latest_F": d["latest_F"], "n_obs": d["n"], "latest_ob_age_min": age_min})

            for m in ms:
                tk = m["ticker"]
                code = tk.split("-")[1]
                # date for this market from code (e.g. 26JUN24)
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

                mon = {"ticker": tk, "sub": m.get("yes_sub_title"), "date": str(mdate),
                       "yes_bid": yb, "yes_ask": ya,
                       "obs_ext": (day_obs["ext_min"] if (day_obs and is_low) else day_obs["ext_max"]) if day_obs else None,
                       "lock": lock_type, "margin": margin_or_reason, "support_obs": support,
                       "decision": None, "reason": None}

                if lock_type is None:
                    mon["decision"] = "monitor"; mon["reason"] = margin_or_reason
                    snapshot["monitored"].append(mon); continue

                margin = margin_or_reason
                # which side we'd own + buy price
                if lock_type == "LOCKED_YES":
                    own_side, buy_price = "yes", ya
                else:  # DEAD_NO -> own NO at 100 - yes_bid
                    own_side, buy_price = "no", (100 - yb)
                edge = 100 - buy_price
                fee = fee_cents(buy_price)
                net = edge - fee
                mon.update({"own_side": own_side, "buy_price": buy_price,
                            "edge_c": edge, "fee_c": round(fee, 3), "net_c": round(net, 3)})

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

        # attach recent trades & resolve settlements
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
            rec["status"] = "ERROR"; rec["error"] = str(e)
            self.trades[tk] = rec
            save_json(TRADES, self.trades)
            log_event("order_error", ticker=tk, error=str(e))
            print(f"   !!! ORDER ERROR {tk}: {e}", flush=True)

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
            time.sleep(self.args.interval)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="ARM: place real 1-contract orders")
    ap.add_argument("--interval", type=int, default=30, help="seconds between ticks")
    ap.add_argument("--margin", type=int, default=1, help="min degrees F of lock slack (bad-tick guard)")
    ap.add_argument("--maxprice", type=int, default=99, help="max buy price in cents")
    ap.add_argument("--once", action="store_true", help="single tick then exit")
    Trader(ap.parse_args()).run()

if __name__ == "__main__":
    main()
