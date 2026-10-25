# Weather dashboard API

Current Kalshi daily-temperature rules cite The Weather Company. NWS CLI,
MADIS and METAR values exposed here are comparison or intraday proxy data,
not verified Weather Company settlement values. `GET /api/data` includes a
`settlement_sources` array with the event's source and climate code parsed from
Kalshi rules, a link to the public TWC Daily Climate page, the observed ASOS
high so far, and dated NWS CLI reports. After August 13, 2026, NWS observation
floors no longer mark current model-market bins impossible.

Two JSON endpoints expose **everything** the live dashboard shows, so the dashboard is
fully reconstructable programmatically. The parts that need human judgment on the
dashboard — the **fit-window bar** and the **peak-time slider** — are *inputs* to the
forecast endpoint, so any what-if you can express by dragging a slider is just a query
parameter.

- **`GET /api/observations`** — the measured-data layer: every source, point,
  measurement uncertainty, and the present weather.
- **`GET /api/forecast`** — the model layer: predictions, uncertainty bands, the
  daily-high probability distribution, and the model-vs-Kalshi edge, computed for the
  fit window / peak time you pass in.

Both serve continuously from the running collector (live in-memory state; each request
is computed on demand). Base URL is the dashboard host, e.g. `http://127.0.0.1:8099`
locally, or the deployed Lightsail instance.

> There is also a legacy `GET /api/data` that returns the dashboard pre-rendered
> (SVG charts + tables). Prefer the two structured endpoints below for programmatic use.

---

## Conventions

- **Times**: `ts_utc` is ISO-8601 UTC; `epoch` is unix seconds. `*_local` fields and all
  slider inputs are **wall-clock local time** (DST-aware) for that station — the same
  clock the chart x-axis uses.
- **LST vs wall clock**: the model's day boundary and default peak are in **Local
  Standard Time** (no DST). The default peak is **15:00 LST**, which is **~4pm on the
  summer wall clock**. You pass slider inputs in wall-clock local time; the server
  converts.
- **Temperatures** are °F. **Uncertainties** are reported as a measurement
  `half_width_f` (the reading is uniform over ±half-width).
- **Stations** are ICAO ids (e.g. `KDEN`, `KOKC`). Omit `station` to get all.

---

## `GET /api/observations`

All measured weather data, per station.

### Query parameters
| param | example | default | meaning |
|---|---|---|---|
| `station` | `KDEN,KOKC` | all collected | comma list of stations |

### Response
```jsonc
{
  "now": "2026-06-28 23:32:00 UTC",
  "now_ts": 1782689520,
  "axis": {                       // shared chart x-range (all stations align on this)
    "gx0": 1782630000,            // earliest observation epoch
    "gx1": 1782703800,            // last observation + 5h forecast horizon
    "now_ts": 1782689520
  },
  "freshness": { "madis_age_sec": 30, "metar_age_sec": 29, "sixmax_age_sec": 27 },
  "n_stations": 19,
  "stations": {
    "KDEN": {
      "icao": "KDEN", "city": "Denver",
      "timezone": {
        "lst_offset_h": -7,             // Local Standard Time offset (no DST)
        "utc_offset_s": -21600,         // current DST-aware offset (MDT here)
        "label": "MT", "local_time": "17:32",
        "event_date_lst": "2026-06-28"  // the settlement day (LST calendar date)
      },
      "current": { "temp_f": 91.4, "ts_utc": "2026-06-28T23:20:00+00:00", "age_sec": 740 },
      "day_max_f": 93.2, "day_min_f": 55.4,
      "sources": {
        "madis_5min": {                 // the jagged 5-min line on the chart
          "description": "MADIS HF-ASOS, rolling 5-minute average temperature",
          "uncertainty_half_width_f": 0.9,   // whole-°C feed -> ±0.9°F
          "n": 196,
          "points": [ { "ts_utc": "...", "epoch": 1782630000, "temp_f": 71.6 }, ... ]
        },
        "metar_hourly": {               // the hollow hourly dots
          "description": "Official routine hourly METAR (whole-°F native; the 0.1°C is re-expressed)",
          "uncertainty_half_width_f": 0.5,   // whole-°F native -> ±0.5°F
          "n": 16, "points": [ ... ]
        },
        "sixmax": {                     // NWS observation proxy for TWC settlement
          "description": "NWS ASOS 6-hour maximum from the METAR 1xxxx remark; TWC settlement proxy (0.1°C)",
          "uncertainty_half_width_f": 0.09,
          "day_six_max_f": 77,          // today's highest 6h-max so far (whole °F)
          "n": 2,
          "points": [ { "ts_utc": "...", "epoch": ..., "six_c": 25.0, "six_f": 77 }, ... ]
        }
      },
      "present_weather": {              // null if no METAR weather report yet
        "raw": "-RA BR", "english": "light rain, mist",
        "is_precip": true,
        "precip_in_per_hr": 0.04, "visibility_mi": 0.75,
        "temp_f": 73.0, "dewpoint_f": 72.0, "dewpoint_depression_f": 1.0,
        "ts_utc": "...", "age_sec": 300
      }
    }
    // ... other stations
  }
}
```

Notes:
- `day_max_f` is the running observed ASOS max. Neither it nor
  `sixmax.day_six_max_f` is a proven hard bound on the current TWC settlement.
- A **large `dewpoint_depression_f`** (e.g. 45°+) marks a very dry air mass — those
  stations heat fast and the daily high is harder to forecast (the model tends to
  under-predict their sustained afternoon rise).

---

## `GET /api/forecast`

Model predictions and uncertainty per station, for a given fit window and peak time.

### Query parameters
| param | example | default | meaning |
|---|---|---|---|
| `station` | `KDEN,KOKC` | all | comma list |
| `peak` | `16:00` *or* `KDEN=19:00,KSAT=15:30` | 15:00 LST | diurnal peak time (wall-clock local). One value for all stations, or a per-station map. |
| `fit_from` | `08:00` *or* `start` *or* `KDEN=06:00` | `08:00` local | start of the data window the fit uses |
| `fit_to` | `now` *or* `17:00` | `now` | end of the data window |
| `n_sims` | `2500` | 2500 | Monte-Carlo paths for the high distribution (200–5000) |

**These two controls are the dashboard sliders:** `fit_from`/`fit_to` is the fit-window
bar (which observations the model is fit to); `peak` is the peak-time slider (1pm–7pm on
the UI, but any time is accepted here). Defaults reproduce the dashboard exactly.

`peak`, `fit_from`, `fit_to` accept either a single global value or a per-station map
using `ICAO=value` pairs. Use `start`/`now` for an open fit-window bound.

### Response
```jsonc
{
  "now": "2026-06-28 20:52:00 UTC", "now_ts": 1782679920, "n_sims": 2500,
  "inputs_help": "...",
  "n_stations": 1,
  "stations": {
    "KOKC": {
      "icao": "KOKC", "city": "Oklahoma City", "series": "KXHIGHTOKC",
      "kalshi_url": "https://kalshi.com/...", "event_date": "2026-06-28",
      "timezone": { "lst_offset_h": -6, "utc_offset_s": -18000, "local_time": "15:52" },
      "obs_max_f": 91.0,
      "inputs": {                       // the resolved controls (echoed back)
        "peak_local": "15:00 LST (default)",
        "fit_from_local": "08:00", "fit_to_local": "now",
        "fit_from_ts": 1782651600, "fit_to_ts": null,
        "peak_lst_sec": 54000, "n_obs_in_window": 135, "wx_lever_active": true
      },
      "status": "ok",                   // or "no_forecast"
      "reason": null,                   // why, when status == "no_forecast"
      "prediction": {
        "predicted_high_f": 91.9,
        "high_ci95_f": 0.3,             // 95% half-width on the predicted high
        "peak_time": { "ts_utc": "...", "local": "15:52", "reached": true },
        "model": "harmonic-2a",         // 'a' = solar-phase-pinned single-cosine fit
        "sigma_f": 0.42,                // residual std of the fit
        "rho1": 0.93,                   // lag-1 residual autocorrelation
        "wx_adjustment": null           // e.g. "rain cap" when a weather lever is active
      },
      "curve":   [ { "ts_utc": "...", "temp_f": 84.1 }, ... ],          // central forecast line
      "band_95": [ { "ts_utc": "...", "lo_f": 82.0, "hi_f": 86.2 }, ... ], // 95% prediction band
      "high_distribution": { "91": 0.097, "92": 0.896, "93": 0.007 },  // P(daily high = k °F)
      "high_distribution_stats": { "mean_f": 91.91, "std_f": 0.31, "p10_f": 91, "p90_f": 91 },
      "market": {                       // model vs live Kalshi, per daily-high bin
        "series": "KXHIGHTOKC", "kalshi_url": "...", "six_floor_f": 87,
        "bins": [
          { "label": "93° or below", "floor": null, "cap": 94,
            "model_p": 1.0, "kalshi_p": 0.955, "edge": 0.045,   // edge = model_p − kalshi_p
            "impossible": false, "kalshi_yes_bid_c": 94, "kalshi_yes_ask_c": 97,
            "ticker": "...", "volume": 1234 },
          ...
        ]
      }
    }
  }
}
```

### `status: "no_forecast"` reasons
- `before 6am local (overnight fit is unstable)` — the model is suppressed before 6am
  local; the fit on overnight-only data is unreliable.
- `fewer than 6 observations in the fit window (N)` — the window you chose is too narrow.
- `fit failed (singular/insufficient)` — degenerate data.

### Interpreting the output
- **Predicted high** = the model's daily-high point estimate; **`high_distribution`** is
  the full probability over integer °F (a running-max Monte-Carlo, so it is slightly
  above the central curve — the correct order-statistic behavior).
- **`peak_time.reached: true`** means the high is already realized (the predicted high is
  the observed max); the peak slider then has little effect.
- **`edge` = `model_p − kalshi_p`** per bin. Positive ⇒ model thinks the bin is
  underpriced (lean YES); negative ⇒ overpriced (lean NO).
- **Robustness check** (recommended before trading): call `/api/forecast` repeatedly with
  `peak` swept across the afternoon and keep only bins whose `edge` holds its sign and
  magnitude — see `peak_robustness.py`, which automates exactly this.

---

## Reconstructing the dashboard

| Dashboard element | Where to get it |
|---|---|
| 5-min jagged line + error bars | `observations` → `sources.madis_5min.points` (±`uncertainty_half_width_f`) |
| Hourly METAR dots | `observations` → `sources.metar_hourly.points` |
| 6-hour-max floor strip | `observations` → `sources.sixmax` |
| Current temp / day max / min | `observations` → `current`, `day_max_f`, `day_min_f` |
| Precip indicator (English) | `observations` → `present_weather.english` (+ `is_precip`, `precip_in_per_hr`) |
| Chart x-axis range + "now" line | `observations` → `axis` (`gx0`, `gx1`, `now_ts`) |
| Local-time x-axis labels | `observations` → `timezone` (`utc_offset_s`, `label`) |
| Forecast curve + 95% band | `forecast` → `curve`, `band_95` |
| Predicted-high marker + CI | `forecast` → `prediction.predicted_high_f`, `high_ci95_f`, `peak_time` |
| Daily-high bin probabilities | `forecast` → `high_distribution` |
| Model-vs-market table | `forecast` → `market.bins` (`model_p`, `kalshi_p`, `edge`) |
| Fit-window bar position | `forecast` input `fit_from`/`fit_to` (echoed in `inputs`) |
| Peak-time slider position | `forecast` input `peak` (echoed in `inputs`) |

---

## Surfaced opportunities (peak-time robustness)

The dashboard's **Surfaced opportunities** table only lists bins whose model-vs-Kalshi
edge is **robust to the assumed diurnal peak**. The legacy `GET /api/data` payload now
carries the precomputed sweep so the table is reconstructable:

- `surf_grid` — the peak times swept, as wall-clock-local minutes-after-midnight
  (`[720, 750, …, 1140]` = 12:00–19:00 every 30 min).
- `surfaced_sweep` — one entry per tradeable bin (6h-max-possible, priced on Kalshi):
  `{icao, city, series, subtitle, floor, cap, kalshi_p, model_ps, local_min}`, where
  `model_ps` is the model probability at each `surf_grid` peak (same order) and
  `local_min` is the station's current local time. `kalshi_p` is peak-independent, so
  `edge[i] = model_ps[i] − kalshi_p`.

**Surfacing rule** (defaults; all adjustable from the dashboard sliders/knobs). Take the
subset of swept peaks inside the **sweep interval** (default 14:00–18:00) and require the
station's `local_min` to be inside the **report window** (default 12:00–19:00). Then
surface the bin iff, over that subset:

- **YES** — ≥ `p0` (75%) of peaks have `edge > 0` **and** ≥ `p1` (25%) have
  `model_p > min_prob` (0.75) **and** `edge > min_edge` (0.20); or
- **NO** — ≥ `p0` of peaks have `edge < 0` **and** ≥ `p1` have
  `model_p < 1 − min_prob` (0.25) **and** `edge < −min_edge`.

The same sweep is reproducible from the structured layer by calling `GET /api/forecast`
with `peak` stepped across the interval and reading each bin's `model_p`/`edge`
(`peak_robustness.py` automates the analogous loop).

---

## Examples

```bash
# All observations
curl 'http://127.0.0.1:8099/api/observations'

# One station's measured data
curl 'http://127.0.0.1:8099/api/observations?station=KDEN'

# Default forecast for one station (matches the dashboard)
curl 'http://127.0.0.1:8099/api/forecast?station=KOKC'

# What-if: pin Denver's peak at 7pm and start the fit at 10am
curl 'http://127.0.0.1:8099/api/forecast?station=KDEN&peak=19:00&fit_from=10:00'

# Per-station controls in one call
curl 'http://127.0.0.1:8099/api/forecast?station=KDEN,KSAT&peak=KDEN=18:30,KSAT=15:00'

# Sweep the peak to test edge robustness (here 1pm..7pm)
for hh in 13 14 15 16 17 18 19; do
  curl -s "http://127.0.0.1:8099/api/forecast?station=KDEN&peak=${hh}:00" \
    | python3 -c 'import json,sys;s=json.load(sys.stdin)["stations"]["KDEN"];print(s["inputs"]["peak_local"], s.get("prediction",{}).get("predicted_high_f"))'
done
```
