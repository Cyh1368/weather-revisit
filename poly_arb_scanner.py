#!/usr/bin/env python3
"""Polymarket cross-outcome arbitrage scanner.

Scans all negRisk (mutually-exclusive MECE) events on Polymarket every N minutes.
For each event group, computes:
  BUY_ALL arb:  sum(yes_ask) < 100¢  → buy YES on every outcome → net = 100 - sum - fees
  SELL_ALL arb: sum(yes_bid) > 100¢  → sell YES (buy NO) on every → net = sum - 100 - fees

Polymarket fee structure (taker-only, maker = 0):
  sports:    3% of trade value
  politics:  4%
  crypto:    7%
  default:   4%

Logs every scan to poly_arb_log.jsonl; state to poly_arb_state.json.
If net arb > --min-net (default 10¢), attempts live trade via CLOB API.

Usage:
  python3 poly_arb_scanner.py [--interval 600] [--min-net 10] [--dry-run]
"""
import argparse, datetime, json, math, os, time, uuid
import requests

HERE       = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "poly_arb_state.json")
LOG_PATH   = os.path.join(HERE, "poly_arb_log.jsonl")
TRADES_PATH= os.path.join(HERE, "poly_arb_trades.jsonl")

GAMMA_API  = "https://gamma-api.polymarket.com"
CLOB_API   = "https://clob.polymarket.com"

# Taker fee by fee_type string (fraction, not percent)
FEE_RATES = {
    "sports_fees_v2": 0.03,
    "sports_fees":    0.03,
    "politics_fees":  0.04,
    "crypto_fees_v2": 0.07,
    "crypto_fees":    0.07,
    "mentions_fees":  0.04,
}
DEFAULT_FEE = 0.04

MIN_LIQUIDITY_USD = 500   # skip events with < $500 total liquidity
MIN_MARKETS       = 3     # need at least 3 outcomes to be a real MECE set

# True MECE markets (exactly one outcome wins) have sum_bid ≈ 90-105¢.
# Stacked/cumulative/nested structures have sum_bid >> 100¢ (e.g. 300-1800¢).
# Filter: sum_bid must be in [60, 130] for both BUY_ALL and SELL_ALL to count.
MECE_SUM_MAX = 130  # cents — above this = stacked structure, not real arb
MECE_SUM_MIN =  60  # cents — below this = extreme tail coverage

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)

def ts():
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")

def get_fee_rate(markets):
    """Infer fee rate from first market with a feeType."""
    for m in markets:
        ft = m.get("feeType") or ""
        if ft in FEE_RATES:
            return FEE_RATES[ft], ft
    return DEFAULT_FEE, "default"

def parse_yes_price(m):
    """Return YES price in cents (0-100) or None."""
    try:
        prices = json.loads(m.get("outcomePrices") or "[]")
        if prices:
            return round(float(prices[0]) * 100, 2)
    except Exception:
        pass
    return None

def parse_yes_bid(m):
    """Return YES best bid in cents."""
    try:
        v = m.get("bestBid")
        if v is not None:
            return round(float(v) * 100, 2)
    except Exception:
        pass
    # fall back to outcomePrices[0] as proxy
    return parse_yes_price(m)

def parse_yes_ask(m):
    """Return YES best ask in cents."""
    try:
        v = m.get("bestAsk")
        if v is not None:
            return round(float(v) * 100, 2)
    except Exception:
        pass
    return parse_yes_price(m)

def fetch_all_neg_risk_events(session):
    """Page through gamma-api events filtered to negRisk=True with liquidity."""
    events = []
    offset = 0
    limit  = 100
    while True:
        try:
            r = session.get(f"{GAMMA_API}/events", params={
                "limit": limit, "active": "true", "negRisk": "true",
                "order": "volume", "ascending": "false", "offset": offset,
            }, timeout=30)
            r.raise_for_status()
            batch = r.json()
        except Exception as e:
            print(f"  [fetch_events] offset={offset} error: {e}", flush=True)
            break
        if not batch:
            break
        events.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return events

def scan(session):
    """Return list of arb opportunities across all Polymarket negRisk events."""
    events = fetch_all_neg_risk_events(session)
    opps = []

    for ev in events:
        liq = float(ev.get("liquidity") or 0)
        if liq < MIN_LIQUIDITY_USD:
            continue
        markets = ev.get("markets") or []
        # Only keep markets that have pricing data and are accepting orders
        priced = [m for m in markets
                  if parse_yes_price(m) is not None and float(m.get("liquidity") or 0) > 0]
        if len(priced) < MIN_MARKETS:
            continue

        fee_rate, fee_type = get_fee_rate(priced)

        asks = [parse_yes_ask(m) or parse_yes_price(m) for m in priced]
        bids = [parse_yes_bid(m) or parse_yes_price(m) for m in priced]
        sum_ask = round(sum(asks), 2)
        sum_bid = round(sum(bids), 2)

        buy_gross  = round(100 - sum_ask, 2)
        sell_gross = round(sum_bid - 100, 2)
        best_gross = max(buy_gross, sell_gross)
        if best_gross <= 0:
            continue

        # Sanity check 1: true MECE sum_bid must be near 100¢.
        # Stacked/cumulative structures have sum_bid >> 100 (false positives).
        arb_type = "BUY_ALL" if buy_gross >= sell_gross else "SELL_ALL"

        if not (MECE_SUM_MIN <= sum_bid <= MECE_SUM_MAX):
            continue
        # Sanity check 2: for BUY_ALL, sum_ask must be > 85¢.
        # If sum_ask << 100¢, most probability lives in unlisted outcomes — buying
        # all listed legs doesn't guarantee winning one (e.g. "oil hits $X by date"
        # with only 23 of infinite possible price buckets listed).
        if arb_type == "BUY_ALL" and sum_ask < 85:
            continue
        # Fee on BUY_ALL: fee_rate × price × (1-price) per leg (like Kalshi)? No —
        # Polymarket charges fee_rate × amount_paid per share.
        # BUY_ALL at sum_ask: fee = sum(fee_rate × ask_i) for each leg
        legs_for_fee = [a/100 for a in asks] if arb_type == "BUY_ALL" else [b/100 for b in bids]
        total_fees_c = round(sum(fee_rate * p * 100 for p in legs_for_fee), 2)
        net_c = round(best_gross - total_fees_c, 2)

        # Build leg details (top 10 by price, descending)
        legs = sorted([{
            "question": m.get("groupItemTitle") or m.get("question","")[:60],
            "ask": parse_yes_ask(m) or parse_yes_price(m),
            "bid": parse_yes_bid(m) or parse_yes_price(m),
            "liq": round(float(m.get("liquidity") or 0)),
            "conditionId": m.get("conditionId",""),
            "token_id": (json.loads(m.get("clobTokenIds") or "[]") or [None])[0],
            "accepting_orders": m.get("acceptingOrders", False),
        } for m in priced], key=lambda x: x["ask"], reverse=True)

        opps.append({
            "event_id": ev.get("id"),
            "event_title": ev.get("title",""),
            "category": ev.get("category") or fee_type,
            "type": arb_type,
            "arb_c": best_gross,
            "fees_c": total_fees_c,
            "net_c": net_c,
            "fee_rate_pct": round(fee_rate * 100, 1),
            "sum_ask": sum_ask,
            "sum_bid": sum_bid,
            "n": len(priced),
            "liq_usd": round(liq),
            "legs": legs[:15],
        })

    opps.sort(key=lambda o: o["net_c"], reverse=True)
    return opps, len(events)

def execute_arb(opp, dry_run):
    """Attempt to buy YES on every leg via Polymarket CLOB. Returns fill summary."""
    # Trading on Polymarket requires a funded wallet and py-clob-client setup.
    # Without wallet credentials available in this env, we log the intent.
    if dry_run:
        return {"status": "DRY_RUN", "event": opp["event_title"], "net_c": opp["net_c"],
                "legs": len(opp["legs"])}
    # Check if py_clob_client_v2 is importable
    try:
        from py_clob_client.client import ClobClient
        # If we get here, the client is available. However, executing requires a
        # funded wallet key. For now, log and skip.
        return {"status": "NO_WALLET_KEY", "note": "Set POLY_PRIVATE_KEY env to enable live trading"}
    except ImportError:
        return {"status": "NO_CLOB_CLIENT",
                "note": "pip install py-clob-client in venv to enable live trading"}

def compare_with_kalshi():
    """Read latest Kalshi arb state for side-by-side comparison."""
    try:
        s = json.load(open(os.path.join(HERE, "arb_state.json")))
        opps = s.get("opps") or []
        best = opps[0] if opps else None
        return {
            "scan": s.get("scan"),
            "ts": s.get("ts"),
            "n_opps": len(opps),
            "best_net_c": best["net_c"] if best else None,
            "best_event": f"{best['series']}/{best['date_code']} {best['type']}" if best else None,
        }
    except Exception:
        return {}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=600, help="scan interval seconds (default 600 = 10min)")
    ap.add_argument("--min-net",  type=float, default=10.0, help="min net cents to place trade")
    ap.add_argument("--dry-run",  action="store_true")
    args = ap.parse_args()

    mode = "DRY-RUN" if args.dry_run else "LIVE"
    session = requests.Session()
    session.headers["User-Agent"] = "poly-arb-scanner research"

    scan_n = 0
    print(f"poly_arb_scanner started  mode={mode}  interval={args.interval}s  "
          f"min_net={args.min_net}¢  log={LOG_PATH}", flush=True)

    while True:
        scan_n += 1
        t0 = now_utc()
        t  = ts()
        trade_results = []
        err = None

        try:
            opps, n_events = scan(session)
        except Exception as e:
            opps, n_events, err = [], 0, str(e)

        kalshi = compare_with_kalshi()

        # Fire on any opportunity above threshold
        for opp in opps:
            if opp["net_c"] >= args.min_net:
                print(f"  TRADE {opp['event_title'][:50]} {opp['type']} "
                      f"net={opp['net_c']}¢  [{mode}]", flush=True)
                result = execute_arb(opp, args.dry_run)
                result["event_id"] = opp["event_id"]
                result["ts"] = t
                trade_results.append(result)
                with open(TRADES_PATH, "a") as f:
                    f.write(json.dumps(result) + "\n")

        # Build summary line
        best = opps[0] if opps else None
        summary = (f"[{t}] scan={scan_n} events={n_events} arbs={len(opps)}"
                   f" trades={len(trade_results)}")
        if best:
            summary += f"  best={best['event_title'][:40]} net={best['net_c']}¢"
        if err:
            summary += f"  ERROR={err}"

        # Compare vs Kalshi
        k_best = kalshi.get("best_net_c")
        if k_best is not None:
            poly_best = best["net_c"] if best else -99
            winner = "POLY" if poly_best > k_best else "KALSHI"
            summary += f"  vs_kalshi={k_best}¢ → {winner} wins"
        print(summary, flush=True)

        log_entry = {"ts": t, "scan": scan_n, "n_events": n_events,
                     "opps": opps, "trades": trade_results, "kalshi": kalshi}
        if err:
            log_entry["error"] = err
        with open(LOG_PATH, "a") as f:
            f.write(json.dumps(log_entry) + "\n")

        with open(STATE_PATH, "w") as f:
            json.dump({"ts": t, "scan": scan_n, "n_events": n_events,
                       "opps": opps, "trades_session": len(trade_results),
                       "error": err, "mode": mode,
                       "interval_s": args.interval, "min_net_c": args.min_net,
                       "kalshi": kalshi}, f)

        elapsed = (now_utc() - t0).total_seconds()
        wait = max(5, args.interval - elapsed)
        print(f"  scan took {elapsed:.1f}s, sleeping {wait:.0f}s", flush=True)
        time.sleep(wait)

if __name__ == "__main__":
    main()
