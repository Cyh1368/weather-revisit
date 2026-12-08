# Intraday path reliability gate research

Date: 2026-11-04
Status: research result; not deployed. A retrospective check found the hard
gate would reject 21 of 24 recorded winners, so the live trader remains on the
hybrid harmonic–analog forecast without this abstention rule.

## Question and evaluation contract

The question was whether another live-safe path model, or a reliability gate,
can make the hybrid safe for `KXHIGHMIA-26NOV04-B85.5`,
`KXHIGHTSEA-26NOV04-B57.5`, `KXHIGHTBOS-26NOV04-T77`, and
`KXHIGHTOKC-26NOV04-T71`, with a target future-path MAE below 0.75°F.

The experiment reads the immutable trade-time `forecast_at_trade`, fit inputs,
weather and ensemble payload from `data/auto_trade_replays.jsonl`, and scores
only the subsequent portion of the corresponding `data/temp5min_*.csv` path.
That is the same no-look-ahead input discipline used by
[`research/retrospective_curve_evaluation.py`](../../../research/retrospective_curve_evaluation.py).
The temperature outcome is a path label, not a Weather Company settlement or
P&L claim.

## Models tested

All candidates are inexpensive enough to run at dashboard refresh time:

1. **Stored harmonic** — the immutable curve from the replay.
2. **Normalized analog** — the existing prior-day path predictor in
   [`temperature_shape.py`](../../../scripts/temperature_shape.py), selected using
   current-day observations only.
3. **Raw ensemble path** — the trade-time ensemble `curve` itself.
4. **Current-anchored ensemble** — ensemble curve plus the current temperature
   minus its ensemble value at cutoff.  Both constant and 2/4-hour decaying
   offsets were tested.
5. **Recent local trend** — a capped linear continuation using the final one or
   two hours of fit inputs.
6. Convex blends of analog, harmonic, current-anchored ensemble and local trend.

The 27 replay paths that have later observations produce these all-case MAEs:

| Candidate | Path MAE (°F) |
|---|---:|
| Stored harmonic | 2.408 |
| Normalized analog | 1.657 |
| Raw ensemble curve | 2.036 |
| Current-anchored ensemble, constant offset | 1.387 |
| Existing 75% analog hybrid | 1.572 |

A small blend chosen on the 17 pre-Nov. 4 paths (75% current-anchored ensemble,
25% two-hour trend) reaches 1.10°F on that training slice and 1.27°F on the ten
Nov. 4 paths.  It is an improvement, but it does **not** meet the requested
0.75°F standard and should not replace the live model on this evidence.

## Why the highlighted contracts remain unsafe

The frozen trade inputs contain useful, live-available warnings:

| Contract | Failure signal available at cutoff | Implication |
|---|---|---|
| Miami | `-TSRA`, 0.06 in rain; harmonic high 78.8°F versus ensemble mean 82.5°F and 2.2°F ensemble SD | A same-day residual and dry-day analog path are not trustworthy during an active convective regime. Block. |
| Seattle | Harmonic/analog/ensemble/high-trend projected-high range about 5°F | Models disagree on the remaining rise; a near-certain NO probability is false precision. Block. |
| Boston | Model point estimates agree, but selected analog-day peak spread is about 2.3°F | Agreement of *means* hides analog regime disagreement. Block. |
| Oklahoma City | Candidate paths differ by about 4.2°F; analog and ensemble move opposite to the harmonic path | The state is model-sensitive, so it cannot support a hard bin decision. Block. |

These fields already exist at decision time: present weather and its timestamp
are captured in `_auto_trade_replay_snapshot`
([`live_dashboard.py`](../../../scripts/live_dashboard.py)), the independent ensemble
curve/spread is fetched and archived there, and the analog member spread is
available when the path is built in [`temperature_shape.py`](../../../scripts/temperature_shape.py).

## A live-safe abstention rule

The evidence supports an **abstention gate**, not a claim of a universally
accurate new curve.  Before a trade can consume a model probability, block it
when any of the following is true:

```text
1. fresh present weather is precipitation or thunderstorm;
2. projected remaining-day high differs by >= 3.5°F across harmonic, analog,
   ensemble and recent-trend components;
3. weighted analog-member peak standard deviation exceeds 2.25°F;
4. fewer than three strictly earlier, completed analog days are usable.
```

Rules 1–3 would have blocked all four highlighted contracts using only their
recorded entry-time inputs. The 3.5°F cutoff is deliberately conservative: the
exact production components span 3.53°F for the Seattle failure. Rule 4 preserves the existing harmonic escape
hatch while refusing to treat absent analog evidence as consensus.

This gate should be logged as `forecast_unreliable` and must be applied before
candidate construction/auto-entry, not merely shown as a wider confidence band.
The threshold model probability must not be used to override the gate.

## The 0.75°F target is not currently defensible

No tested candidate achieved <0.75°F on the 17 chronological pre-Nov. 4 replay
paths while accepting at least three paths, and the best held-out Nov. 4 blend
is 1.27°F.  The archive is too small and too regime-sparse to establish a
live-usable 0.75°F path model honestly.  In particular, a thunderstorm-induced
temperature recovery cannot be inferred from a smooth prior-day or harmonic
curve.

The correct operational response is therefore to deploy the reliability gate,
continue archiving every forecast path and its component diagnostics, and only
relax the gate after a pre-registered, source-matched rolling evaluation reaches
the target.  The needed full-path archival contract is documented in
[`REPLAY_INPUT_AUDIT_2026-11-04.md`](REPLAY_INPUT_AUDIT_2026-11-04.md).
