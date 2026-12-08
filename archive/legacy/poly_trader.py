#!/usr/bin/env python3
"""
Polymarket weather settlement-lag LIVE trader (sibling of weather_trader.py for Kalshi).

Same deterministic edge: Polymarket daily temperature markets settle on the Wunderground
daily MAX/MIN for a specific station (named in each market's description, e.g. NYC=KLGA).
Once realized station obs cross a bucket boundary the outcome is guaranteed:
  * DEAD       — high already exceeded the bucket top  -> buy the NO token (pays $1)
  * LOCKED_YES — an "X or higher" bucket already hit X -> buy the YES token (pays $1)
We buy ONE share per such opportunity below $1 and hold to resolution.

Markets are discovered dynamically (gamma-api); the resolution station ICAO is parsed from
each market's description. METAR comes from aviationweather (global, by ICAO). Orders go
through the CLOB via py_clob_client_v2 (FOK). 0 maker fees; small taker fee modeled.

USAGE:
  <venv>/bin/python poly_trader.py            # DRY-RUN (places nothing)
  <venv>/bin/python poly_trader.py --live     # ARMED: real 1-share orders
  options: --interval 30  --margin 1  --maxprice 0.99  --size 1
venv with py_clob_client_v2 + requests:
  /home/chengyou1368/polymarket-bot/kalshi/.venv-cli-trader/bin/python
"""
import argparse, datetime, json, math, os, re, time, uuid
from zoneinfo import ZoneInfo
import requests

HERE = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(HERE, "poly_events.jsonl")
STATE  = os.path.join(HERE, "poly_state.json")
TRADES = os.path.join(HERE, "poly_trades.json")
GAMMA = "https://gamma-api.polymarket.com"
CLOB  = "https://clob.polymarket.com"
AW    = "https://aviationweather.gov/api/data/metar"

# resolution-station ICAO -> IANA tz (cities Polymarket lists for daily temperature)
STATION_TZ = {
    "KLGA":"America/New_York","KORD":"America/Chicago","KLAX":"America/Los_Angeles",
    "KMIA":"America/New_York","KSFO":"America/Los_Angeles",
    "RKSI":"Asia/Seoul","NZWN":"Pacific/Auckland","LEMD":"Europe/Madrid",
    "EGLC":"Europe/London","LFPB":"Europe/Paris","WMKK":"Asia/Kuala_Lumpur",
    "SBGR":"America/Sao_Paulo","MMMX":"America/Mexico_City","RJTT":"Asia/Tokyo",
    "ZGGG":"Asia/Shanghai","RCSS":"Asia/Taipei","EDDM":"Europe/Berlin",
    "WSSS":"Asia/Singapore","ZBAA":"Asia/Shanghai","ZUUU":"Asia/Shanghai",
    "ZGSZ":"Asia/Shanghai","EHAM":"Europe/Amsterdam","ZUCK":"Asia/Shanghai",
    "VHHH":"Asia/Hong_Kong","EFHK":"Europe/Helsinki","ZSPD":"Asia/Shanghai",
    "ZSSS":"Asia/Shanghai","VHHX":"Asia/Hong_Kong",
}
MONTHS = {m:i for i,m in enumerate(
    ["January","February","March","April","May","June","July","August",
     "September","October","November","December"], 1)}

def now_utc(): return datetime.datetime.now(datetime.timezone.utc)
def iso(dt): return dt.isoformat()

def log_event(etype, **data):
    with open(EVENTS, "a") as f:
        f.write(json.dumps({"ts": iso(now_utc()), "type": etype, **data}) + "\n")

def load_json(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception: return default

def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(obj, f, indent=2, default=str)
    os.replace(tmp, path)

def fee_cents(price):  # taker fee per share in cents; conservative crypto-rate 0.07
    return 0.07 * price * (1 - price) * 100

def parse_bucket(title):
    """'82-83°F' / '73°F or below' / '92°F or higher' -> ('rng'|'le'|'ge', lo, hi)."""
    if not title: return None
    t = title.replace("°F", "").replace("°", "").strip()
    m = re.match(r"(\d+)\s*-\s*(\d+)", t)
    if m: return ("rng", int(m.group(1)), int(m.group(2)))
    m = re.match(r"(\d+)\s*or below", t, re.I)
    if m: return ("le", None, int(m.group(1)))
    m = re.match(r"(\d+)\s*or higher", t, re.I)
    if m: return ("ge", int(m.group(1)), None)
    return None

class Discovery:
    """Find open daily-temperature events; parse station/date/buckets."""
    def __init__(self): self.s = requests.Session()

    def search(self, q):
        try:
            r = self.s.get(f"{GAMMA}/public-search", params={"q": q, "limit_per_type": 60}, timeout=30)
            return r.json().get("events", [])
        except Exception: return []

    def events(self):
        seen, out = set(), []
        for q in ("Highest temperature", "Lowest temperature"):
            for e in self.search(q):
                title = e.get("title", "")
                if "temperature in" not in title.lower(): continue
                if e.get("slug") in seen: continue
                seen.add(e.get("slug")); out.append(e)
        return out

    def detail(self, slug):
        try:
            r = self.s.get(f"{GAMMA}/events", params={"slug": slug}, timeout=30).json()
            return r[0] if r else None
        except Exception: return None

def parse_event(e):
    """Return dict(city,is_low,date,station,tz,markets[]) or None."""
    title = e.get("title", "")
    m = re.match(r"(Highest|Lowest) temperature in (.+?) on (\w+) (\d+)", title)
    if not m: return None
    is_low = m.group(1).lower() == "lowest"
    city = m.group(2); mon = MONTHS.get(m.group(3)); day = int(m.group(4))
    ym = re.search(r"-(\d{4})$", e.get("slug", "")); year = int(ym.group(1)) if ym else now_utc().year
    if not mon: return None
    try: mdate = datetime.date(year, mon, day)
    except Exception: return None
    return {"city": city, "is_low": is_low, "date": mdate, "title": title, "slug": e.get("slug")}

def station_from_desc(desc):
    u = re.search(r"wunderground\.com/\S+?/([A-Z]{4})\b", desc or "")
    return u.group(1) if u else None

class Metar:
    def __init__(self): self.s = requests.Session(); self.s.headers["User-Agent"]="poly-weather-trader"
    def day_obs(self, icao, tz, target_date):
        """Return dict for target_date: temps list, ext_max/min, latest, n. None if no obs."""
        try:
            obs = self.s.get(AW, params={"ids": icao, "format": "json", "hours": 30, "taf": "false"}, timeout=30).json()
        except Exception: return None
        z = ZoneInfo(tz); temps = []
        for o in obs:
            t = o.get("temp"); ts = o.get("obsTime")
            if t is None or ts is None: continue
            dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).astimezone(z)
            if dt.date() == target_date:
                temps.append((dt, round(t * 9 / 5 + 32)))
        if not temps: return None
        temps.sort(); fs = [f for _, f in temps]
        return {"temps": temps, "ext_max": max(fs), "ext_min": min(fs),
                "latest_dt": temps[-1][0], "latest_F": temps[-1][1], "n": len(fs)}

def evaluate_lock(kind, lo, hi, obs, is_low, min_margin):
    if not obs: return None, "no_obs", None
    ext = obs["ext_min"] if is_low else obs["ext_max"]
    fs = [f for _, f in obs["temps"]]
    if is_low:   # settlement low <= observed min
        if kind == "le" and hi is not None and ext <= hi: return "LOCKED_YES", hi - ext, sum(f <= hi for f in fs)
        if kind in ("rng", "ge") and lo is not None and ext < lo: return "DEAD_NO", lo - ext, sum(f < lo for f in fs)
    else:        # settlement high >= observed max
        if kind == "ge" and lo is not None and ext >= lo: return "LOCKED_YES", ext - lo, sum(f >= lo for f in fs)
        if kind in ("rng", "le") and hi is not None and ext > hi: return "DEAD_NO", ext - hi, sum(f > hi for f in fs)
    return None, "not_locked", None

class PolyTrader:
    def __init__(self, args):
        self.args = args
        self.disc = Discovery(); self.metar = Metar(); self.s = requests.Session()
        self.trades = load_json(TRADES, {})
        self.tick_n = 0
        self._client = None

    # ---- CLOB read ----
    def best_ask(self, token_id):
        """Return (ask_price, ask_size) for a token, or (None,None)."""
        try:
            b = self.s.get(f"{CLOB}/book", params={"token_id": token_id}, timeout=20).json()
            asks = b.get("asks", [])
            if not asks: return None, None
            best = min(asks, key=lambda x: float(x["price"]))
            return float(best["price"]), float(best["size"])
        except Exception: return None, None

    # ---- order placement (lazy SDK) ----
    def client(self):
        if self._client is not None: return self._client
        from py_clob_client_v2 import ApiCreds, ClobClient
        key = os.environ["POLYMARKET_PRIVATE_KEY"]; key = key if key.startswith("0x") else "0x"+key
        kw = {"host": CLOB, "chain_id": int(os.getenv("POLYMARKET_CHAIN_ID","137")), "key": key}
        funder = os.getenv("POLYMARKET_ADDRESS") or os.getenv("POLYMARKET_FUNDER")
        if funder:
            from py_clob_client_v2 import SignatureTypeV2 as ST
            kw["signature_type"] = int(ST.POLY_1271); kw["funder"] = funder
        if os.getenv("CLOB_API_KEY") and os.getenv("CLOB_SECRET") and os.getenv("CLOB_PASS_PHRASE"):
            creds = ApiCreds(api_key=os.environ["CLOB_API_KEY"], api_secret=os.environ["CLOB_SECRET"],
                             api_passphrase=os.environ["CLOB_PASS_PHRASE"])
        else:
            auth = ClobClient(**kw)
            try: creds = auth.derive_api_key()
            except Exception: creds = auth.create_api_key()
        self._client = ClobClient(**kw, creds=creds)
        return self._client

    def place(self, token_id, price, size, tick="0.01"):
        from py_clob_client_v2 import OrderArgs, OrderType, PartialCreateOrderOptions, Side
        return self.client().create_and_post_order(
            order_args=OrderArgs(token_id=token_id, price=float(price), side=Side.BUY, size=float(size)),
            options=PartialCreateOrderOptions(tick_size=str(tick)), order_type=OrderType.FOK)

    # ---- settlement reconcile ----
    def reconcile(self):
        for key, tr in self.trades.items():
            if tr.get("settled") or tr.get("status") not in ("FILLED",): continue
            d = self.disc.detail(tr["slug"])
            if not d: continue
            mk = [m for m in d.get("markets", []) if m.get("groupItemTitle") == tr["bucket"]]
            if not mk: continue
            m = mk[0]
            if not (m.get("closed") or m.get("umaResolutionStatus") == "resolved"): continue
            try: yes_res = float(json.loads(m["outcomePrices"])[0])
            except Exception: continue
            won = (yes_res >= 0.99) if tr["own_side"] == "yes" else (yes_res <= 0.01)
            price = tr["price"]
            tr["settled"] = True; tr["won"] = bool(won)
            tr["pnl_usd"] = round((1 - price if won else -price) * tr["size"] - tr.get("fee_usd", 0), 4)
            tr["settled_ts"] = iso(now_utc())
            log_event("settlement", key=key, won=tr["won"], pnl_usd=tr["pnl_usd"])
        save_json(TRADES, self.trades)

    def tick(self):
        self.tick_n += 1; t0 = now_utc()
        log_event("tick_start", tick=self.tick_n, mode="LIVE" if self.args.live else "DRY")
        snap = {"updated": iso(t0), "tick": self.tick_n, "mode": "LIVE" if self.args.live else "DRY-RUN",
                "params": {"margin_F": self.args.margin, "max_price": self.args.maxprice, "size": self.args.size},
                "events": [], "monitored": [], "errors": []}
        for e in self.disc.events():
            pe = parse_event(e)
            if not pe: continue
            d = self.disc.detail(pe["slug"])
            if not d or not d.get("markets"): continue
            desc = d["markets"][0].get("description", "")
            station = station_from_desc(desc)
            tz = STATION_TZ.get(station)
            if not station or not tz:
                snap["errors"].append(f"{pe['city']}: station/tz unknown ({station})"); continue
            obs = self.metar.day_obs(station, tz, pe["date"])
            ext = (obs["ext_min"] if pe["is_low"] else obs["ext_max"]) if obs else None
            snap["events"].append({"city": pe["city"], "kind": "LOW" if pe["is_low"] else "HIGH",
                                   "date": str(pe["date"]), "station": station, "obs_ext": ext,
                                   "n_obs": obs["n"] if obs else 0})
            for m in d["markets"]:
                bt = m.get("groupItemTitle") or ""
                bk = parse_bucket(bt)
                if not bk: continue
                kind, lo, hi = bk
                lock, marg, support = evaluate_lock(kind, lo, hi, obs, pe["is_low"], self.args.margin)
                mon = {"city": pe["city"], "date": str(pe["date"]), "bucket": bt, "station": station,
                       "obs_ext": ext, "lock": lock, "margin": marg, "support_obs": support,
                       "decision": None, "reason": None}
                if lock is None:
                    mon["decision"] = "monitor"; mon["reason"] = marg
                    snap["monitored"].append(mon); continue
                toks = m.get("clobTokenIds")
                toks = json.loads(toks) if isinstance(toks, str) else toks
                own_side = "yes" if lock == "LOCKED_YES" else "no"
                token_id = toks[0] if own_side == "yes" else toks[1]
                ask, asz = self.best_ask(token_id)
                mon["own_side"] = own_side; mon["ask"] = ask; mon["ask_size"] = asz
                key = f"{pe['slug']}|{bt}"
                if ask is None:
                    mon["decision"] = "skip"; mon["reason"] = "no_ask_liquidity"
                elif key in self.trades:
                    mon["decision"] = "skip"; mon["reason"] = "already_traded"
                elif marg < self.args.margin:
                    mon["decision"] = "skip"; mon["reason"] = f"margin {marg}<{self.args.margin}"
                elif ask > self.args.maxprice:
                    mon["decision"] = "skip"; mon["reason"] = f"ask {ask}>{self.args.maxprice}"
                else:
                    edge = (1 - ask) * 100
                    fee = fee_cents(ask)
                    net = edge - fee
                    mon["edge_c"] = round(edge, 2); mon["fee_c"] = round(fee, 3); mon["net_c"] = round(net, 2)
                    if net <= 0:
                        mon["decision"] = "skip"; mon["reason"] = f"net {net:.2f}c<=0"
                    elif asz < self.args.size:
                        mon["decision"] = "skip"; mon["reason"] = f"ask_size {asz}<{self.args.size}"
                    else:
                        mon["decision"] = "TRADE"
                        mon["reason"] = f"GUARANTEED {lock} margin={marg}F; buy {own_side}@{ask} edge={edge:.1f}c net={net:.1f}c"
                        self.execute(key, pe, bt, own_side, token_id, ask, lock, marg, support, ext)
                snap["monitored"].append(mon)
        self.reconcile()
        snap["trades"] = list(self.trades.values())
        n_lock = sum(1 for x in snap["monitored"] if x["lock"])
        n_fire = sum(1 for x in snap["monitored"] if x["decision"] == "TRADE")
        save_json(STATE, snap)
        log_event("tick_end", tick=self.tick_n, n_markets=len(snap["monitored"]),
                  n_locked=n_lock, n_fired=n_fire, elapsed_s=round((now_utc()-t0).total_seconds(),1))
        print(f"[{t0:%H:%M:%S}] tick {self.tick_n} mode={'LIVE' if self.args.live else 'DRY'} "
              f"events={len(snap['events'])} markets={len(snap['monitored'])} locked={n_lock} "
              f"fired={n_fire} trades_total={len(self.trades)}", flush=True)

    def execute(self, key, pe, bucket, own_side, token_id, ask, lock, marg, support, ext):
        rec = {"key": key, "slug": pe["slug"], "city": pe["city"], "date": str(pe["date"]),
               "bucket": bucket, "own_side": own_side, "token_id": token_id, "price": ask,
               "size": self.args.size, "edge_usd": round((1-ask)*self.args.size, 4),
               "fee_usd": round(fee_cents(ask)/100*self.args.size, 5), "lock_type": lock,
               "margin_F": marg, "support_obs": support, "obs_ext": ext,
               "intended_ts": iso(now_utc()), "mode": "LIVE" if self.args.live else "DRY", "settled": False}
        log_event("trade_decision", **rec)
        if not self.args.live:
            rec["status"] = "DRY_RUN"; self.trades[key] = rec; save_json(TRADES, self.trades)
            print(f"   DRY would buy {own_side}@{ask} {pe['city']} {bucket} (net {(1-ask)*100-fee_cents(ask):.1f}c)", flush=True)
            return
        try:
            resp = self.place(token_id, ask, self.args.size)
            resp = resp if isinstance(resp, dict) else {"response": str(resp)}
            status = str(resp.get("status", "")).lower()
            filled = float(resp.get("size_matched") or 0) or (self.args.size if status == "matched" else 0)
            rec["order_id"] = resp.get("id") or resp.get("order_id")
            rec["raw"] = resp
            if filled >= self.args.size:
                rec["status"] = "FILLED"; self.trades[key] = rec; save_json(TRADES, self.trades)
                print(f"   *** LIVE bought {own_side}@{ask} {pe['city']} {bucket} id={rec['order_id']}", flush=True)
            else:
                rec["status"] = "UNFILLED"; log_event("order_unfilled", key=key, response=resp)
                print(f"   FOK unfilled {pe['city']} {bucket}: {resp.get('status')}", flush=True)
        except Exception as ex:
            rec["status"] = "ERROR"; rec["error"] = f"{type(ex).__name__}: {ex}"
            log_event("order_error", key=key, error=rec["error"])
            print(f"   !!! ORDER ERROR {pe['city']} {bucket}: {ex}", flush=True)

    def run(self):
        log_event("startup", mode="LIVE" if self.args.live else "DRY", params=vars(self.args))
        print(f"poly_trader started mode={'LIVE' if self.args.live else 'DRY-RUN'} "
              f"interval={self.args.interval}s margin={self.args.margin}F maxprice={self.args.maxprice}", flush=True)
        while True:
            try: self.tick()
            except Exception as ex:
                log_event("tick_fatal", error=repr(ex)); print("TICK FATAL:", repr(ex), flush=True)
            if self.args.once: break
            time.sleep(self.args.interval)

def load_env():
    p = os.path.join(HERE, ".env")
    if not os.path.exists(p): return
    raw = open(p).read()
    mk = re.search(r"KALSHI_PRIVATE_KEY=(-----BEGIN[^\n]*PRIVATE KEY-----.*?-----END[^\n]*PRIVATE KEY-----)", raw, re.DOTALL)
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("KALSHI_PRIVATE_KEY="): continue
        if "=" in line:
            k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.split(" #")[0].strip())

def main():
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--interval", type=int, default=30)
    ap.add_argument("--margin", type=int, default=1)
    ap.add_argument("--maxprice", type=float, default=0.99)
    ap.add_argument("--size", type=int, default=1)
    ap.add_argument("--once", action="store_true")
    PolyTrader(ap.parse_args()).run()

if __name__ == "__main__":
    main()
