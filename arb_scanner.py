#!/usr/bin/env python3
"""Kalshi cross-bucket arbitrage scanner + live trader.

Detects buy-all / sell-all arb across weather temperature buckets.
Executes immediately when net-after-fee profit > MIN_NET_C.
Logs every scan to arb_log.jsonl; writes current state to arb_state.json.
Trades logged to arb_trades.jsonl.

  python3 arb_scanner.py [--interval 10] [--min-net 5] [--dry-run]
"""
import argparse, datetime, json, os, time, uuid
from collections import defaultdict
from kalshi_auth import Kalshi

HERE       = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "arb_state.json")
LOG_PATH   = os.path.join(HERE, "arb_log.jsonl")
TRADES_PATH= os.path.join(HERE, "arb_trades.jsonl")

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)

def ts():
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")

FEE_RATE = 0.07  # Kalshi taker fee: 7% × p × (1-p) per contract

def fee_cents(yes_c):
    return FEE_RATE * yes_c * (100 - yes_c) / 100

def series_key(ticker):
    parts = ticker.split("-")
    return parts[0], parts[1]

# Seed list — used on first run and as fallback
_SEED_SERIES = [
    "KXHIGHNY","KXHIGHCHI","KXHIGHLAX","KXHIGHDEN","KXHIGHMIA","KXHIGHAUS",
    "KXHIGHPHIL","KXHIGHTNOLA","KXHIGHTHOU","KXHIGHTATL","KXHIGHTDAL","KXHIGHTDC",
    "KXHIGHTLV","KXHIGHTMIN","KXHIGHTOKC","KXHIGHTPHX","KXHIGHTSATX","KXHIGHTSEA",
    "KXHIGHTSFO","KXHIGHTBOS",
    "KXLOWTBOS","KXLOWTNYC","KXLOWTCHI","KXLOWTDC","KXLOWTLAX","KXLOWTMIA",
    "KXLOWTSFO","KXLOWTSEA","KXLOWTPHX",
    # added after discovery
    "KXLOWTDAL","KXLOWTDEN","KXLOWTHOU","KXLOWTLV","KXLOWTMIN",
    "KXLOWTNOLA","KXLOWTOKC","KXLOWTPHIL","KXLOWTSATX",
]

# Pattern that identifies a daily high/low temperature series (excludes snow/rain/misc)
import re
_TEMP_RE = re.compile(r'^KX(HIGH|LOWT|HIGHT|LOW)[A-Z]{2,6}$')

def discover_series(k):
    """Fetch all KX series from Kalshi, return those matching temp pattern."""
    try:
        resp = k.req("GET", "/series", params={"limit": 1000})
        all_tickers = [s["ticker"] for s in resp.get("series", [])]
        found = [t for t in all_tickers if _TEMP_RE.match(t)]
        return sorted(set(found) | set(_SEED_SERIES))
    except Exception:
        return list(_SEED_SERIES)

def fetch_all_markets(k, series_list):
    out = []
    for series in series_list:
        try:
            ms = k.req("GET", "/markets",
                       params={"series_ticker": series, "status": "open", "limit": 200}).get("markets", [])
            out.extend(ms)
        except Exception:
            pass
    return out

def scan(k, series_list):
    markets = fetch_all_markets(k, series_list)
    groups = defaultdict(list)
    for m in markets:
        ticker = m.get("ticker", "")
        if not ticker.startswith("KX"):
            continue
        try:
            yb  = round(float(m.get("yes_bid_dollars") or 0) * 100)
            ya  = round(float(m.get("yes_ask_dollars") or 0) * 100)
            ybs = float(m.get("yes_bid_size_fp") or 0)
            yas = float(m.get("yes_ask_size_fp") or 0)
        except (TypeError, ValueError):
            continue
        subtitle = m.get("subtitle") or m.get("title") or ""
        groups[series_key(ticker)].append({
            "ticker": ticker, "sub": subtitle,
            "bid": yb, "ask": ya, "bid_size": ybs, "ask_size": yas,
        })

    opps = []
    for (series, date_code), contracts in groups.items():
        buy_liquid  = [c for c in contracts if c["ask"] > 0 and c["ask"] < 100 and c["ask_size"] > 1]
        sell_liquid = [c for c in contracts if c["bid"] > 0 and c["bid_size"] > 1]

        buy_arb  = (100 - sum(c["ask"] for c in buy_liquid))  if len(buy_liquid)  == len(contracts) else -999
        sell_arb = (sum(c["bid"] for c in sell_liquid) - 100) if len(sell_liquid) == len(contracts) else -999

        best = max(buy_arb, sell_arb)
        if best <= 0:
            continue

        arb_type = "BUY_ALL" if buy_arb >= sell_arb else "SELL_ALL"
        legs = buy_liquid if arb_type == "BUY_ALL" else sell_liquid
        total_fees = sum(fee_cents(c["ask"] if arb_type == "BUY_ALL" else c["bid"]) for c in legs)
        net_c = round(best - total_fees, 2)
        opps.append({
            "series": series, "date_code": date_code,
            "type": arb_type, "arb_c": best,
            "fees_c": round(total_fees, 2), "net_c": net_c,
            "sum_ask": sum(c["ask"] for c in contracts),
            "sum_bid": sum(c["bid"] for c in contracts),
            "n": len(legs),
            "contracts": sorted(legs, key=lambda c: c["ask"] if arb_type == "BUY_ALL" else c["bid"], reverse=True),
        })

    opps.sort(key=lambda o: o["net_c"], reverse=True)
    return opps, len(markets)

def execute_arb(k, opp, dry_run):
    """Place one FOK order per leg. Returns fill summary dict."""
    arb_type = opp["type"]
    side = "bid" if arb_type == "BUY_ALL" else "ask"
    fills, errors = [], []

    for c in opp["contracts"]:
        price_c = c["ask"] if arb_type == "BUY_ALL" else c["bid"]
        body = {
            "ticker": c["ticker"],
            "client_order_id": uuid.uuid4().hex,
            "side": side,
            "count": "1.00",
            "price": f"{price_c / 100:.4f}",
            "time_in_force": "fill_or_kill",
            "self_trade_prevention_type": "taker_at_cross",
        }
        if dry_run:
            fills.append({"ticker": c["ticker"], "price_c": price_c, "status": "DRY"})
            continue
        try:
            resp = k.req("POST", "/portfolio/events/orders", json=body)
            filled = float(resp.get("fill_count", 0) or 0)
            fill_price = resp.get("average_fill_price")
            actual_c = round(float(fill_price) * 100, 1) if fill_price else None
            status = "FILLED" if filled >= 1 else "UNFILLED"
            fills.append({"ticker": c["ticker"], "price_c": price_c,
                          "fill_c": actual_c, "status": status,
                          "order_id": resp.get("order_id", "")})
        except Exception as e:
            errors.append({"ticker": c["ticker"], "error": str(e)})

    n_filled = sum(1 for f in fills if f["status"] in ("FILLED", "DRY"))
    total_paid = sum(f.get("fill_c") or f.get("price_c", 0) for f in fills if f["status"] in ("FILLED", "DRY"))
    return {
        "ts": ts(), "series": opp["series"], "date_code": opp["date_code"],
        "type": arb_type, "arb_c": opp["arb_c"], "fees_c": opp["fees_c"],
        "net_c": opp["net_c"], "dry_run": dry_run,
        "n_legs": len(opp["contracts"]), "n_filled": n_filled,
        "total_paid_c": round(total_paid, 1),
        "fills": fills, "errors": errors,
        "complete": n_filled == len(opp["contracts"]) and not errors,
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=10)
    ap.add_argument("--min-net",  type=float, default=5.0)
    ap.add_argument("--dry-run",  action="store_true")
    args = ap.parse_args()

    k = Kalshi()
    scan_n = 0
    traded = set()  # (series, date_code) already entered this session

    mode = "DRY-RUN" if args.dry_run else "LIVE"

    # Discover series once at startup, re-discover every 6 hours (2160 scans at 10s)
    series_list = discover_series(k)
    series_refresh_at = 2160
    print(f"arb_scanner started  mode={mode}  interval={args.interval}s  "
          f"min_net={args.min_net}¢  series={len(series_list)}  log={LOG_PATH}", flush=True)

    while True:
        scan_n += 1
        t0 = now_utc()
        t = ts()
        trade_results = []

        # Refresh series list periodically
        if scan_n % series_refresh_at == 0:
            series_list = discover_series(k)
            print(f"  series list refreshed: {len(series_list)} series", flush=True)

        try:
            opps, n_markets = scan(k, series_list)
            err = None
        except Exception as e:
            opps, n_markets, err = [], 0, str(e)

        # Fire on any opportunity above threshold not already entered
        for opp in opps:
            key = (opp["series"], opp["date_code"])
            if opp["net_c"] > args.min_net and key not in traded:
                print(f"  TRADE {opp['series']}/{opp['date_code']} {opp['type']} "
                      f"net={opp['net_c']}¢  [{mode}]", flush=True)
                result = execute_arb(k, opp, args.dry_run)
                trade_results.append(result)
                if result["complete"]:
                    traded.add(key)
                    print(f"  → complete  paid={result['total_paid_c']}¢  "
                          f"fills={result['n_filled']}/{result['n_legs']}", flush=True)
                else:
                    print(f"  → INCOMPLETE  filled={result['n_filled']}/{result['n_legs']}  "
                          f"errors={result['errors']}", flush=True)
                with open(TRADES_PATH, "a") as f:
                    f.write(json.dumps(result) + "\n")

        summary = f"[{t}] scan={scan_n} markets={n_markets} arbs={len(opps)} trades={len(trade_results)}"
        if opps:
            top = opps[0]
            summary += f"  best={top['series']}/{top['date_code']} net={top['net_c']}¢"
        if err:
            summary += f"  ERROR={err}"
        print(summary, flush=True)

        log_entry = {"ts": t, "scan": scan_n, "markets": n_markets,
                     "opps": opps, "trades": trade_results}
        if err:
            log_entry["error"] = err
        with open(LOG_PATH, "a") as f:
            f.write(json.dumps(log_entry) + "\n")

        with open(STATE_PATH, "w") as f:
            json.dump({"ts": t, "scan": scan_n, "markets": n_markets,
                       "opps": opps, "trades_session": len(traded),
                       "error": err, "mode": mode, "n_series": len(series_list),
                       "interval_s": args.interval, "min_net_c": args.min_net}, f)

        elapsed = (now_utc() - t0).total_seconds()
        time.sleep(max(1, args.interval - elapsed))

if __name__ == "__main__":
    main()
