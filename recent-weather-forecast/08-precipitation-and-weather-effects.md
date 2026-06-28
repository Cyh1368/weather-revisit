# 08 — Weather Conditions (Precipitation, Mist, Cloud) and the Daily-High Forecast

How present weather — rain, drizzle, fog/mist, overcast — changes the intraday temperature curve,
why our current model is blind to it, and a concrete, low-risk way to make the forecast
weather-aware. **Motivating case: 2026-06-28, Washington DC (KDCA) reporting `-RA BR`, light rain
+ mist, ~0.02 in/hr.** On a day like this the harmonic fit happily extrapolates a *dry-day*
afternoon amplitude and can over-predict the daily high by several °F.

This document fixes a specific instance of **Gap A** ([`01`](01-current-model-and-gaps.md)): the mean
is mis-estimated because the model has **no exogenous information**, and cloud/precip is "the dominant
control on diurnal amplitude" (Zhong et al. 2023; see [`02 §4.3`](02-diurnal-shape-models.md)).

---

## 1. What we already have (and aren't using)

`fetch_metar.fetch_wx(icaos)` already returns, per station:

```python
{"wx": "-RA BR", "precip_in": 0.02, "visib": 5.0, "ts": <epoch>}
```

- `wx` — raw METAR present-weather string. `fetch_metar.is_precip()` and `dashboard.wx_has_precip()`
  already classify precipitation-reaching-ground tokens (`DZ RA SN SG IC PL GR GS UP`, plus `SH`/`TS`).
- `precip_in` — the API's hourly precipitation accumulation (inches).
- `visib` — visibility (miles); low visibility corroborates fog/heavy precip.

`live_dashboard.py:253` fetches this every cycle and `dashboard.build_chart(..., wx=...)` draws a
coloured precip indicator (blue rain, grey obscuration, green dry). **But the data flow stops at the
chart.** `forecast.fit_and_predict()` receives only `(epoch, temp_f)` tuples and half-widths — it
never sees `wx`, so every day is modelled as if the sky were the same. The plumbing to make the
forecast weather-aware is **80% built**; only the last hop into the model is missing.

What is *not* yet fetched but trivially available from the same METAR JSON: **dewpoint** (`dewp`).
This turns out to be the single most useful physical covariate (see §3.3), so the proposal adds it.

---

## 2. The physics — how each phenomenon moves the curve

### 2.1 Cloud / overcast (the master variable)

Diurnal temperature range (DTR) is set by the surface radiation balance. Clouds cut incoming
shortwave by day (lower Tmax) and trap outgoing longwave by night (higher Tmin), so **overcast
collapses the diurnal amplitude**. Zhong et al. 2023 (*Nat. Commun.* 14:7189) attribute DTR variation
to cloud cover over **83.5% of land**. Clear → big swing, high & late peak; overcast → small swing,
muted & flat peak. METAR cloud groups (`BKN`/`OVC`) carry this directly, but for our purposes precip
and low visibility are a sufficient proxy for "thick cloud is present."

### 2.2 Active precipitation (rain / drizzle / snow / thunder)

Rain does three cooling things simultaneously:

1. **Shortwave blocking** — rain implies thick cloud, so solar heating is already suppressed.
2. **Evaporative / wet-bulb cooling** — falling drops and a wet surface evaporate, consuming latent
   heat. During steady rain, surface air temperature is dragged **toward the wet-bulb temperature**
   `Tw` (between `T` and dewpoint `Td`) and tends to *plateau* there.
3. **Cold downdrafts** (convective rain / `TS`) — can drop temperature several °F in minutes.

**Net effect on the daily high:** once steady precip sets in, the temperature curve flattens; the
remaining rise above the current reading is small (typically a few °F at most), and the *risk is
asymmetric to the downside*. The afternoon "peak" the dry harmonic fit projects is largely fictional.

> Timing caveat: a lot of warm-season rain is *afternoon convection that fires after the peak is
> already in* (e.g. 3–5 PM thunderstorms). In that case `obs_max` is already set and the existing
> `max(model, observed)` floor protects the estimate — the weather term must only ever cap the
> **remaining** rise, never lower a realised max.

### 2.3 Mist / fog (`BR`, `FG`) — the asymmetric, bimodal case

Mist (`BR`, visibility 5/8–6 mi) and fog (`FG`, <5/8 mi) mean the air is at/near saturation
(`T ≈ Td`). Two regimes, and **they pull opposite ways**, which is why fog must be handled more gently
than rain:

- **Morning radiation fog that burns off.** Suppresses the early warming ramp; then once it clears
  (often 9–11 AM) the temperature can **jump rapidly** and the afternoon may still reach a normal,
  even hot, high. Over-suppressing here would *under*-predict.
- **Persistent fog / stratus that never clears.** DTR collapses for the whole day; the high stays low.

We usually cannot know which without NWP/satellite. So the right treatment for obscuration-only
(`BR`/`FG`/`HZ` with no precip token) is **not a hard cap but extra uncertainty** — widen the band,
nudge the cap down modestly, and let the data resolve it as the morning develops.

### 2.4 Summary of sign and magnitude

| Condition | METAR cue | Effect on remaining rise | Effect on uncertainty | Confidence |
|---|---|---|---|---|
| Clear/dry | no `wx`, large `T−Td` | none (full amplitude) | baseline | — |
| Overcast (no precip) | `BKN/OVC`, small `T−Td` | suppress (moderate) | slightly wider | medium |
| Mist/fog only | `BR`/`FG`/`HZ` | mild suppression | **much wider** (burn-off bimodal) | low-medium |
| Light rain/drizzle | `-RA`,`DZ`, `precip_in`≲0.05 | strong cap (≈ few °F) | wider, **downside-skewed** | medium-high |
| Mod/heavy rain | `RA`/`+RA`/`SHRA` | hard cap (≈ 1–2 °F) | downside-skewed | high |
| Thunderstorm | `TS` | hard cap + downdraft risk | wide both ways | medium |

---

> **Status (2026-06-28): Levers 1 & 2 implemented.** `fetch_metar.classify_wx()` maps present
> weather → `{rise_factor, sigma_factor, label}`; `forecast.fit_and_predict(..., wx_state=…)` scales
> the remaining-rise ceiling (Lever 1) and the predictive spread (Lever 2). Wired through
> `live_dashboard.py` (uses the fetched `wx`) and `collector.py` (parses `wx_from_raw` off the raw
> METAR, no extra fetch), both with a 75-min freshness guard; the chart flags the adjustment via
> `wx_adj`. Dry days are byte-for-byte unchanged (identity factors). Lever 3 (`T−Td`) still deferred.

## 3. Three quantitative levers (in order of value/effort)

The forecast already exposes exactly the right control surfaces; we make them weather-conditional.

### 3.1 Lever 1 — weather-conditional *remaining-rise ceiling* (highest value, lowest risk)

`forecast.py` already has a per-station sanity ceiling:

```python
ceiling = obs_max_val + max_remaining_rise      # MAX_REMAINING_RISE_F = 22.0
```

This is the perfect hook. It is already (a) anchored to the running observed max, so it never lowers a
realised high, (b) propagated consistently to the drawn curve, the point high, **and** the running-max
Monte-Carlo (`min(pk, ceiling)`), and (c) afternoon-safe by construction. Today it is a fixed 22 °F
"don't extrapolate to Denver-on-fire" guard. **Make the cap a function of present weather:**

```
remaining_rise = BASE_RISE × precip_factor(wx)
```

Suggested `precip_factor` (multiplies the 22 °F base, i.e. the *room left to climb*):

| State (from `wx`, `precip_in`, `visib`, `T−Td`) | factor | cap (°F) |
|---|---|---|
| dry, dewpoint depression `T−Td` ≥ 8 °F | 1.0 | 22 |
| dry but humid (`T−Td` < 8) / `BKN`-`OVC` | 0.55 | ~12 |
| mist/fog/haze only (`BR`/`FG`/`HZ`, no precip) | 0.45 | ~10 |
| light precip (`-RA`/`DZ`, `precip_in` ≤ 0.05) | 0.18 | ~4 |
| mod/heavy precip (`RA`/`+`/`SHRA`) | 0.09 | ~2 |
| thunderstorm `TS` | 0.09 | ~2 |

These are *starting* values to be calibrated against history (§5), not gospel. The DC case (`-RA BR`,
0.02 in/hr) lands in the **light-precip** row → the model may project at most ~4 °F of additional rise
above the current running max, instead of the dry-day ~22 °F headroom. That alone removes most of the
over-prediction.

**Why this is the safe first step:** it can only ever *tighten* an over-extrapolation; it is bounded
below by `obs_max` so it cannot fight realised data; and it reuses a mechanism already wired end-to-end.

### 3.2 Lever 2 — uncertainty inflation under precip / fog

Rain and (especially) fog make the rest of the day genuinely less predictable — burn-off timing,
shower coverage, downdraft hits. Inflate the predictive spread when weather is active:

- Multiply the residual std floor `sigma` (or the AR(1) innovation `sd_inn`) by a `wx`-dependent
  factor (e.g. ×1.5 for fog-only, ×1.3 for light rain). This widens the band and the `high_dist`.
- **Make the inflation asymmetric for precip.** Rain caps the upside far more than the downside.
  Cleanest implementation: keep the symmetric residual draw but let the *ceiling* (Lever 1) clip the
  upper tail of the Monte-Carlo — which the code already does (`int(round(min(pk, ceiling)))`). The
  result is a `high_dist` whose right tail is shaved exactly where rain makes high outcomes unlikely.
- For fog-only, widen **both** tails (burn-off could go either way) rather than capping hard.

This is the right place to express "we are less sure today," and it feeds straight into the traded
`P(high ∈ bin)` table the dashboard already builds from `high_dist`.

### 3.3 Lever 3 — dewpoint depression as a continuous "headroom" covariate

`T − Td` (the dewpoint depression / spread) is a clean, continuous, physically-grounded proxy for how
much solar heating room remains, and it *subsumes* much of the discrete `wx` table:

- **Small spread (≲ 3 °F)** ⇒ saturated air, near wet-bulb, little warming headroom — the same regime
  as rain/fog, but measured continuously and available even when no `wx` token is present yet.
- **Large spread (≳ 12 °F)** ⇒ dry air, strong DTR, full amplitude.

Concretely, this can either (a) *modulate* the `precip_factor` of Lever 1 (scale the cap by a smooth
function of `T−Td`), or (b) supply a soft physical ceiling: under saturated/overcast conditions the
afternoon max struggles to climb far past the current value, so blend `ceiling` toward
`current_T + g(T−Td)`. This requires adding `dewp` to `fetch_wx` (one line — the field is already in
the METAR JSON). It is the most "modelled" of the three levers and should land **after** Levers 1–2
are validated.

---

## 4. Proposed data flow (no code yet — design only)

```
fetch_wx()  ─►  add `dewp`; keep wx/precip_in/visib/ts
      │
      ▼
classify_wx(wx, precip_in, visib, T, Td)  ─►  {precip_factor, sigma_factor, asym, fresh}
      │   (new pure helper; ~20 lines; deterministic; unit-testable)
      ▼
forecast.fit_and_predict(..., wx_state=…)
      │   • max_remaining_rise ← BASE_RISE × precip_factor      (Lever 1)
      │   • sigma / sd_inn     ← × sigma_factor                  (Lever 2)
      │   • ceiling clips MC upper tail (already happens)        (Lever 2 asym)
      ▼
high_dist / band / predicted_high  ─►  dashboard table (unchanged downstream)
```

### Guards (important — these prevent new failure modes)

1. **Freshness.** Only apply the weather term if `wx.ts` is recent (e.g. within ~75 min of `now`).
   Stale rain that has since stopped must not keep capping a clearing afternoon.
2. **Never lower a realised max.** The cap is `obs_max + rise`, always ≥ the running max — preserved
   automatically by the existing structure. The weather term modulates only *future* room.
3. **Obscuration ≠ precip.** `BR`/`FG`/`HZ` alone get the *mild* cap + *wide* band, never the hard
   rain cap — because morning fog frequently burns off into a hot day (§2.3).
4. **`VC` (vicinity) and trace.** Rain "in the vicinity" (`VCSH`) or `precip_in` = 0 with only a
   `wx` token should get a softened factor — it may not be falling on the gauge.
5. **Backtest-gated rollout.** Ship Lever 1 behind the replayer (`replayer.py`, port 8100) and confirm
   it improves rainy-day calibration before touching live signals.

---

## 5. How to calibrate / validate (turn the guessed numbers into fitted ones)

The factor tables above are physically-motivated priors, not measured constants. We have the machinery
to fit them:

- **Label history.** For each station-day in `data/history/`, join the realised settled high with the
  day's `wx` history (precip flag, peak `precip_in`, min `visib`, `T−Td` at the morning trading hour).
- **Measure the bias.** Compute the current model's high error conditioned on weather class. Hypothesis:
  the model over-predicts on precip/fog days and is ~unbiased on dry days. The factors should be chosen
  so the *conditional* bias goes to zero — i.e. regress (realised remaining-rise above the morning max)
  on the weather covariates and read the caps off the fitted upper envelope, not the mean.
- **Score with what [`05`](05-uncertainty-and-order-statistics.md) prescribes.** Brier / CRPS / PIT on
  the `high_dist`, split by dry vs wet days. Success = wet-day calibration improves with **no
  degradation** on dry days (the dry path must be byte-for-byte unchanged when `precip_factor = 1`).
- **Cross-check against NWP.** When NBM/LAMP station text is added ([`06 §4`](06-data-sources.md)),
  its MaxT already bakes in cloud/precip; agreement between our capped high and NBM MaxT on rainy days
  is a free sanity check.

---

## 6. Limits & honest caveats

- **We can't see the future sky.** The biggest residual is *clearing time* — METAR tells us it is
  raining now, not whether it stops at 2 PM. This is why Lever 2 (uncertainty), not just Lever 1
  (point cap), matters: on a wet day the right answer is often "lower **and** less certain."
- **`precip_in` is coarse and laggy.** It's an hourly bucket; 0.02 in/hr is genuinely light. Treat it
  as an intensity *hint*, with the `wx` token (`-`/none/`+`) as the primary intensity signal.
- **Snow/freezing** (`SN`, `FZ`) behave differently again (latent heat of fusion, albedo) and are rare
  for our summer markets — fold them into the precip cap for now, revisit if a winter market matters.
- **Don't over-fit the obscuration case.** Fog burn-off is the one place a naïve cap actively hurts;
  keep it gentle.

---

## 7. Recommendation (one paragraph)

Make the forecast weather-aware by promoting the *already-fetched* `wx`/`precip_in`/`visib` (plus a
newly-added `dewp`) into `forecast.fit_and_predict`, and use it to (1) **scale the existing
`MAX_REMAINING_RISE_F` ceiling** down when active precipitation is present — strong for rain, hard for
moderate/heavy, gentle for fog-only — and (2) **inflate the predictive spread** so the `high_dist`
band widens (asymmetrically capped on the upside for rain, both-sided for fog). This reuses a mechanism
that is already plumbed end-to-end, is provably inert on dry days (`factor = 1` ⇒ identical output),
and directly fixes the KDCA `-RA BR` over-prediction. Add the continuous `T−Td` headroom covariate
(Lever 3) only after the discrete caps are backtested on `data/history/` via the replayer and shown to
cut rainy-day bias with zero dry-day regression.
</content>
</invoke>
