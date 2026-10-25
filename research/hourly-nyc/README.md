# hourly-nyc — Kalshi hourly NYC temperature (KXTEMPNYCH)

Self-contained research module for the **KXTEMPNYCH** series ("Hourly Directional
NYC Temperature"). Nothing here touches or imports the live daily-high system.
Everything is dry-run: no order placement code exists in this folder.

## Market structure (verified 2026-07-07 via public API)

- One event per hour: `KXTEMPNYCH-26JUL0712` = "NYC temperature on Jul 7 at 12pm EDT".
- Each event **opens 1 hour before close** (e.g. opens 15:00Z, closes 16:00Z).
  The entire trading window is ~60 minutes → this is a nowcasting market.
- Markets are threshold binaries, `strike_type: greater`, `floor_strike` = X.99
  (e.g. "75° or above" = temp > 74.99). ~12 strikes per event, 1°F apart.
- Fractional trading enabled, linear cent pricing, quadratic fees.
- Liquidity is thin (ask-side maker quotes ~$0.01/0.99, near-zero volume in the
  events sampled). **Edge must clear wide spreads; expect maker-only entry.**

## Settlement (rules_primary, verified)

> "the temperature recorded at Central Park, New York City for <date> <HH> PM EDT
> as reported by **The Weather Company** (for coordinates KNYC)"

- Authority is TWC (weather.com), **not** NWS CLI (unlike the daily markets).
- KNYC is an AUTO ASOS in Central Park reporting hourly METARs at **:51** plus
  SPECIs. TWC's hourly-history value labeled "12 PM" is, in practice, the 11:51
  EDT METAR converted to whole °F. So the settlement variable is essentially
  **round_to_°F(METAR temp at :51 of the prior clock hour)** — i.e. it is known
  ~9 minutes *before* the market closes.
- METAR body is whole-°C; the RMK `T`-group gives 0.1°C precision
  (`T01830017` → 18.3°C). Same quantization lessons as the daily system apply:
  treat the conversion/rounding chain (0.1°C → °F → round) as a ±0.5°F band
  near bin edges, and treat "preliminary TWC data may differ from final"
  (rules_secondary) as residual settlement noise.

### The structural edge

The :51 ob usually *is* the settlement print. From :51 to close (~:00–close),
anyone watching the METAR knows the answer with near-certainty, subject only to
TWC conversion quirks. Before :51, the problem is a ≤60-minute temperature
nowcast from a fresh precise observation — far more tractable than the daily
high. The question is whether any counterparty is still quoting mispriced
levels in that window (liquidity may simply vanish).

## Data pipelines

| Source | What | Cadence | Used for |
|---|---|---|---|
| AWC `aviationweather.gov/api/data/metar?ids=KNYC` | METAR + SPECI, T-group 0.1°C | :51 hourly + SPECIs | ground truth / settlement proxy |
| NWS `api.weather.gov/stations/KNYC/observations/latest` | same obs, JSON | mirror | fallback |
| Open-Meteo `minutely_15=temperature_2m` (40.789, −73.967) | 15-min forecast curve | free, no key | intra-hour trend / delta |
| Kalshi public API `markets?series_ticker=KXTEMPNYCH` | strikes, bid/ask | poll | market side |

All are keyless public endpoints already used (or approved) by the parent repo.
Collector cadence 2–5 min is well inside quotas.

## Model (`model_hourly.py`)

Target: `T_settle` = whole-°F rounding of the :51 METAR before event close.

1. **Base**: last precise KNYC ob (T-group, °F) at time `t_obs`.
2. **Trend**: Open-Meteo minutely_15 delta `F(t_target) − F(t_obs)` — uses the
   forecast only for the *change*, never the level (bias-cancelling, same trick
   as forecast.py's solar-anchored deltas).
3. **Uncertainty**: σ(h) grows with horizon `h` = minutes from obs to target;
   calibrated constants start at σ = 0.6°F @ 10 min → 1.6°F @ 60 min, plus a
   0.29°F rounding term. Recalibrate from collected hourly METAR history
   (`backtest_hourly.py` once data accumulates).
4. Per strike: `P(yes) = P(T_settle > floor_strike)` via normal CDF on the
   continuous estimate with half-bin rounding correction.

## Files

- `obs_nyc.py` — fetch/parse KNYC METARs (0.1°C precise), latest + history
- `om_nyc.py` — Open-Meteo 15-minutely forecast curve
- `kalshi_hourly.py` — open KXTEMPNYCH events/markets via public API
- `model_hourly.py` — nowcast distribution + per-strike probabilities
- `collector_hourly.py` — poll obs+markets every 2 min → `data/hourly_YYYY-MM-DD.csv`
- `dashboard_hourly.py` — Flask dashboard on **:8110** (dry-run only)
- `data/` — gitignored runtime state

## Run

```bash
python3 research/hourly-nyc/model_hourly.py          # one-shot: model vs market table in terminal
python3 research/hourly-nyc/dashboard_hourly.py      # dashboard at http://localhost:8110
python3 research/hourly-nyc/collector_hourly.py      # logging loop (research; run locally, NOT Lightsail yet)
```

## Open questions / next steps

1. **Verify the TWC↔METAR mapping** over ~a week of settlements (collector logs
   both; compare `result` field after expiry). If TWC uses something other than
   the :51 ob, the whole model target shifts.
2. Quantify realizable liquidity — sample orderbooks across hours; strategy is
   worthless if only $0.01/0.99 quotes exist.
3. Calibrate σ(h) from logged data; consider wx-state widening (rain/frontal
   passage) reusing `fetch_metar.classify_wx` concepts.
4. Fit the low-frequency preference: the natural play is cheap tails in the
   final 20 minutes when the :51 print contradicts the market, not scalping.
