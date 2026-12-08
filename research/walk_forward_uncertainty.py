"""Paired calendar-day P&L uncertainty for walk-forward strategy comparisons."""

import random
from collections.abc import Mapping
from datetime import date, timedelta
from statistics import quantiles


BLOCK_DAYS = 5
BOOTSTRAP_DRAWS = 10_000
BOOTSTRAP_SEED = 0


def paired_daily_uncertainty(
    reference_cents: Mapping[str, float],
    comparison_cents: Mapping[str, float],
    *,
    start_date: str,
    end_date: str,
) -> dict[str, object]:
    """Compare daily P&L in cents over an inclusive ISO date range.

    Missing P&L is zero. Each bootstrap draw concatenates uniformly sampled
    circular blocks of paired daily differences and truncates the final block
    to the original calendar length.
    """
    first_date = date.fromisoformat(start_date)
    final_date = date.fromisoformat(end_date)
    calendar_days = (final_date - first_date).days + 1
    if calendar_days < 1:
        raise ValueError("start_date must be on or before end_date")

    dates = [
        (first_date + timedelta(days=offset)).isoformat()
        for offset in range(calendar_days)
    ]
    lifts = [
        comparison_cents.get(day, 0) - reference_cents.get(day, 0)
        for day in dates
    ]
    best_index = max(range(calendar_days), key=lifts.__getitem__)
    total_lift = sum(lifts)

    full_blocks, trailing_days = divmod(calendar_days, BLOCK_DAYS)
    circular_lifts = lifts + lifts[: BLOCK_DAYS - 1]
    block_totals = [
        sum(circular_lifts[offset : offset + BLOCK_DAYS])
        for offset in range(calendar_days)
    ]
    trailing_totals = [
        sum(circular_lifts[offset : offset + trailing_days])
        for offset in range(calendar_days)
    ]
    rng = random.Random(BOOTSTRAP_SEED)
    samples = []
    for _ in range(BOOTSTRAP_DRAWS):
        sample = sum(block_totals[rng.randrange(calendar_days)] for _ in range(full_blocks))
        if trailing_days:
            sample += trailing_totals[rng.randrange(calendar_days)]
        samples.append(sample)
    percentiles = quantiles(samples, n=200, method="inclusive")

    return {
        "total_lift_cents": total_lift,
        "bootstrap_95_ci_cents": [percentiles[4], percentiles[194]],
        "best_lift_date": dates[best_index],
        "best_lift_cents": lifts[best_index],
        "lift_without_best_date_cents": total_lift - lifts[best_index],
        "calendar_days": calendar_days,
        "block_days": BLOCK_DAYS,
        "draws": BOOTSTRAP_DRAWS,
    }
