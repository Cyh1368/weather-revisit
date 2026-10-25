# 06 — Data Sources for Settlement Truth & Supplementary Signal

Concrete, practical landscape of the feeds that matter: (a) the ground-truth observations settlement
is based on, and (b) the supplementary forecast/observation feeds worth ingesting. All sources below
are free unless noted. Ranked for this 2 GB box at the end.

## 0. What you're actually predicting — the settlement object

This determines everything downstream.

**Kalshi** settles daily-high markets on the **NWS Daily Climate Report (CLI)** "Maximum" for a
*specific named station*, in **whole °F**. Verified per-city station map (from Kalshi's own
`contract_terms` PDFs at `https://kalshi-public-docs.s3.amazonaws.com/contract_terms/<TICKER>.pdf`):

| City | Station | PDF |
|---|---|---|
| NYC | **KNYC** (Central Park) | NHIGH |
| Chicago | **KMDW** (Midway — *not* O'Hare/KORD) | CHIHIGH |
| LA (airport ticker) | **KLAX** | LAXHIGH |
| LA (downtown ticker) | **KCQT/USC** — separate contract | LAHIGH |
| Austin | **KAUS** (Bergstrom — *not* Camp Mabry/KATT) | AUSHIGH |

> ⚠ The repo's `collector.py` SERIES map should be cross-checked against these — settling against the
> wrong Austin or Chicago station is a real, tradeable error.

Key Kalshi mechanics (NHIGH.pdf):
- **Day boundary:** midnight-to-midnight **Local Standard Time year-round** (during DST the "day" is
  1:00 AM → 12:59 AM clock time).
- **Strikes:** 1 °F increments; ">56" is strict (exactly 56 fails); "between X and Y" inclusive.
- **Determination delayed to 11 AM ET if** the high is inconsistent with the 6-hr/24-hr METAR highs,
  or a later report lowers the high — i.e. Kalshi reconciles the CLI against the ASOS 6-hour/24-hour
  max groups. Preliminary value locks; later revisions ignored.

**Polymarket is different** — resolves off **Wunderground** at the airport ASOS gauge, often a
*different station* (e.g. Polymarket NYC = **KLGA**, not KNYC). KNYC and KLGA routinely differ several
°F — **the two platforms' NYC markets are not fungible.** Polymarket (raw running METAR max) locks
once the diurnal peak passes; Kalshi can still swing on CLI-vs-METAR reconciliation.

## 1. Surface observations (ground truth) & the rounding trap

How the official number is built (ASOS User's Guide, `weather.gov/media/asos/aum-toc.pdf`, Ch. 3):
1. Sensor resolution 0.1 °F; a **5-minute average** recomputed every minute.
2. That 5-min average is **rounded to whole °F, then converted to nearest 0.1 °C** and reported
   (midpoints round up).
3. The **official daily max is the highest 5-minute running-average value, in whole °F**, published
   next morning in the CLI / F6(CF6) form.

**The rounding trap (load-bearing):** the METAR *body* shows whole °C; the *remarks T-group* shows
tenths °C — but those tenths are a whole-°F value converted to °C, **not** an independent
high-precision measurement. **Do not reconstruct the daily high by converting whole-°C METAR back to
°F** — the F→C→F double rounding produces **±1–2 °F errors** (NWS LOX `weather.gov/lox/asostemperature`;
IEM "Wagering on ASOS Temperatures"). Prefer: the ASOS **DSM** (Daily Summary Message), the synoptic
**6-hour "1-group"** (`1sTxTxTx`, tenths °C at 00/06/12/18 UTC), and the **calendar-day "4-group"**.

**Cadence:** routine METAR hourly, transmitted in the **:50–:59 window** (KLAX :53). In the US,
**SPECIs do not fire on temperature** — a transient peak between hourly reports may never appear as a
SPECI yet still set the internal daily max. Sub-hourly archives (NCEI **5-min = DSI-6401**, **1-min =
DSI-6405** — note these labels are the reverse of the common assumption) are **monthly → weeks of
latency**; real-time 1-minute data is **not public**. The freshest public running-max signal is the
5-minute METAR / cycle obs, accepting the whole-°C caveat.

## 2. Observation access (real-time)

| Source | Endpoint | Cadence / latency | Notes |
|---|---|---|---|
| **AviationWeather.gov API** ⭐ | `aviationweather.gov/api/data/metar?ids=KNYC&format=json` | ~1 min cache | 100 req/min, set User-Agent; no key |
| **NWS tgftp cycle files** | `tgftp.nws.noaa.gov/data/observations/metar/cycles/<HH>Z.TXT` | minutes | one ~2 MB GET/hr returns *every* station |
| **api.weather.gov** | `/stations/{id}/observations/latest` | nominal ~20 min, but delays up to hours | don't use as sole source |
| **Synoptic / Mesonet** | `api.synopticdata.com/v2/stations/latest` + `/latency` | **seconds** | token; QC flags; mesonet breadth |
| **IEM** | `mesonet.agron.iastate.edu` (CSV archive + live JSON) | near-real-time live; 1-min lags days | 1 req/s |
| **NCEI ISD / MADIS** | global-hourly / madis-data.ncep | daily / real-time | archival / heavy netCDF |

**Obs recommendation:** primary = **AviationWeather JSON** (no key, ~1 min); fallback = **tgftp cycle
file**; add **Synoptic** for seconds-level latency + QC. The repo already uses NWS .TXT + AviationWeather
— that is the right backbone.

## 3. Short-range NWP (ranked for sub-day station temperature)

| Model | Res | Update | Horizon | Latency | Access (free, `--no-sign-request`) |
|---|---|---|---|---|---|
| **HRRR** ⭐ | 3 km | hourly | 18 h (48 h at 00/06/12/18Z) | ~50–90 min | AWS `noaa-hrrr-bdp-pds`; Herbie; NOMADS |
| **RTMA** | 2.5 km | hourly **analysis** | nowcast | ~30–60 min | AWS `noaa-rtma-pds` |
| **RTMA-RU** | 2.5 km | **every 15 min** | nowcast | <20 min | `noaa-rtma-pds` |
| **URMA** | 2.5 km | hourly | analysis of record | ~6 h | feeds NBM |
| **RAP** | 13 km | hourly | 21 h (51 h ×4/day) | ~50 min | AWS `noaa-rap-pds` |
| **RRFS/REFS** | ~3 km | hourly | 18 h det / 84 h | TBD | op **2026-08-31**; replaces NAM/SREF/HREF — *not* HRRR/RAP in v1 |

**HRRR is the best raw short-range model** for next-few-hours 2-m temperature at a fixed airport;
**RTMA/RTMA-RU** are the companion current-conditions grids for bias-correction.

**GRIB2 byte-range subsetting (critical for 2 GB):** each GRIB2 has a `.idx` of per-message
byte-offsets — HTTP Range-request *only the 2-m TMP message* (~1 MB), then nearest-neighbor the
airport lat/lon (Herbie `pick_points`). But subsetting is per-variable, not per-region — each message
is still the full grid.

## 4. Statistical / blended guidance (highest value per unit effort)

### NBM — National Blend of Models ⭐
2.5 km CONUS, **hourly**, calibrated against URMA, probabilistic MaxT/MinT. **Station text bulletins**
(hourly, >9,000 stations) are the key low-memory products:
- **NBH** = hourly, hours 1–25 — TMP + std-dev (**no percentiles**).
- **NBS** = 3-hourly, hours 6–72 — adds daytime-max/night-min.
- **NBP** = probabilistic — temperature **percentiles 10/25/50/75/90** + mean + std-dev.
- **Gridded NBM** carries **1st–99th percentile** MaxT/MinT grids (GRIB2).

Access: AWS `noaa-nbm-grib2-pds`; NOMADS text `nomads.ncep.noaa.gov/txt_descriptions/BLEND_txt.html`;
portal `blend.mdl.nws.noaa.gov/nbm-text`.

### LAMP — Localized Aviation MOS Program ⭐
Hourly-updated **station MOS** for 2,000+ airports (post-processes GFS-MOS with recent obs). 2-m
TMP/DPT etc.; **updates hourly, ceiling/visibility every 15 min inside 3 h**. Horizon **38 h** (LAV
text bulletin caps at 25 h; **LEV** extends 26–38 h). Access: text + BUFR at
`nomads.ncep.noaa.gov/pub/data/nccf/com/lmp/prod`; Gridded LAMP (GLMP) GRIB2.

### Legacy MOS (frozen — migrate to NBM)
GFS-MOS **MAV** (6–72 h) / **MEX** (24–192 h); NAM-MOS **MET**. Station text via
`weather.gov/mdl/mos_getbull`.

### Global / ensemble (longer range)
GFS ~13 km; **GEFS 31 members** (v12); NAM 12 km; **ECMWF IFS HRES ~9 km / ENS 51 members** —
**ECMWF Open Data** free, 0.25° GRIB2, CC-BY-4.0 (commercial OK with attribution).

### Open-Meteo (unified API — already used here)
`api.open-meteo.com/v1/forecast` serves GFS, **HRRR (3 km hourly)**, **NBM Conus (2.5 km hourly)**,
NAM, ICON, ECMWF as JSON — *no GRIB parsing*. Ensemble endpoint `/v1/ensemble` (GEFS-31, ECMWF-51,
ICON-EPS). **Free tier is explicitly non-commercial** (10k/day, 600/min) — a live trading system
likely needs a paid plan (`customer-api.open-meteo.com`).

## 5. Practical ranking for the 2 GB box

The stack already has the two heaviest cost centers: **METAR = the live running max** (the single most
important late-day variable) and **Open-Meteo ensembles = calibrated spread**. The gaps are a
*station-localized, calibrated, hourly short-range* forecast and clean ground truth.

**#1 — NBM station text (NBH hourly 1–25 h + NBP percentiles).** NOAA's flagship calibrated blend.
Tiny fixed-width ASCII, ~zero memory, hourly, keyed to the exact settlement ICAO. NBP's 10/25/50/75/90
MaxT percentiles are a ready-made prediction interval for "given the running max, will remaining hours
exceed strike X." **Best complexity-adjusted edge** — and it directly supplies the **NWP prior** the
anchoring design needs ([`04 §4`](04-data-fusion-nwp.md)).

**#2 — LAMP station text (LAV/LEV).** Hourly station MOS with **15-min cadence inside 3 h** — the
tightest loop for the late-afternoon "is the peak in?" call. Tiny text. Complements NBM (sharper in
0–12 h; NBM better calibrated further out).

**#3 (conditional) — RTMA**, only as a truth cross-check if a station's METAR proves flaky (it's
GRIB2 → the memory burden to avoid).

**Do NOT add raw HRRR GRIB2 parsing.** HRRR's 3 km hourly is the best raw short-range signal, but
native GRIB2 decoding (eccodes/pygrib) is the worst memory-and-latency offender for a 2 GB box — and
**HRRR-hourly point data is already available as JSON via Open-Meteo.** Per the `lightsail-2gb-csv-readers`
memory, pulling HRRR as JSON = good; parsing HRRR GRIB = the thing most likely to kill the box.

**Net:** add **NBM station text (NBH+NBP)** and **LAMP station text (LAV/LEV)** — both tiny,
station-keyed, hourly ASCII that directly model the remaining-hours max against the live METAR running
max; get any HRRR via Open-Meteo JSON; skip raw HRRR/RTMA GRIB.

## 6. Corrections worth checking against existing code

1. **DSI labels reversed:** DSI-6401 = 5-minute ASOS, DSI-6405 = 1-minute.
2. **Kalshi Austin = KAUS (Bergstrom), not KATT (Camp Mabry).**
3. **NBH carries no temperature percentiles; NBP carries only 10/25/50/75/90; only gridded NBM spans
   1–99.**
4. **LAMP temp horizon is 38 h** (LAV alone caps at 25 h; LEV extends to 38 h).
5. **GEFS = 31 members** (v12), not 21.
6. **Don't reconstruct the daily high from whole-°C METAR** — use DSM / 6-hour 1-group / 4-group.

### Highest-value primary URLs
- ASOS User's Guide — `weather.gov/media/asos/aum-toc.pdf`
- NWS LOX "how temperature is reported" — `weather.gov/lox/asostemperature`
- IEM "Wagering on ASOS Temperatures" — `mesonet.agron.iastate.edu/onsite/news.phtml?id=1469`
- Kalshi contract terms — `kalshi-public-docs.s3.amazonaws.com/contract_terms/{NHIGH,CHIHIGH,LAXHIGH,AUSHIGH}.pdf`
- NBM — `vlab.noaa.gov/web/mdl/nbm`; AWS `registry.opendata.aws/noaa-nbm/`
- LAMP — `vlab.noaa.gov/web/mdl/point-lamp`
- HRRR — `rapidrefresh.noaa.gov/hrrr/`; Herbie GRIB2 subsetting — `herbie.readthedocs.io`
- Open-Meteo — `open-meteo.com/en/docs/gfs-api`

> Flagged: an "NBM v5.0 (May 2026)" version string could not be uniformly confirmed across primary NWS
> sources — verify before hard-coding any version-specific parsing.
