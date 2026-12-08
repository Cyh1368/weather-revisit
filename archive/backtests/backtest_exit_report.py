#!/usr/bin/env python3
"""Aggregate backtest_exit_params.py day JSONs into a per-combo P&L table.

Usage: python3 backtest_exit_report.py <dir-with-day-jsons>
P&L per position = (exit_price - entry)*qty if the combo exited, else
(settled_no - entry)*qty.  'd_hold' = P&L minus the hold-to-settlement baseline,
i.e. the value the exit rule itself added (+ = saved money, - = threw away a winner).
"""
import sys, json, glob, os, collections

d = sys.argv[1]
positions = []
for f in sorted(glob.glob(os.path.join(d, "*.json"))):
    day = json.load(open(f))
    for p in day.get("positions", []):
        p["date"] = day["date"]
        positions.append(p)

positions = [p for p in positions if p.get("settled_no") is not None and p.get("entry")]
combos = sorted({k for p in positions for k in p["exits"]})
print(f"{len(positions)} positions, {len(combos)} combos, "
      f"days: {sorted({p['date'] for p in positions})}")
hold = sum((p["settled_no"] - p["entry"]) * p["qty"] for p in positions)
print(f"hold-to-settlement baseline: ${hold:+.2f}\n")

rows = []
for k in combos:
    pnl = saved = thrown = n_exit = 0.0
    for p in positions:
        base = (p["settled_no"] - p["entry"]) * p["qty"]
        e = p["exits"].get(k)
        if e:
            n_exit += 1
            got = (e["price"] - p["entry"]) * p["qty"]
            pnl += got
            dv = got - base
            if dv >= 0: saved += dv
            else: thrown += dv
        else:
            pnl += base
    rows.append((pnl, k, n_exit, saved, thrown))

rows.sort(reverse=True)
print(f"{'combo':38s} {'P&L':>9s} {'d_hold':>8s} {'exits':>5s} {'saved':>8s} {'thrown':>8s}")
for pnl, k, n, sv, th in rows:
    tag = "  <== CURRENT" if k == "c=0.1|gap=1.5|stop=0.05" else ""
    print(f"{k:38s} {pnl:+9.2f} {pnl-hold:+8.2f} {int(n):5d} {sv:+8.2f} {th:+8.2f}{tag}")
