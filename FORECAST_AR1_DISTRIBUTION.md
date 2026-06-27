# Forecast upgrades: solar-phase anchoring + AR(1) band + daily-high distribution

Three changes to the intraday daily-high model, from the research in
[`recent-weather-forecast/`](recent-weather-forecast/). They replace the three weakest parts of the
original harmonic-OLS forecast (see `FORECAST_MODEL.md`): the ill-conditioned free-phase mean, the
iid uncertainty band, and the absence of a tradeable per-bin probability.

## #2 — Solar-phase anchoring of the harmonic mean (`forecast.py`)

**Before:** the diurnal mean was a *free* OLS fit of `a₀ + a₁cos(ω₁t) + b₁sin(ω₁t) [+ 12-h pair]`.
Over a partial / non-sinusoidal morning that system is ill-conditioned — amplitude and phase are
nearly unidentified — so the afternoon peak drifts hours late and the extrapolated curve blows up.
This is the **"afternoon curve still climbing / absurd 150 °F high"** failure: e.g. a cloudy-morning
day reproduced a predicted high of **176 °F**.

**After:** when local midnight is known (`local_mid = day_end_epoch − 86400`), **both harmonic
phases are pinned and only their amplitudes are fit**:

- 24-h fundamental peaks at `PEAK_SEC = 15 h` local; 12-h harmonic at `PEAK2_SEC = 14 h` (it peaks
  ~1 h earlier, encoding the fast-warm / slow-cool asymmetry);
- `phase_off = t0 − local_mid` maps the relative fit time `t` back to absolute time-of-day, so all
  the existing range / band / Monte-Carlo logic is untouched;
- the basis collapses to `p = 2` (fundamental only) or `p = 3` (with the 12-h term) — tiny and
  well-conditioned, so the fit **cannot run away** while the amplitudes keep the high data-driven.

Pinning the fundamental *alone* is **not** enough (the still-free 12-h pair explodes to 128 °F on a
smooth partial arc); pinning both is the fix. Falls back to the old free-phase fit when
`day_end_epoch` is absent. The `model` string gains an `a` suffix when anchored (e.g. `harmonic-3a`).

**Verified:** cloudy-morning explosion gone (176 → smooth 79→85→91→94 as the day fills in);
real-station predicted-high MAE 0.11–0.48 °F over early-afternoon cutoffs; the forecast line now
falls in the afternoon at every station except genuinely late-peaking days (e.g. KMDW peaking
~18:00). Callers: `collector.py` / `live_dashboard.py` already passed `day_end_epoch`;
`replayer.forecasts_at` now computes LST midnight and passes it too.

## #1 — AR(1) prediction band (`forecast.py`)

**Before:** the band was the classic linear-model interval `ŷ ± 1.96·σ·√(1 + xᵀ(XᵀX)⁻¹x)`, which
assumes independent residuals and is therefore roughly constant-width and mis-centered.

**After:** an AR(1) / Ornstein–Uhlenbeck band:

- estimate the lag-1 residual autocorrelation → correlation time `tau`;
- the central line carries the current anomaly forward and decays it (persistence correction):
  `center(t) = ŷ(t) + e_last · exp(−Δ/tau)`;
- the half-width starts at ~0 right after the last reading and **fans out** to the residual spread:
  `se(t) = σ · √( (1 − e^{−2Δ/tau}) + xᵀ(XᵀX)⁻¹x )`, with `Δ = t − t_last`.

**Why:** intraday temperature residuals are strongly autocorrelated, so the iid band is the wrong
shape (too narrow / mis-centered for multi-hour extrapolation). The new band is narrow when we just
saw a reading and widens honestly with horizon.

**Verified:** on live 5-min data the band half-width goes **0.42 °F at the last obs → 5.70 °F at
+5 h** (`rho1 ≈ 0.49`), versus the old near-constant width.

The fit return now also includes `rho1` (lag-1 residual autocorrelation).

## #3 — Running-max daily-high distribution (`forecast.py`)

**New:** when `fit_and_predict(..., day_end_epoch=<LST midnight>)` is called, it returns
`high_dist` = `{ integer °F : probability }`, the distribution of the settled daily high. It is a
**running-max Monte-Carlo** (`N_SIMS = 2500`, `SIM_STEP_SEC = 900`):

- each path draws fit coefficients `β* ~ N(β, σ²(XᵀX)⁻¹)` (via a Cholesky factor `_chol`) — this is
  the amplitude/phase uncertainty that dominates early in the day and shifts the whole afternoon
  together — plus the AR(1) residual noise on top;
- it takes `final = max(running_max_so_far, simulated_peak)` and rounds to integer °F.

**Why:** the daily high is a running-max **order statistic**, not a Gaussian draw — skewed, bounded
below by what's already happened, and its uncertainty must collapse to ~0 once the peak is realized.
The `max(running_max, …)` lock and the integer rounding produce exactly that, and give a calibrated
`P(high = k)` for every contract bin.

**Verified:** replaying a real KNYC day, the distribution is tight in the morning, widest mid-day
(`ci95 ≈ 8.6 °F` around the true high), and collapses as the realized max locks in the afternoon.

## Dashboard: "Model vs market — daily-high bins"

Shared helpers live in `dashboard.py` (`build_model_markets`, `yes_prob`) and are used by the running
`live_dashboard.py` (port 8099, Synoptic+MADIS 5-min pipeline).

- For each station with a forecast distribution, every HIGH contract for the matching event date is
  paired with: **market-implied probability** (YES mid), **model probability** (summed from
  `high_dist`), and **edge** = model − market (percentage points).
- Rendered as one small table per city; a row is highlighted when `|edge| ≥ 8 pts` —
  green = model says YES is underpriced (buy YES), red = overpriced (buy NO).

Bin → YES-set rule (from the Kalshi strike fields): both floor & cap → `floor ≤ high ≤ cap`;
cap only → `high ≤ cap − 1` ("… or below"); floor only → `high ≥ floor + 1` ("… or above").

`collector.py` also passes `day_end_epoch` and embeds `high_dist` in `data/snapshot.json` for the
collector-fed dashboard path.

## Files touched

- `forecast.py` — solar-phase anchoring (both harmonics), AR(1) band, `rho1`, `_chol`, `high_dist`
  Monte-Carlo.
- `collector.py` — passes `day_end_epoch` (local midnight), embeds `high_dist` in the snapshot.
- `dashboard.py` — `yes_prob`, `build_model_markets`, API field + page section.
- `live_dashboard.py` — LST-midnight `day_end_epoch`, model-markets payload + page section; the
  AR(1) band flows into the existing chart automatically.
- `replayer.py` — `forecasts_at` now computes LST-midnight `day_end_epoch` so replays anchor (and
  build the running-max distribution) exactly like the live path.

## Cost

`build_payload` with the added Monte-Carlo measured ~0.18 s for 14 stations; worst case (early
morning, full-day horizon, ~20 stations) is a few seconds — acceptable for the 30 s browser poll on
the 2 GB box. Pure Python, no numpy, O(1) memory per path.
