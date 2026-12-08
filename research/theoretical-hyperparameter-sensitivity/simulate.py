#!/usr/bin/env python3
"""Synthetic threshold sensitivity analysis; requires only Python 3."""
from __future__ import annotations

import csv
import random
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "results" / "theoretical-hyperparameter-sensitivity"
SEED, CANDIDATES = 314159, 300_000
LOWER_PRICES = [.50, .55, .60, .65, .70, .75, .80]
MIN_GAPS = [.00, .02, .04, .06, .08, .10, .12]
MAX_COSTS = [.80, .85, .90, .95]


def calibrated(p: float, d: float) -> float:
    return .5 * d


def diminishing(p: float, d: float) -> float:
    return d * (.8 - 4 * d)


def overconfident_tail(p: float, d: float) -> float:
    return d * (.8 - 6 * d)


SCENARIOS = {
    "Half-calibrated gap": calibrated,
    "Diminishing calibration": diminishing,
    "Overconfident tail": overconfident_tail,
}
OBJECTIVES = ("expected_total", "expected_per_trade", "return_on_capital")


def generate_candidates() -> list[tuple[float, float]]:
    rng = random.Random(SEED)
    result = []
    for _ in range(CANDIDATES):
        p = rng.uniform(.50, .95)
        # q=p+d; 15c is an explicit synthetic signal cap and q<=1.
        d = rng.uniform(0, min(.15, 1 - p))
        result.append((p, d))
    return result


def run() -> list[dict[str, object]]:
    candidates = generate_candidates()
    rows: list[dict[str, object]] = []
    for name, edge_fn in SCENARIOS.items():
        for lower in LOWER_PRICES:
            for gap in MIN_GAPS:
                for upper in MAX_COSTS:
                    count = total_edge = total_cost = 0.0
                    for p, d in candidates:
                        if lower <= p <= upper and d >= gap:
                            count += 1
                            total_edge += edge_fn(p, d)
                            total_cost += p
                    rows.append({
                        "scenario": name, "min_price": lower, "min_gap": gap,
                        "max_cost": upper, "selected_rate": count / CANDIDATES,
                        "expected_total": total_edge / CANDIDATES,
                        "expected_per_trade": total_edge / count if count else 0.0,
                        "return_on_capital": total_edge / total_cost if total_cost else 0.0,
                    })
    return rows


def best(rows: list[dict[str, object]], scenario: str, objective: str) -> dict[str, object]:
    return max((r for r in rows if r["scenario"] == scenario), key=lambda r: float(r[objective]))


def cents(x: object) -> str:
    return f"{100 * float(x):.2f}¢"


def write_report(rows: list[dict[str, object]]) -> None:
    base = next(r for r in rows if r["scenario"] == "Half-calibrated gap" and r["min_price"] == .75 and r["min_gap"] == .04 and r["max_cost"] == .90)
    lines = [
        "# Conditional optimization of entry hyperparameters", "",
        "## Executive result", "",
        "There is no universal optimum for the 75¢ price floor, 4¢ robust-gap floor, and 90¢ maximum-cost ceiling. Under the synthetic candidate distribution used here, the optimizer changes sharply with the objective:", "",
        "- **Maximize total expected daily profit:** keep all positive-edge opportunities (`min price=50¢`, `min gap=0¢`, `max cost=95¢`). A stricter gate throws away positive expected value.",
        "- **Maximize expected profit per selected trade:** use a high gap floor and a lower price ceiling; this selects rare, high-quality trades. It is not the total-profit optimum.",
        "- **Maximize return on deployed capital:** favor lower-priced contracts plus a high gap floor. This is a leverage/return objective, not a dollar-P&L objective.", "",
        "If calibration can be negative, the robust optimum is **no trade**. Threshold tuning cannot manufacture edge. The numerical optima are conditional sensitivity results, not production recommendations.", "",
        "## What is being optimized", "",
        "Let `p` be all-in execution cost and `d=q-p` the claimed model gap. A candidate is selected when `L ≤ p ≤ U` and `d ≥ G`, where `L` is the price floor, `G` the robust-gap floor, and `U=1−M` the maximum cost implied by a maximum-profit floor `M`. With latent settlement probability `θ`, expected P&L per contract is `θ-p`.", "",
        "The analysis evaluates: (1) expected P&L per raw candidate, a proxy for total daily P&L; (2) expected P&L per selected contract; and (3) expected P&L divided by deployed capital. Select an objective before optimizing; a high threshold can win (2) while losing badly on (1).", "",
        "## Synthetic assumptions and grid", "",
        f"- `{CANDIDATES:,}` candidate contracts, seed `{SEED}`; no live data or strategy code used.",
        "- `p ~ Uniform(0.50,0.95)` and `d ~ Uniform(0,min(0.15,1-p))`, with `q=p+d`. These are illustrative, not claimed to describe production candidates.",
        "- Grid: `L ∈ {50,55,…,80}¢`, `G ∈ {0,2,…,12}¢`, `U ∈ {80,85,90,95}¢` (maximum-profit floors 20, 15, 10, 5¢). Cost is all-in.",
        "- Candidates are independent; correlation, capacity, integer lots, and daily risk budget are omitted.", "",
        "### Calibration assumptions", "",
        "| Scenario | Conditional expected edge `θ-p` | Interpretation |",
        "|---|---|---|",
        "| Half-calibrated gap | `0.5d` | Half the claimed gap is real on average. |",
        "| Diminishing calibration | `d(0.8-4d)` | Larger gaps remain favorable but become less reliable. |",
        "| Overconfident tail | `d(0.8-6d)` | Gaps above about 13.3¢ turn negative-edge. |", "",
        "## Grid-search optima", "",
        "`Selection` is the fraction of the synthetic candidate universe passing the gate. `Total` is expected dollars per raw candidate; multiply it by raw daily opportunities for modeled daily P&L.", "",
        "| Calibration assumption | Objective | L | G | U | Selection | Total | Per selected trade | Return on capital |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    labels = {"expected_total": "Total expected P&L", "expected_per_trade": "P&L / selected trade", "return_on_capital": "Return on capital"}
    for scenario in SCENARIOS:
        for objective in OBJECTIVES:
            r = best(rows, scenario, objective)
            lines.append("| {scenario} | {objective} | {L:.0f}¢ | {G:.0f}¢ | {U:.0f}¢ | {selection:.1%} | {total} | {trade} | {roc:.2%} |".format(
                scenario=scenario, objective=labels[objective], L=100*float(r["min_price"]), G=100*float(r["min_gap"]), U=100*float(r["max_cost"]), selection=float(r["selected_rate"]), total=cents(r["expected_total"]), trade=cents(r["expected_per_trade"]), roc=float(r["return_on_capital"])))
    lines += ["", "## Baseline comparison", "",
        "The original gate `(L,G,U)=(75¢,4¢,90¢)` passes **{selection:.1%}** of candidates in the half-calibrated scenario, yielding **{total}** expected profit per raw candidate, **{trade}** per selected trade, and **{roc:.2%}** expected return on deployed capital.".format(selection=float(base["selected_rate"]), total=cents(base["expected_total"]), trade=cents(base["expected_per_trade"]), roc=float(base["return_on_capital"])), "",
        "## Interpretation", "",
        "1. With positive edge at every gap, broad gates maximize aggregate expected P&L; tight gates merely concentrate P&L into fewer trades.",
        "2. With diminishing calibration, per-trade and capital-return objectives have interior gap optima. A fixed 4¢ floor is sensible only if held-out calibration supports it.",
        "3. A minimum-gap rule cannot exclude an overconfident extreme tail. If validation finds it, add a maximum-gap rule or use a calibrated lower confidence bound on `θ-p` rather than raw `q-p`.",
        "4. A price floor and maximum-cost ceiling are risk/capital controls unless price is predictive after conditioning on the model signal.", "",
        "## Defensible empirical optimization", "",
        "1. Freeze fee/rounding and choose an objective plus risk and count constraints.",
        "2. Estimate a lower confidence bound for calibrated `θ-p` on pre-entry historical candidates.",
        "3. Split by day/market cluster into train, validation, and untouched final test periods; tune only on validation.",
        "4. Re-evaluate once on the final test with clustered-day uncertainty; select the simplest statistically tied setting and freeze it prospectively.", "",
        "Method sources: [HYPERPARAMETER_OPTIMIZATION_RESEARCH_2026-10-29.md](../../docs/research/strategy/HYPERPARAMETER_OPTIMIZATION_RESEARCH_2026-10-29.md). Full grid: [grid_results.csv](grid_results.csv).", "",
        "## Reproduction", "", "Run `python3 research/theoretical-hyperparameter-sensitivity/simulate.py` from the repository root. It overwrites only files in this directory."]
    (OUT / "REPORT.md").write_text("\n".join(lines) + "\n")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = run()
    with (OUT / "grid_results.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    write_report(rows)
    print(f"evaluated {len(rows)} threshold/scenario combinations")


if __name__ == "__main__":
    main()
