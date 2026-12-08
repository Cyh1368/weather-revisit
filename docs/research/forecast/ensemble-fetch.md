# Multi-model ensemble fetch

An independent cross-check on our own solar-anchored forecast. We pull
Open-Meteo's **free, no-API-key** multi-model ensemble for every dashboard
station and summarise each station's **daily-high peak temperature and peak
time** (mean ± 1σ across all ensemble members), plus a diurnal curve we overlay
on each chart.

> We do **not** trust the ensembles' *absolute* level — they are model 2 m grid
> temperatures, biased versus the ASOS sensor Kalshi settles on. What we trust is
> the **shape and timing** of the diurnal curve, as a sanity check on our fit.

---

## Where the code lives

| File | Role |
|------|------|
| **`fetch_ensemble.py`** | The fetcher. `GEO` (station coords), `MODELS`, `fetch_station()`, `fetch_all()`. Runnable standalone for a CLI smoke test. |
| `live_dashboard.py` | Wires it in: `refresh_ensemble()`, the `ENSEMBLE_REFRESH_SEC` loop cadence, `STATE["ensemble"]`, the payload's `ensemble` list, and the chart overlay / checkbox / `#etable` UI. |
| `dashboard.py` | `build_chart(..., ens=...)` draws the pink overlay (`<g class="ens-overlay">`, hidden by default). |

---

## How long it takes

- **~1 second per station.**
- **~75 seconds for all 19 stations** (measured: 74.3 s).

The wall time is **not** compute — it's Open-Meteo's per-minute rate limit. We
fetch sequentially, so the API spaces the calls out. This is why:

- The dashboard refreshes the ensemble on its **own slow cadence**
  (`ENSEMBLE_REFRESH_SEC = 1800`, i.e. every 30 min). The underlying NWP models
  only run a few times a day (~every 6 h), so polling faster buys nothing.
- After a dashboard **restart**, the first ensemble fetch finishes ~75 s in.
  Until then the `#etable` shows "No ensemble data yet" and the per-chart
  checkbox reads "ensemble n/a".
- An occasional single station can be dropped on a transient timeout/throttle;
  `fetch_all()` simply omits it (you may see 18/19 on one cycle, 19/19 the next).

---

## How to do an ensemble fetch

### 1. From the command line (smoke test)

```bash
python3 scripts/fetch_ensemble.py
```

Prints, per station: member count, peak temp (mean ± σ), peak clock time (± σ).

### 2. From Python (one station)

```python
import fetch_ensemble, live_dashboard as L

d = fetch_ensemble.fetch_station("KDEN", L.ICAO_TO_TZ["KDEN"])
print(d["peak_temp_mean"], d["peak_temp_sd"], d["peak_hr_mean"])
```

### 3. From Python (all stations)

```python
import fetch_ensemble, live_dashboard as L

res = fetch_ensemble.fetch_all(L.STATIONS, L.ICAO_TO_TZ)   # ~75 s, {ic: summary}
```

`fetch_all(stations, tz_by_ic, now=None)` takes a list of ICAOs and an
`ic -> IANA timezone` map (used to pick each station's *current local calendar
day* for peak detection). Stations that error are omitted.

### 4. In the live dashboard

It happens automatically — `refresher_loop()` calls `refresh_ensemble()` every
`ENSEMBLE_REFRESH_SEC` and caches the result in `STATE["ensemble"]`. No action
needed. To force an immediate refresh in a running process:

```python
import live_dashboard
live_dashboard.refresh_ensemble()    # blocks ~75 s, then STATE is updated
```

---

## What each station summary contains

`fetch_station()` returns a dict:

| Key | Meaning |
|-----|---------|
| `n` | number of ensemble members contributing |
| `curve` | `[[epoch_s, mean_temp_f], …]` ensemble-mean diurnal curve (the chart overlay line) |
| `band` | `[[epoch_s, lo_f, hi_f], …]` member min/max envelope (the faint overlay band) |
| `peak_temp_mean` / `peak_temp_sd` | per-member daily-high temp, mean ± σ (°F) |
| `peak_temp_min` / `peak_temp_max` | member spread of the daily high (°F) |
| `peak_hr_mean` | per-member peak clock time, mean (decimal local hours) |
| `peak_hr_sd_min` | σ of the peak time, in minutes |

All timestamps are **UTC epoch seconds** (`timeformat=unixtime`), so they drop
straight onto the chart's shared x-axis with no timezone juggling. Peak
detection is restricted to the station's **current local calendar day**.

---

## Data source details

- **Endpoint:** `https://ensemble-api.open-meteo.com/v1/ensemble`
- **Models:** `gfs_seamless,icon_seamless,ecmwf_ifs025,gem_global` — four
  independent global ensemble systems (NOAA GFS, DWD ICON, ECMWF IFS, Canadian
  GEM), ~140 members combined → the widest cross-source spread.
- **Params:** `hourly=temperature_2m`, `forecast_days=2`,
  `temperature_unit=fahrenheit`, `timeformat=unixtime`, `timezone=GMT`.
- **No API key required.** Be polite with the cadence — the free tier is
  rate-limited, which is exactly why the full sweep takes ~75 s.

To add/remove a station, edit `GEO` in `fetch_ensemble.py` (it must also be in
the dashboard's `STATIONS`). To change which models contribute, edit `MODELS`.
