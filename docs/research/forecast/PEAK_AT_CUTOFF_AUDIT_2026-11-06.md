# Does the live curve call the newest observation the peak?

Date: 2026-11-06
Status: audit of stored live outputs; no production change.

## Answer

**It depends on whether “peak” means the reported timestamp or the highest
point on the displayed line.**  For the timestamp, no: the immutable
trade-time replays show two of 31 raw-harmonic curves (6.5%) with
`peak_reached=true`, and only one whose reported peak was at the curve cutoff.
The three stored live hybrid curves all put the reported peak 90–130 minutes
after the cutoff and have `peak_reached=false`.

For the **displayed curve**, the concern is supported: 11 of 31 stored raw
harmonic lines (35.5%; 11 of 28 unique tickers) have their greatest plotted
value at the cutoff.  Nine of those eleven still report a future peak time.
None of the three stored hybrid lines exhibits that pattern, but that live
hybrid sample is far too small to estimate a rate.

There is a related but importantly different behavior: the raw harmonic often
predicts **no remaining increase** and therefore sets `predicted_high_f` equal
to the running observed maximum.  In the Nov. 1–5 raw-harmonic archive this is
8,631 of 13,448 snapshots (64.2%).  That number includes many snapshots after
the normal afternoon high, so it is not evidence of a premature peak by
itself.  Restricting to snapshots whose reported peak was still after the
newest archived observation, the rate falls to 806 of 2,716 (29.7%).

So the concern is real as a **daily-high-floor / insufficient-remaining-rise**
behavior, but the data do not support the more specific claim that the fitter
generally timestamps the newest point as its peak.

## Evidence and definitions

For a full immutable curve, the cutoff is `line[0][0]`; this is the most recent
observation that the forecast used.  I count a curve as *peak at cutoff* when
its `peak_time_epoch` is within one minute of that cutoff.  This is intentionally
different from “the scalar predicted high equals the observed running maximum.”

The archive is a broader but weaker second source.  It stores raw-harmonic
`ts_utc`, `peak_time_utc`, `predicted_high_f`, and `running_max_f`, but does
not store the line or the exact last observation.  This is the documented
limitation of the archive ([input-audit note](REPLAY_INPUT_AUDIT_2026-11-04.md#L54-L74)).
For the peak-timestamp check below, I joined each row to the last same-station
point at or before its timestamp in the corresponding
`temp5min_YYYY-MM-DD.csv`.  6,788 archive rows had such a match.  That is useful
for frequency measurement, but it is not a replacement for an immutable
per-tick input snapshot.  The scalar-high check does not need that join and
uses all 13,448 readable raw-harmonic rows.

### Immutable auto-trade replay curves

Source: `data/auto_trade_replays.jsonl`, 34 stored records / 31 unique tickers.
The three duplicate attempts are retained in the record-level count because
they are independently stored live forecasts; deduplicating by ticker does not
change the conclusion.

| stored live model | records | reported peak at or before cutoff | within 5 min of cutoff | median peak lead | `peak_reached=true` |
|---|---:|---:|---:|---:|---:|
| raw harmonic (`harmonic-2a`) | 31 | 2 (6.5%) | 1 (3.2%) | +139 min | 2 (6.5%) |
| hybrid (`harmonic-2a+analog-blend`) | 3 | 0 | 0 | +120 min | 0 |

The two raw cases at/past the cutoff were `KXHIGHTATL-26NOV01-B66.5` (0 min,
reached) and `KXHIGHTDC-26NOV01-B67.5` (−13 min, reached).  The hybrid cases
were the Nov. 5 Atlanta, Philadelphia, and New Orleans entries.  Their live
hybrid peak leads were +90, +130, and +120 minutes, respectively; the stored
raw baselines for the same three records were +135, +96, and +128 minutes.

This is direct evidence from the recorded curves, not a rerun of current code.
The dashboard copies both the selected forecast and, for newer snapshots, the
pre-hybrid raw forecast into each replay record
([snapshot fields](../../../scripts/live_dashboard.py#L2740-L2757)).

### The displayed-line maximum is a different—and more concerning—metric

Looking directly at the immutable stored `line` arrays changes the answer for
the *drawn curve*.  Eleven of the 31 raw-harmonic replay records (35.5%) have
their maximum displayed line value at `line[0]`, the cutoff.  The three repeated
ticker attempts account for the record/ticker difference: at the unique-ticker
level this is 11 of 28 raw-harmonic curves (39.3%).  None of the three stored
hybrid lines has its maximum at the cutoff.

Nine of those eleven raw curves nevertheless report a future `peak_time_epoch`.
This is a display/metadata divergence, not nine additional `peak_reached`
events: the peak-latch code advances the reported peak time to the wall-clock
pin before the day is done, while the actual displayed center line can decline
from the cutoff ([latch logic](../../../scripts/forecast.py#L395-L407),
[line construction](../../../scripts/forecast.py#L350-L355)).  Thus, the correct
summary is:

| stored curve measure | raw harmonic | stored hybrid |
|---|---:|---:|
| reported peak at/before cutoff | 2 / 31 (6.5%) | 0 / 3 |
| displayed line has its max at cutoff | 11 / 31 (35.5%); 11 / 28 unique (39.3%) | 0 / 3 |

The three current hybrid replay lines peak +80, +130, and +120 minutes after
the cutoff (Atlanta, Philadelphia, and New Orleans).  The first number differs
from Atlanta's +90-minute *reported* peak because the displayed line is sampled
on a ten-minute grid while the hybrid's daily-high scan uses the same cutoff but
records its own selected point.

A counterfactual reconstruction of the then-current 0.50 hybrid on the 23
replay curves with a scoreable future path reduces the displayed-cutoff-maximum
count from 9 to 2 and reduces mean future-path MAE from 2.394 F to 1.771 F.
This is useful challenger evidence, but it is not an immutable live-hybrid
frequency: the hybrid was only stored live for the three Nov. 5 curves.  The
reconstruction must therefore not be promoted to an out-of-sample trading
claim.

### Raw-harmonic forecast archive, Nov. 1–5

Source: `data/forecasts_2026-11-01.csv` through
`data/forecasts_2026-11-05.csv`, filtering to `model=harmonic-2a`.  The live
dashboard intentionally archives this **raw** forecast before applying the
optional hybrid, so this table must not be read as a hybrid-frequency estimate
([archive construction](../../../scripts/live_dashboard.py#L2740-L2754)).

| date | joined rows | peak equals newest joined observation (±1 min) | reported peak before newest observation | reported peak after newest observation |
|---|---:|---:|---:|---:|
| Nov. 1 | 1,805 | 11 (0.6%) | 1,254 (69.5%) | 540 (29.9%) |
| Nov. 2 | 2,337 | 18 (0.8%) | 1,431 (61.2%) | 888 (38.0%) |
| Nov. 3 | 716 | 2 (0.3%) | 487 (68.0%) | 227 (31.7%) |
| Nov. 4 | 1,018 | 8 (0.8%) | 508 (49.9%) | 502 (49.3%) |
| Nov. 5 | 912 | 8 (0.9%) | 345 (37.8%) | 559 (61.3%) |
| **Total** | **6,788** | **47 (0.7%)** | **4,025 (59.3%)** | **2,716 (40.0%)** |

| date | readable raw rows | scalar high = running max |
|---|---:|---:|
| Nov. 1 | 1,805 | 1,154 (63.9%) |
| Nov. 2 | 2,337 | 1,285 (55.0%) |
| Nov. 3 | 3,110 | 2,394 (77.0%) |
| Nov. 4 | 5,284 | 3,343 (63.3%) |
| Nov. 5 | 912 | 455 (49.9%) |
| **Total** | **13,448** | **8,631 (64.2%)** |

Most “peak before newest observation” rows are expected after the afternoon
turnover: their median reported peak was 79 minutes before the newest joined
observation.  This is why a simple `peak_time <= asof` count would be
misleading.  The exact-cutoff frequency is the relevant answer to this
question, and it is below 1% in the archive.

Among the 2,716 archive rows with a reported future peak, 806 (29.7%) still
had `predicted_high_f == running_max_f` (within 0.05 F); their median remaining
rise was 1.0 F.  This is the more useful quantity to monitor: the timestamp
says the peak is ahead, while the central high estimate says that the existing
maximum may not be exceeded.

## Why the two quantities diverge

The distinction follows directly from the forecast contract, rather than from
a data bug.

1. The harmonic phase is pinned to an ensemble/default wall-clock peak; it is
   not freely chosen from the newest point ([pinned basis](../../../scripts/forecast.py#L204-L217),
   [live pin selection](../../../scripts/live_dashboard.py#L2703-L2725)).
2. The daily-high search evaluates the persistence-corrected curve all the way
   to the local peak cap, rather than stopping at the short display horizon
   ([search](../../../scripts/forecast.py#L357-L381)).  A decaying negative final
   residual can make the current running maximum higher than every remaining
   central-path value even while the pin is still in the future
   ([residual carry](../../../scripts/forecast.py#L260-L287)).
3. Before the model has a confirmed turnover or has reached the pinned time,
   the peak-latch logic deliberately forces the reported *time* forward to the
   pin, but retains `max(hi_v, observed_day_max)` as the predicted high
   ([latch logic](../../../scripts/forecast.py#L383-L413)).  Therefore “high equals
   current max” is possible without `peak_reached=true`; it is not a claim that
   the current observation is the timed peak.
4. The hybrid has a separate, real current-peak mechanism: it initializes its
   best value/time to the running maximum at the cutoff and replaces it only
   when a blended future value is strictly higher
   ([hybrid peak scan](../../../scripts/temperature_shape.py#L236-L259)).  The stored
   three-case hybrid sample did not exhibit it, but the implementation can do
   so on a flat/falling analog continuation.

The forecast code itself explicitly calls out the historical failure mode in
which an almost-flat fit could collapse its curve argmax onto the last reading;
the peak-latch guard was added to prevent that from setting `peak_reached` while
the pinned peak is still ahead ([comment and guard](../../../scripts/forecast.py#L383-L407)).

## Interpretation for the hybrid trading question

There is **no evidence in the stored live hybrid curves that the hybrid is
systematically declaring “peak now.”**  The hybrid evidence is only three
trade-time curves, however, so it is too small to certify a rate.

There is evidence that the central high is often locked to the observed maximum.
That is harmless after a real turnover, but before the pinned peak it is a
warning that the mean path is not forecasting additional warming.  It should be
treated as a calibration/reliability diagnostic, not conflated with the
`peak_reached` flag.  In particular, it would not have protected the Nov. 5
Atlanta loss by itself: that hybrid curve still forecast a 1.1 F rise and put
its peak 90 minutes ahead; its separate failure was the 15.7-minute stale
observation cutoff documented in the entry audit.

## Recommended measurement, before changing the model

Add a versioned per-forecast record containing the selected-hybrid line,
`peak_time_epoch`, `peak_reached`, most recent observation timestamp, running
maximum, scalar high, analog-member spread, and input ages.  Then report these
three prospective rates separately by station and lead time:

- peak timestamp within five minutes of the newest observation;
- predicted high within 0.1 F of the running maximum while the peak timestamp
  is still in the future;
- eventual final high exceeding the current maximum, for that second group.

The current light archive cannot supply that full hybrid audit because it is
raw-only and omits the curve/cutoff inputs; the existing input-audit document
already specifies the required immutable contract
([recommended fields](REPLAY_INPUT_AUDIT_2026-11-04.md#L76-L104)).
