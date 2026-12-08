#!/usr/bin/env python3
"""Self-contained Monte Carlo for the theoretical position-sizing question.

Uses only Python's standard library.  Run from the repository root:
    python3 research/theoretical-position-sizing/simulate.py
"""

from __future__ import annotations

import csv
import math
import random
from pathlib import Path


OUT = Path(__file__).resolve().parents[2] / "results" / "theoretical-position-sizing"
PLOTS = OUT / "plots"
SEED = 20261029
NSIM = 100_000
NS = range(2, 11)
BINS = 260
LOW, HIGH = -1.0, 0.30

SCENARIOS = {
    "Pessimistic (market value)": "0",
    "Skeptical (Beta(1,3))": "beta13",
    "Uniform within bound": "uniform",
    "Optimistic (model bound)": "1",
}
RULES = ("Equal quantity", "Equal $1 notional (fractional)")
COLORS = ("#b54708", "#7a3e9d", "#1769aa", "#16794c")


def quantile(xs: list[float], probability: float) -> float:
    ys = sorted(xs)
    index = (len(ys) - 1) * probability
    lo, hi = int(index), math.ceil(index)
    return ys[lo] if lo == hi else ys[lo] + (ys[hi] - ys[lo]) * (index - lo)


def histogram(xs: list[float]) -> list[int]:
    counts = [0] * BINS
    width = (HIGH - LOW) / BINS
    for value in xs:
        index = int((value - LOW) / width)
        counts[max(0, min(BINS - 1, index))] += 1
    return counts


def svg_plot(n: int, samples: dict[tuple[str, str], list[float]]) -> None:
    """Write an SVG with matching axes for the two allocation rules."""
    width, height = 1500, 760
    panels = ((80, 100, 620, 560), (800, 100, 620, 560))
    all_hist = {key: histogram(values) for key, values in samples.items()}
    # Count / N is proportional to density because bins and Nsim match.
    ymax = max(max(counts) / NSIM for counts in all_hist.values()) * 1.10
    chunks = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<style>text{font-family:Arial,sans-serif;fill:#1f2937}.small{font-size:14px}.axis{stroke:#374151;stroke-width:1}.grid{stroke:#d1d5db;stroke-width:1}.line{fill:none;stroke-width:2.25}</style>',
        f'<text x="750" y="35" text-anchor="middle" font-size="24" font-weight="bold">Average settlement profit per contract — N = {n}</text>',
        '<text x="750" y="62" text-anchor="middle" class="small">100,000 synthetic portfolios; all-in cost p ~ Uniform(0.75, 0.90); q ~ Uniform(p+0.04, 1)</text>',
    ]
    for panel_index, (x0, y0, pw, ph) in enumerate(panels):
        rule = RULES[panel_index]
        chunks += [
            f'<text x="{x0 + pw / 2}" y="88" text-anchor="middle" font-size="18" font-weight="bold">{rule}</text>',
            f'<line class="axis" x1="{x0}" y1="{y0 + ph}" x2="{x0 + pw}" y2="{y0 + ph}"/>',
            f'<line class="axis" x1="{x0}" y1="{y0}" x2="{x0}" y2="{y0 + ph}"/>',
        ]
        for tick in (-1.0, -0.75, -0.5, -0.25, 0.0, 0.25):
            x = x0 + (tick - LOW) / (HIGH - LOW) * pw
            chunks.append(f'<line class="grid" x1="{x:.1f}" y1="{y0}" x2="{x:.1f}" y2="{y0 + ph}"/>')
            chunks.append(f'<text x="{x:.1f}" y="{y0 + ph + 22}" text-anchor="middle" class="small">{tick:.2f}</text>')
        for fraction in (0, 0.25, 0.5, 0.75, 1):
            y = y0 + ph * (1 - fraction)
            chunks.append(f'<line class="grid" x1="{x0}" y1="{y:.1f}" x2="{x0 + pw}" y2="{y:.1f}"/>')
            chunks.append(f'<text x="{x0 - 8}" y="{y + 5:.1f}" text-anchor="end" class="small">{fraction * ymax:.3f}</text>')
        for (scenario, color) in zip(SCENARIOS, COLORS):
            counts = all_hist[(rule, scenario)]
            points = []
            for j, count in enumerate(counts):
                x = x0 + (j + 0.5) / BINS * pw
                y = y0 + ph * (1 - (count / NSIM) / ymax)
                points.append(f"{x:.1f},{y:.1f}")
            chunks.append(f'<polyline class="line" stroke="{color}" points="{" ".join(points)}"/>')
        chunks.append(f'<text x="{x0 + pw / 2}" y="{y0 + ph + 50}" text-anchor="middle" class="small">profit per contract ($)</text>')
    for i, (scenario, color) in enumerate(zip(SCENARIOS, COLORS)):
        x = 210 + i * 300
        chunks.append(f'<line x1="{x}" y1="710" x2="{x + 28}" y2="710" stroke="{color}" stroke-width="3"/>')
        chunks.append(f'<text x="{x + 35}" y="715" class="small">{scenario}</text>')
    chunks.append('</svg>')
    (PLOTS / f"profit_per_contract_n{n}.svg").write_text("\n".join(chunks))


def main() -> None:
    PLOTS.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)
    summary: list[dict[str, object]] = []

    for n in NS:
        samples = {(rule, scenario): [] for rule in RULES for scenario in SCENARIOS}
        for _ in range(NSIM):
            profits = {(rule, scenario): 0.0 for rule in RULES for scenario in SCENARIOS}
            total_shares = 0.0
            for _contract in range(n):
                p = rng.uniform(0.75, 0.90)  # all-in executable cost, including estimated fee
                q = rng.uniform(p + 0.04, 1.0)
                gap = q - p
                z_uniform = rng.random()
                z_beta13 = 1.0 - (1.0 - z_uniform) ** (1.0 / 3.0)
                outcome_mark = rng.random()  # common mark makes scenario comparisons paired
                shares = 1.0 / p
                total_shares += shares
                fractions = {"0": 0.0, "beta13": z_beta13, "uniform": z_uniform, "1": 1.0}
                for scenario, code in SCENARIOS.items():
                    theta = p + gap * fractions[code]
                    settlement = 1.0 if outcome_mark < theta else 0.0
                    per_share_profit = settlement - p
                    profits[("Equal quantity", scenario)] += per_share_profit
                    # Spend $1 per opportunity, allowing fractional contracts.
                    profits[("Equal $1 notional (fractional)", scenario)] += shares * per_share_profit
            for scenario in SCENARIOS:
                samples[("Equal quantity", scenario)].append(profits[("Equal quantity", scenario)] / n)
                samples[("Equal $1 notional (fractional)", scenario)].append(profits[("Equal $1 notional (fractional)", scenario)] / total_shares)
        svg_plot(n, samples)
        for rule in RULES:
            for scenario in SCENARIOS:
                values = samples[(rule, scenario)]
                summary.append({
                    "N": n, "rule": rule, "scenario": scenario,
                    "mean_profit_per_contract": sum(values) / len(values),
                    "p05": quantile(values, .05), "median": quantile(values, .50),
                    "p95": quantile(values, .95),
                    "probability_of_loss": sum(v < 0 for v in values) / len(values),
                })
        print(f"simulated N={n}")

    with (OUT / "summary.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    write_report(summary)


def fmt(value: float) -> str:
    return f"{100 * value:.2f}¢"


def write_report(rows: list[dict[str, object]]) -> None:
    lines = [
        "# Theoretical position sizing for selected binary contracts",
        "",
        "## Answer",
        "",
        "For a literal **$1 budget with whole contracts**, the two choices are identical in this price band: `floor($1/p_i)=1` for every `p_i ∈ [0.75,0.90]`. There are not different numbers of contracts to buy. If fractional contracts are allowed, or if the fixed notional is large enough that rounding differs, use **equal notional** as the neutral default. One-contract sizing makes a 90¢ contract consume 20% more capital than a 75¢ contract; equal notional gives every selected opportunity the same cash loss limit. Neither is an edge-optimal rule: sizing should ultimately depend on calibrated net edge and correlation, with a portfolio loss cap.",
        "",
        "The simulation supports that choice as a risk-normalization convention, but it cannot establish that the strategy has positive edge. Every favorable scenario below assumes, by construction, that the latent settlement probability is at least the all-in price.",
        "",
        "## Model audit",
        "",
        "The original structure needs one important correction. A binary contract's settlement value is not a continuous draw `v_i ∈ [p_i,q_i]`: it settles at $0 or $1. Interpret `v_i` as a latent settlement probability `θ_i`, then draw `Y_i | θ_i ~ Bernoulli(θ_i)`. For `n_i` shares purchased at all-in cost `p_i`, settlement P&L is `Π_i = n_i(Y_i-p_i)` and expected P&L is `n_i(θ_i-p_i)`.",
        "",
        "This report defines `p_i` as **all-in executable cost**, so that the stated 4¢ robust-gap and 10¢ maximum-profit gates already include estimated taker fees. If the supplied `p_i` is a displayed quote instead, replace it everywhere by an order-level, rounded cost `(order cost + fee)/contracts`; without a fee schedule and rounding rule, the numerical model is under-specified.",
        "",
        "The bound `θ_i ∈ [p_i,q_i]` is not a consequence of the gates; it is a favorable calibration assumption. In reality a model can be overconfident (`θ_i < p_i`) or underestimate an event (`θ_i > q_i`). Results below therefore describe sensitivity conditional on that assumption, not a backtest or evidence of profitability. Independence is also favorable for weather-like portfolios; common forecast/station errors would widen portfolio-tail losses.",
        "",
        "## Synthetic experiment",
        "",
        f"- Random seed: `{SEED}`; portfolios per N: `{NSIM:,}`; N: 2 through 10.",
        "- For every contract: `p ~ Uniform(0.75, 0.90)` and `q | p ~ Uniform(p+0.04, 1)`. Thus every generated trade passes the stated price/gap constraints. This is a transparent stress-test generator, not an empirical distribution.",
        "- For each scenario, draw settlement independently conditional on `θ`. The same price/gap draws and uniform outcome marks are reused across scenarios within each portfolio to make their comparison paired.",
        "- Equal quantity: one contract per opportunity. Equal-notional comparison: $1 per opportunity and fractional contracts `n_i=1/p_i`. The continuous comparison isolates the allocation principle. With integer-only contracts, $1 gives `floor(1/p_i)=1` throughout this price interval, so it is exactly the equal-quantity rule; integer rounding, margin constraints, exits, and fees beyond the all-in price convention are excluded from the plotted comparison.",
        "",
        "### Latent-probability scenarios",
        "",
        "| Scenario | `θ_i` | Meaning |",
        "|---|---|---|",
        "| Pessimistic (market value) | `p_i` | No expected edge; every fee-inclusive trade is breakeven before fees already embedded in price. |",
        "| Skeptical | `p_i+(q_i-p_i)Z`, `Z~Beta(1,3)` | Only one quarter of the quoted gap on average. |",
        "| Uniform within bound | `Uniform(p_i,q_i)` | The user's proposed favorable interval, treated solely as a sensitivity case. |",
        "| Optimistic (model bound) | `q_i` | The model is exactly right at its upper bound. |",
        "",
        "## Distribution plots",
        "",
        "Each panel is a histogram-density line for average **realized settlement profit per contract**. The equal-notional panel is the fractional-contract idealization and its P&L is divided by fractional shares, so the plotted unit remains dollars per contract. With whole contracts and a $1 budget, that panel would exactly equal the one-contract panel. Axes are identical within a figure.",
        "",
    ]
    for n in NS:
        lines += [f"### N = {n}", "", f"![Distribution plot for N={n}](plots/profit_per_contract_n{n}.svg)", ""]
    lines += [
        "## Numerical summary",
        "",
        "Amounts below are per contract. `P(loss)` is the probability the portfolio's average settlement P&L is negative. The mean is nearly unchanged by N and independent-portfolio distributions generally concentrate as N grows. Because this payoff is asymmetric and discrete, `P(loss)` and a particular quantile need not move monotonically at every small integer N. Correlated settlements would materially reduce diversification.",
        "",
        "| N | Sizing | Scenario | Mean | 5th pct. | Median | 95th pct. | P(loss) |",
        "|---:|---|---|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append("| {N} | {rule} | {scenario} | {mean} | {p05} | {median} | {p95} | {loss:.1%} |".format(
            N=row["N"], rule=row["rule"], scenario=row["scenario"],
            mean=fmt(float(row["mean_profit_per_contract"])), p05=fmt(float(row["p05"])),
            median=fmt(float(row["median"])), p95=fmt(float(row["p95"])),
            loss=float(row["probability_of_loss"]),
        ))
    lines += [
        "",
        "The machine-readable source for this table is [summary.csv](summary.csv).",
        "",
        "## What the simulation says—and does not say",
        "",
        "- With `θ=p`, expected P&L is zero, and the distribution is still highly asymmetric: frequent small gains versus occasional large losses. A 4¢ claimed model gap does not by itself change this; calibration determines whether it is real.",
        "- Moving from the skeptical to uniform and optimistic scenarios shifts expected P&L upward because it assumes progressively more of the model gap is real. It is an assumption-driven result.",
        "- Equal notional is not automatically higher-return. It changes the price weighting slightly: cheaper contracts receive more shares but the same dollars. Its purpose is comparable dollars at risk, not superior expected P&L. With the literal $1/whole-contract implementation, it is identical to one contract here.",
        "- For an edge-aware extension, estimate `θ_i` out of sample, calculate `e_i=θ_i-p_i`, group correlated contracts, then cap/scale allocations by a conservative fraction of a correlation-aware Kelly or risk-budget solution. Do not use the raw `q_i-p_i` as an edge without calibration.",
        "",
        "## Reproduction",
        "",
        "Run `python3 research/theoretical-position-sizing/simulate.py` from the repository root. It overwrites only the plots, CSV, and report in this directory, using no external packages or live data.",
    ]
    (OUT / "REPORT.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
