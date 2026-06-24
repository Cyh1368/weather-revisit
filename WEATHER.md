# Weather Markets — Forecast Fair-Value (side project, parked)

Status: **parked.** Built and validated a forecast→probability engine for Kalshi daily
temperature markets, but did not deploy. This doc lets us pick it back up anytime.

## Idea
Kalshi runs daily high/low temperature markets per city (`KXHIGH<CITY>`, `KXLOWT<CITY>`)
that **tile the distribution of the day's high** in ~1–2°F buckets plus tails
("85° to 86°", "87° or above", "78° or below"). Resolution = the **NWS Daily Climate
Report** for a specific station. Because weather is *forecastable from free public models*,
we can compute our own P(YES) per bucket and compare to the market — being the **informed**
quoter instead of the stale one.

## Data sources (all FREE, no API key, $0)
- **Open-Meteo Ensemble API** — `https://ensemble-api.open-meteo.com/v1/ensemble`
  Multi-model ensemble (we blend `gfs_seamless,ecmwf_ifs025,icon_seamless,gem_seamless`
  → ~122 members). Each member = one plausible forecast; the spread = uncertainty.
  Raw models are from **NOAA (GFS), ECMWF, DWD (ICON), Environment Canada (GEM)** — we just
  consume them. **Historical ensemble only goes back ~4 days** on the free tier.
- **Open-Meteo Archive API** — `archive-api.open-meteo.com` — ERA5 actual temps (≠ exact NWS
  station number; use Kalshi settlement for true outcomes).
- **Kalshi** — settled markets carry `result` (yes/no) = exact outcome; `candlesticks`
  endpoint gives historical bid/ask (the market's implied probability over time).

## Method (`weather_fair.py`)
1. For each Kalshi weather series → resolution station lat/lon (table in the file).
2. Fetch ensemble daily max (or min for Boston low) for the target date → list of members.
3. Round each member to integer °F (NWS reports integers) → empirical distribution.
4. `P(YES)` from the market subtitle:
   - "X or above" → fraction of members ≥ X
   - "X or below" → fraction ≤ X
   - "A to B"     → fraction in [A,B]

### Validation (NYC, 2026-06-25, live)
122 members, mean 81.6°F, σ=1.6. Our P(YES) tiled to ~100% and disagreed with the market
in coherent, actionable ways (e.g. 81–82° bucket: market 40/41¢, our 48% → +7¢; 83–84°:
market 28/29¢, our 22% → −6¢). The engine works and produces sane edges.

## Stations (Kalshi resolution points)
NY=Central Park · CHI=Chicago Midway · LAX=LAX · DEN=Denver Intl · MIA=Miami Intl ·
AUS=Austin-Bergstrom · PHIL=Philadelphia Intl · NOLA=New Orleans MSY · BOS=Boston Logan (LOW).

## Honest open questions (why we did NOT deploy)
1. **Are our probabilities better than the market's?** Unknown. The market is *also* priced
   off these same models — possibly bias-corrected. Our ensemble is **uncalibrated** (no
   bias correction; ensembles are typically under-dispersed → tail probs too low).
2. **A clean backtest isn't feasible free.** It needs the forecast *as issued ~24h before*
   (fixed lead). The free ensemble archive only covers ~4 days and at uncontrolled lead →
   any backtest is tiny AND look-ahead-biased (optimistic). Not trustworthy.
3. **A forecast edge is captured by VALUE-TAKING, not market-making.** A resting two-sided
   quote does NOT profit from the market drifting to our fair value — drift fills the
   *adverse* side. To monetize "our fair ≠ market," you must **cross the spread, take the
   mispriced side, and hold to resolution** (or exit if it converges). That's directional
   value betting, not MM.

## How to replicate / resume
```bash
python3 weather_fair.py          # prints our P(YES) vs live NY market for tomorrow
```
Next step if resumed: **forward paper-validation** — daily log (our P, market P) at a fixed
lead, then score Brier(ours) vs Brier(market) vs actual outcomes over ~2 weeks. Only deploy
capital (as value-taking) if our forecast is demonstrably better-calibrated after fees.

## Files
`weather_fair.py` (engine + validation), `backtest.py` (upper-bound backtest scaffold —
limited by the 4-day ensemble archive), this report.
