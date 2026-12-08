#!/usr/bin/env python3
"""Backtest the weak-arm exit thresholds (AUTO_EXIT_ARM_WEAK_C, AUTO_EXIT_ARM_OBS_GAP_F,
AUTO_EXIT_STOP_WEAK) over past days by replaying the REAL exit engine.

For one day (env REPLAY_DATE, data staged in data/replay/ via
scripts/replay_day.sh <date> --no-serve):
  - positions = every NO contract that appeared in
    data/history/portfolio_history/portfolio_<date>.jsonl for that day's markets,
    held counterfactually from first appearance until the simulated rule exits
    (or settlement) — the actual historical exit is ignored,
  - every 10 minutes: rebuild live_dashboard.STATE at T (replayer.load_state_at),
    inject the positions, build_payload(now=T), then run
    live_dashboard.evaluate_position_exits once per (c, gap, stop) combo with the
    constants monkeypatched and a per-combo _EXIT_ARMS store,
  - exits fill at held-side price minus SLIPPAGE; unexited positions settle at the
    final-tick quote (NO = 1 if final YES mid < 0.5).

Writes JSON per day; aggregate with backtest_exit_report.py.
Usage:  REPLAY_DATE=2026-07-03 python3 backtest_exit_params.py
"""
import os, sys, json, csv, datetime, itertools, types, time as _time
from datetime import timezone

DATE = os.environ["REPLAY_DATE"]
import replayer as R                       # loads the staged day at import
import live_dashboard as L
import dashboard as dash

UTC = timezone.utc
SLIPPAGE = 0.02                            # exit fill = side_price - this (FAK into bid)
TICK_MIN = 10
C_LIST    = [0.05, 0.10, 0.15, 0.20, 0.30, None]   # None = band arm disabled
GAP_LIST  = [0.5, 1.0, 1.5, 2.0, 3.0, None]        # None = obs arm disabled
STOP_LIST = [0.03, 0.05, 0.08]

SERIES_TO_ICAO = {s: ic for ic, s in dash.ICAO_TO_SERIES.items()}


def _tick_date(tk):
    """'KXHIGHPHIL-26JUL03-B103.5' -> '2026-07-03' (None if unparseable)."""
    try:
        d = tk.split("-")[1]
        return datetime.datetime.strptime(d, "%y%b%d").strftime("%Y-%m-%d")
    except (IndexError, ValueError):
        return None


def load_entries():
    """NO entries for DATE's markets from the portfolio archive.
    entry ts = first appearance; qty/cost = the snapshot where |fp| peaked."""
    path = os.path.join("data", "history", "portfolio_history", f"portfolio_{DATE}.jsonl")
    ent = {}
    if not os.path.exists(path):
        return ent
    for line in open(path):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        ts = datetime.datetime.fromisoformat(rec["ts_utc"])
        for p in rec.get("positions", []):
            tk, fp = p.get("ticker", ""), p.get("fp", 0)
            if fp >= 0 or _tick_date(tk) != DATE or not tk.startswith("KXHIGH"):
                continue
            qty, cost = abs(fp), float(p.get("exposure", 0) or 0)
            e = ent.get(tk)
            if e is None:
                ent[tk] = {"ticker": tk, "entry_ts": ts.timestamp(), "qty": qty, "cost": cost}
            elif qty > e["qty"]:
                e["qty"], e["cost"] = qty, cost
    return ent


def settle_no(ticker):
    """NO settlement value from the day's final quotes (1 if YES mid < 0.5).
    A single tick holds only the markets refreshed at that instant, so walk the
    last ticks backwards until the ticker shows up."""
    for dt in reversed(R.TICKS_DT[-60:]):
        for r in R.PRICES.rows_at_or_before(dt):
            if r["ticker"] == ticker:
                try:
                    mid = (float(r["yes_bid_c"]) + float(r["yes_ask_c"])) / 200.0
                except ValueError:
                    return None, None
                return (1.0 if mid < 0.5 else 0.0), mid
    return None, None


def main():
    entries = load_entries()
    # only stations with a MADIS 5-min series this day can be modeled (the
    # temp5min persist bug wiped non-west-coast stations on some days)
    have = {ic for _, ic, _ in R.TEMP5}
    entries = {tk: e for tk, e in entries.items()
               if SERIES_TO_ICAO.get(tk.split("-")[0]) in have}
    if not entries:
        json.dump({"date": DATE, "positions": []}, sys.stdout)
        return
    combos = [(c, g, s) for c, g, s in itertools.product(C_LIST, GAP_LIST, STOP_LIST)
              if not (c is None and g is None)]
    key = lambda c: f"c={c[0]}|gap={c[1]}|stop={c[2]}"
    arms = {key(c): {} for c in combos}                 # per-combo _EXIT_ARMS store
    exits = {key(c): {} for c in combos}                # ticker -> exit record
    icaos = sorted({SERIES_TO_ICAO.get(tk.split("-")[0]) for tk in entries} - {None})

    t0 = max(R.TICKS_DT[0].timestamp(), min(e["entry_ts"] for e in entries.values()))
    t1 = R.TICKS_DT[-1].timestamp()
    n_ticks = 0
    T = t0
    while T <= t1:
        Tdt = datetime.datetime.fromtimestamp(T, UTC)
        R.load_state_at(Tdt)
        with L.LOCK:
            L.STATE["positions"] = [
                {"ticker": e["ticker"], "fp": -e["qty"], "exposure": e["cost"]}
                for e in entries.values() if e["entry_ts"] <= T]
            L.STATE["last_positions"] = T
        # freshness checks (_station_declining) must see the replay clock, not wall time
        L.time = types.SimpleNamespace(time=lambda T=T: T, sleep=_time.sleep)
        try:
            payload = L.build_payload(now=Tdt, peaks=R.recovered_peaks(Tdt), only=icaos)
        except Exception as ex:
            print(f"tick {Tdt:%H:%M} payload failed: {ex}", file=sys.stderr)
            T += TICK_MIN * 60
            continue
        for combo in combos:
            k = key(combo)
            c, g, s = combo
            L.AUTO_EXIT_ARM_WEAK_C = 2.0 if c is None else c
            L.AUTO_EXIT_ARM_OBS_GAP_F = -999.0 if g is None else g
            L.AUTO_EXIT_STOP_WEAK = s
            L._EXIT_ARMS = arms[k]
            for hit in L.evaluate_position_exits(payload):
                tk = hit["position"]["ticker"]
                if tk in exits[k] or hit.get("trim_keep") is not None:
                    continue                    # already out / risk-trim (size-only)
                cur = hit["position"].get("side_price")
                if cur is None:
                    continue
                exits[k][tk] = {"ts": Tdt.isoformat(), "price": round(max(0.01, cur - SLIPPAGE), 4),
                                "reasons": hit["reasons"]}
        n_ticks += 1
        if n_ticks % 12 == 0:
            print(f"{DATE} {Tdt:%H:%M} ({n_ticks} ticks)", file=sys.stderr, flush=True)
        T += TICK_MIN * 60

    out = {"date": DATE, "n_ticks": n_ticks, "combos": [key(c) for c in combos], "positions": []}
    for e in entries.values():
        sno, final_mid = settle_no(e["ticker"])
        out["positions"].append({
            **{k: e[k] for k in ("ticker", "qty", "cost")},
            "entry": round(e["cost"] / e["qty"], 4) if e["qty"] else None,
            "entry_ts": datetime.datetime.fromtimestamp(e["entry_ts"], UTC).isoformat(),
            "settled_no": sno, "final_yes_mid": final_mid,
            "exits": {k: v.get(e["ticker"]) for k, v in exits.items()},
        })
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
