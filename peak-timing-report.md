# Observed Daily-High Peak Timing by Station

**Question:** roughly *when* does each station's temperature peak, and for how long does
it sit near its high? Dry days only — rain/storms produce a flat, suppressed, early-
or non-peaking curve that tells us nothing about the normal diurnal clock.

**Status:** first cut, 2 days of data (2026-06-27, 2026-06-28). Structure is deliberately
modular so each new day slots in and sharpens the per-station estimate. See
[How to extend](#how-to-extend).

---

## Method (so the numbers are interpretable)

- **Source:** `data/temp5min_<day>.csv` — our rolling 5-minute MADIS temperature, in °F.
- **Time base:** every timestamp converted to the station's **local wall-clock** time
  (DST-aware, `ICAO_TO_TZ`). "Peak at 3pm" means 3pm *where the station is*.
- **Peak center (`argmax`):** the 5-min sample with the day's highest temperature.
- **Near-high window:** the span between the first and last time the temperature is within
  **1.8 °F** of the day's max. 1.8 °F ≈ one whole °C, which is the real resolution of the
  MADIS feed (see `metar-whole-f-quantization` / `madis-1c-quantization-bias`), so this
  window is "the time spent in the top temperature band" — the plateau the question is about.
- **Possible peak range:** the realistic window the daily peak can fall in, formed by
  bracketing the **observed daily argmax** (the single hottest reading) across all clean days
  and padding by the flat-top width. It is wider than the "default pin" (a point estimate) and
  is the band the peak slider is meant to span. Wet/frontal days are excluded from the range.
- **Weather:** present-weather codes and precip pulled from the **IEM ASOS archive** for the
  same local day. A day is flagged **WET** if any precipitation code (RA/TS/SH/DZ/…) appears
  during local 08:00–20:00. Fog/haze/mist (FG/BR/HZ) are *not* counted as wet (they don't
  wet the thermometer) but are noted because marine/fog days still distort the peak.

**Caveats (current):**
- Only 2 days → single-day estimates where the other day was wet are **low confidence**.
- Quantization makes the plateau look like discrete °C steps; the window edges are ±~5 min.
- A couple of cool frontal days (Boston/Philadelphia 06-27) had their max **overnight** —
  those have no real afternoon peak and are excluded from the consensus, not averaged in.

---

## TL;DR — dry-day peak window per station

Grouped by timezone (East → West). **Default pin** = the per-station peak the model now
defaults to (`PEAK_PRIOR_LST_H`, set to the most-likely peak). **Possible peak range** =
the realistic spread the peak can fall in, bracketing the observed daily peaks plus the
flat-top width (this is what the peak slider, floor now 11am, lets you explore). Pattern
flags the diurnal personality.

| Station | City | Default pin | Possible peak range | Pattern | Confidence |
|---|---|---|---|---|---|
| KMIA | Miami | 12:00pm | **11:30am–2:00pm** | Tropical: peaks **early**, long flat top, PM storms | med (1 dry day) |
| KATL | Atlanta | 3:30pm‡ | **12:00–5:00pm** | Climbs into mid-late afternoon | med (1 dry day) |
| KPHL | Philadelphia | 1:00pm | **1:00–4:00pm** | Broad afternoon | med (1 dry day) |
| KDCA | Washington DC | 4:00pm† | **~2:00–4:30pm** (provisional) | **Both logged days rained** — no clean read | none |
| KBOS | Boston | 1:30pm | **~10:00am–5:00pm** | Marine/sea-breeze — **very variable** (see note) | low |
| KMDW | Chicago | 2:30pm | **1:30–4:30pm** | Broad afternoon | med (1 dry day) |
| KMSP | Minneapolis | 3:00pm | **2:00–5:00pm** | Broad afternoon | med (1 dry day) |
| KMSY | New Orleans | 2:30pm | **1:30–4:00pm** | Gulf, afternoon | med (1 dry day) |
| KDFW | Dallas | 2:30pm | **1:30–5:30pm** | Hot, broad ~5h top | **high (both dry)** |
| KHOU | Houston | 12:30pm | **11:30am–4:30pm** | Gulf: peaks **early**, very long flat top | **high (both dry)** |
| KOKC | Oklahoma City | 2:30pm | **2:00–5:00pm** | Afternoon | med (1 dry day) |
| KSAT | San Antonio | 3:30pm | **2:30–5:00pm** | Afternoon | **high (both dry)** |
| KAUS | Austin | 3:00pm | **2:00–5:00pm** | Afternoon | **high (both dry)** |
| KDEN | Denver | 4:00pm† | **3:00–5:30pm** | **Late** (altitude/upslope) | **high (both dry)** |
| KPHX | Phoenix | 3:00pm‡ | **1:00–5:00pm** | Desert: climbs to a late-afternoon peak | **high (both dry)** |
| KLAS | Las Vegas | 3:30pm | **3:00–5:30pm** | Desert, mid–late PM | **high (both dry)** |
| KLAX | Los Angeles | 12:30pm | **11:30am–3:00pm** | Coastal: peaks **early** | **high (both dry)** |
| KSEA | Seattle | 4:00pm | **3:00–5:30pm** | **Late** afternoon | **high (both dry)** |
| KSFO | San Francisco | 11:30am | **11:00am–1:30pm** | Marine: peaks **early**, variable | med (both dry, noisy) |

† KDCA and KDEN use the global 15:00-LST fallback (no clean / genuinely-late data), not a fitted prior.
‡ KATL and KPHX were **corrected off their early argmax to mid-afternoon** (2026-06-29): a single
flat-top day made their argmax look early (~1pm / ~1:30pm), but they actually keep CLIMBING through
the afternoon, so an early pin made the model badly under-predict the high (KPHX 93° vs a Kalshi-implied
103°; KATL 90° vs 97°) and manufacture a false "≤92 / ≤99 at ~100%" edge. The lesson: pin where the max
is *reached*, not at an early argmax — coastal/Gulf stations reach max early and hold/decline (keep them
early), continental/desert stations climb into mid-late afternoon (pin later).

### Evidence — the observed daily peak (hottest reading) per day

The *range* above is grounded in where the single hottest 5-min reading actually landed each
day (local time). `*` = 06-29 is today/partial (peak may still be ahead); `(wet)` days are
excluded from the range.

| Station | 06-27 | 06-28 | 06-29* |
|---|---|---|---|
| KMIA | 12:25pm (wet) | **12:00pm** | 11:10am |
| KATL | 2:50pm (wet) | **1:25pm** | 11:35am |
| KPHL | 1:35am (wet) | **1:05pm** | 11:45am |
| KDCA | 2:35pm (wet) | 3:05pm (wet) | 12:10pm |
| KBOS | 1:00am (frontal) | **4:40pm** | 9:40am |
| KMDW | **2:25pm** | 7:00pm (wet) | 10:45am |
| KMSP | **3:00pm** | 3:40pm (wet) | 10:30am |
| KMSY | 12:15pm (wet) | **2:50pm** | 10:45am |
| KDFW | **2:25pm** | **2:30pm** | 11:00am |
| KHOU | **12:35pm** | **12:40pm** | 10:45am |
| KOKC | **4:00pm** | **2:20pm** | 10:55am |
| KSAT | **3:50pm** | **3:30pm** | 11:10am |
| KAUS | **2:45pm** | **3:10pm** | 11:10am |
| KDEN | **3:30pm** | **4:30pm** | 9:55am |
| KPHX | **2:15pm** | **12:50pm** | 9:10am |
| KLAS | **3:35pm** | **3:20pm** | — |
| KLAX | **12:00pm** | **12:45pm** | 8:35am |
| KSEA | **3:40pm** | **4:40pm** | — |
| KSFO | **11:20am** | **11:55am** | 7:55am |

**Boston caveat:** its three logged days peaked at ~1am (frontal/cool, max overnight), 4:40pm,
and ~9:40am (today, sea-breeze) — a genuine ~10am-to-5pm spread. No single default is reliable;
the 1:30pm pin is a compromise and the **turnover guard** is what actually protects it on early
days. This is why its confidence is "low."

**Headline patterns worth remembering for the model's peak prior:**
- **Early peakers (~noon–1pm):** Miami, Houston, Los Angeles, San Francisco — coastal/Gulf/
  tropical, sea-breeze or marine influence caps the afternoon.
- **Late peakers (~3:30–5pm):** Denver, Seattle — and Boston on marine days.
- **Long flat tops (4–6 h near the high):** Phoenix, Houston, Dallas, San Antonio, Atlanta —
  the "which exact hour" matters least here.
- The dashboard's default pin of **15:00 local** is a decent center for the interior
  (DFW/SAT/AUS/DEN/LAS) but **too late** for the coastal/Gulf/tropical set (MIA/HOU/LAX/SFO).

---

## Raw observations (per station-day)

Both days shown; **WET** rows are excluded from the consensus above. `max` in °F (rolling
5-min). Window = first–last time within 1.8 °F of the max, local time.

| Station | Day | max °F | argmax | Near-high window | hrs | Weather |
|---|---|---|---|---|---|---|
| KATL | 06-27 | 93.2 | 14:50 | 13:15–17:55 | 4.7 | **WET** −RA |
| KATL | 06-28 | 93.2 | 13:25 | 12:20–19:25 | 7.1 | dry |
| KAUS | 06-27 | 95.0 | 14:45 | 13:40–18:25 | 4.8 | dry |
| KAUS | 06-28 | 95.0 | 15:10 | 13:30–18:30 | 5.0 | dry |
| KBOS | 06-27 | 71.6 | 01:00 | 01:00–13:15 | 12.2 | dry (fog/marine; **max overnight — excluded**) |
| KBOS | 06-28 | 75.2 | 16:40 | 13:30–17:35 | 4.1 | dry (BCFG/BR/FG/HZ) |
| KDCA | 06-27 | 84.2 | 14:35 | 13:45–17:40 | 3.9 | **WET** −RA |
| KDCA | 06-28 | 75.2 | 15:05 | (all day) | — | **WET** −DZ/−RA (rained out) |
| KDEN | 06-27 | 96.8 | 15:30 | 14:35–18:15 | 3.7 | dry |
| KDEN | 06-28 | 93.2 | 16:30 | 15:55–17:50 | 1.9 | dry |
| KDFW | 06-27 | 96.8 | 14:25 | 13:25–18:20 | 4.9 | dry (brief −RA, not daytime-wet) |
| KDFW | 06-28 | 96.8 | 14:30 | 13:20–18:00 | 4.7 | dry |
| KHOU | 06-27 | 93.2 | 12:35 | 11:20–18:20 | 7.0 | dry |
| KHOU | 06-28 | 93.2 | 12:40 | 11:05–17:50 | 6.8 | dry |
| KLAS | 06-27 | 96.8 | 15:35 | 15:10–17:35 | 2.4 | dry |
| KLAS | 06-28 | 93.2 | 15:20 | 14:25–19:30 | 5.1 | dry |
| KLAX | 06-27 | 73.4 | 12:00 | 12:00–14:15 | 2.2 | dry |
| KLAX | 06-28 | 71.6 | 12:45 | 12:20–17:35 | 5.2 | dry |
| KMDW | 06-27 | 77.0 | 14:25 | 11:55–18:05 | 6.2 | dry |
| KMDW | 06-28 | 82.4 | 19:00 | 19:00–20:10 | 1.2 | **WET** late −RA |
| KMIA | 06-27 | 91.4 | 12:25 | 12:25–16:30 | 4.1 | **WET** +RA/TS |
| KMIA | 06-28 | 91.4 | 12:00 | 12:00–17:35 | 5.6 | dry |
| KMSP | 06-27 | 80.6 | 15:00 | 13:25–19:55 | 6.5 | dry |
| KMSP | 06-28 | 82.4 | 15:40 | 15:40–15:45 | 0.1 | **WET** +TSRA (severe) |
| KMSY | 06-27 | 91.4 | 12:15 | 12:15–13:20 | 1.1 | **WET** +RA/TS |
| KMSY | 06-28 | 93.2 | 14:50 | 13:05–17:25 | 4.3 | dry |
| KOKC | 06-27 | 95.0 | 16:00 | 13:55–18:05 | 4.2 | **WET** +TSRA (storms) |
| KOKC | 06-28 | 91.4 | 14:20 | 14:20–18:45 | 4.4 | dry |
| KPHL | 06-27 | 78.8 | 01:35 | 01:00–11:45 | 10.8 | **WET** −RA (max overnight) |
| KPHL | 06-28 | 82.4 | 13:05 | 13:05–19:25 | 6.3 | dry |
| KPHX | 06-27 | 107.6 | 14:15 | 12:50–18:40 | 5.8 | dry |
| KPHX | 06-28 | 102.2 | 12:50 | 12:30–18:45 | 6.2 | dry |
| KSAT | 06-27 | 93.2 | 15:50 | 13:45–18:35 | 4.8 | dry |
| KSAT | 06-28 | 93.2 | 15:30 | 13:45–18:25 | 4.7 | dry |
| KSEA | 06-27 | 69.8 | 15:40 | 15:35–18:25 | 2.8 | dry |
| KSEA | 06-28 | 68.0 | 16:40 | 13:25–17:30 | 4.1 | dry |
| KSFO | 06-27 | 66.2 | 11:20 | 09:55–17:35 | 7.7 | dry (BR/HZ marine) |
| KSFO | 06-28 | 73.4 | 11:55 | 11:55–13:25 | 1.5 | dry (HZ) |

---

## How to extend

The report is meant to get better with more days, not be rewritten:

1. **Regenerate the data:** `scratchpad/peak_analysis.py` reads every `data/temp5min_<day>.csv`,
   computes per-(station, local-day) max / argmax / near-high window, and joins IEM present
   weather. Add days by extending its `DAYS` list (or have it auto-glob the directory).
2. **Append, don't overwrite:** add new rows to the *Raw observations* table; only revise a
   station's *TL;DR* row when a new **dry** day shifts the estimate.
3. **Confidence ladder:** 1 dry day = med, ≥2 consistent dry days = high, conflicting = note
   the spread. Promote a station's confidence as dry days accumulate.
4. **Things to layer in as data grows:**
   - separate **weekday vs synoptic regime** (a cold front shifts the whole curve);
   - widen/narrow the near-high threshold once we have enough days to see the true plateau;
   - cross-check against the **official hourly METAR** max-time, not just MADIS 5-min;
   - feed the per-station peak center back into the model as the **default `peak_sec` prior**
     (replacing the flat 15:00 pin) — especially the early-peaking coastal set.
