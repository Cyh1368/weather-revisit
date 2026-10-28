#!/usr/bin/env python3
"""Probability arithmetic and request-local simulation regression checks."""
import math
import random
from concurrent.futures import ThreadPoolExecutor
import forecast


def run():
    # The quantile is the crossing outcome, not the previous outcome.
    assert forecast.distribution_quantile({70: .05, 71: .80, 72: .15}, .1) == 71
    assert forecast.distribution_quantile({70: .05, 71: .80, 72: .15}, .9) == 72
    assert forecast.distribution_quantile({70: 1.0}, .9) == 70
    assert forecast.distribution_quantile({70: 2, 71: 8}, .9) == 71
    midnight = 1800000000
    points = [(midnight + h * 3600, 70 + 10 * math.cos(forecast.W1 * (h - 15) * 3600))
              for h in range(8, 15)]
    def simulate(seed=123):
        return forecast.fit_and_predict(points, day_end_epoch=midnight + 86400,
                                        n_sims=137, rng=random.Random(seed))["high_dist"]
    state = random.getstate()
    expected = simulate()
    assert random.getstate() == state, "request-local simulation changed global RNG"
    assert abs(sum(expected.values()) - 1.0) < 1e-12
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(result == expected for result in pool.map(simulate, [123] * 8))
    try:
        forecast.fit_and_predict(points, day_end_epoch=midnight + 86400, n_sims=0)
    except ValueError:
        pass
    else:
        raise AssertionError("zero simulations must fail explicitly")
    # A post-turnover exact half-degree peak must use the contract's half-up rule.
    class FixedRandom:
        def gauss(self, mean, sd): return 0.0
        def uniform(self, lo, hi): return 0.0
    plateau = [(midnight + h * 3600, 80.5 if h < 12 else 75.0) for h in range(8, 16)]
    dist = forecast.fit_and_predict(plateau, day_end_epoch=midnight + 86400,
                                    n_sims=1, rng=FixedRandom())["high_dist"]
    assert dist == {81: 1.0}, dist
    # Trimming dawn observations out of the regression must not erase a daily
    # maximum that has already occurred and still constrains contract settlement.
    earlier_peak = [(midnight + 7 * 3600, 80.0)]
    fit_only = [(midnight + (8 * 3600) + i * 600, 74.0 - 0.2 * i)
                for i in range(7)]
    out = forecast.fit_and_predict(
        fit_only, day_end_epoch=midnight + 86400,
        peak_end_epoch=midnight + 19 * 3600, n_sims=137,
        rng=random.Random(7), running_max_temps=earlier_peak + fit_only)
    assert out["predicted_high"] >= 80.0, out
    assert min(out["high_dist"]) >= 79, out["high_dist"]
    print("forecast probability checks passed")


if __name__ == "__main__":
    run()
