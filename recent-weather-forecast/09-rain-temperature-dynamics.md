# 09 — How Rain Actually Moves the Temperature Curve (and what that means for the model)

A qualitative companion to [`08`](08-precipitation-and-weather-effects.md). That document asked
"how much does rain suppress the high, and by how much do we cap." This one asks the question behind
it: **does rain lower the *whole day*, or just the next hour — and does the temperature climb back to
normal once the rain stops?** The answer drives whether our cap should be a flat all-afternoon ceiling
(what we built) or something with *time structure*.

**Short answer: it depends entirely on which of three mechanisms dominates, and they act on three very
different timescales.** Two of them are transient (recover within minutes–hours of the rain ending);
the third can suppress the entire day. Telling them apart from the obs is the whole game.

---

## 1. The three mechanisms, by timescale

### 1.1 Dynamic / downdraft cooling — minutes, fully recovers

Convective rain (showers `SH`, thunderstorms `TS`) drags cold air down from aloft. As precipitation
falls, it evaporates into unsaturated air below the cloud; that evaporation chills the air, makes it
denser, and it accelerates downward as a **downdraft**, spreading out at the surface as a **cold
pool** ([downdraft/cold-pool physics](https://pollution.sustainability-directory.com/area/evaporative-downdraft-cooling/)).
This is the **sharp 5–15 °F drop in minutes** you see when a storm hits.

- **Spatially local, temporally transient.** The cold pool is a shallow dome of cool air that drains
  away or mixes out. Once the cell passes and the sun returns, the surface **recovers within roughly
  an hour**.
- **Effect on the daily high:** usually *none* on the level — unless the storm happens to land right
  at the time of the peak. It punches a transient notch in the curve, not a lower ceiling. **This is
  the "just the near future, then it climbs back" case.**

### 1.2 Evaporative / wet-bulb cooling — the rain event plus the wet-ground tail (~1–3 h)

While it is raining — and crucially **while the ground stays wet afterward** — incoming energy is
spent *evaporating water* (latent heat) instead of warming the air (sensible heat). Air temperature is
dragged down toward the **wet-bulb temperature** `Tw` and *plateaus* there. The defining fact: when
air is saturated (rain, fog, RH→100 %), evaporation stops and **`Tw` = the air temperature**; as the
air dries, `Tw` falls below it and the dry-bulb/wet-bulb/dew-point gap opens up
([wet-bulb basics](https://en.wikipedia.org/wiki/Wet-bulb_temperature)).

- **Persists past the rain.** This is the key subtlety the user's question points at: cooling does
  **not** stop the instant the rain stops. A field study of rain in tropical parks found the cooling
  and improved thermal comfort lasted **into the after-event dry period**, not just during the rain
  ([Cheung et al. 2024, *Urban Climate*](https://www.sciencedirect.com/science/article/abs/pii/S2212095524002475)).
  The wet surface keeps evaporating until it dries out.
- **Effect on the daily high:** suppresses and delays the peak by lowering the **Bowen ratio** (the
  split of energy into sensible vs latent heat). Even under a *returning* sun, a wet surface heats the
  air less efficiently than a dry one — so a post-rain afternoon recovers, but to a **damped** high,
  not the pristine-clear-day high.

### 1.3 Cloud-cover radiative suppression — hours, can be the whole day

This is the big one. **Cloud cover is the dominant control on the diurnal temperature range**
([`02 §4.3`](02-diurnal-shape-models.md); Zhong 2023). Rain implies thick cloud, and thick cloud cuts
the **shortwave radiation that powers the entire daytime warming**. The temperature curve is, at
bottom, the integral of net energy input over the day — block the input and the whole curve flattens.

- **This is the mechanism that can lower the *entire day*.** If a stratiform overcast/rain deck sits
  all day, the high is genuinely, permanently lower — there is no "recovery," because the energy that
  would have driven the climb never arrived.
- **But it is entirely about *timing and persistence*:** forecasters put it simply — *if cloud lingers
  longer than expected the day comes in cooler; if it clears earlier, warmer*
  ([NWS / MOS guidance discussion](https://www.noaa.gov/jetstream/upper-air-charts/weather-models/jetstream-max-model-output-statistics)).
  Morning rain that **clears by midday** costs you the morning's heating (lower, later peak) but the
  afternoon sun can still drive a substantial — even near-normal — high. Morning rain that **never
  clears** caps the day.

---

## 2. So: whole day, or just the near future?

Both — and **which one you're in is the single most important thing to know, and it is not in the bare
`wx` token.** "Light rain at 11 AM" is genuinely ambiguous:

| Scenario | Dominant mechanism | Recovery? | Daily high |
|---|---|---|---|
| Passing afternoon shower/storm | downdraft (§1.1) | yes, ~1 h | ~unaffected (unless it hits at peak) |
| Morning rain, **clears by noon** | evap + cloud, then sun returns | yes, partial | lower **and later**, but climbs a lot |
| All-day stratiform overcast/rain | cloud radiative (§1.3) | **no** | suppressed all day |
| Rain ends, ground stays wet | evaporative tail (§1.2) | slow/damped | recovery muted by wet surface |

The discriminator is **not "is it raining now" but "is the sky clearing or not."** And the cleanest
*observable* proxies for that, available to us every tick, are:

1. **The temperature trend itself** — the obs will show the recovery the moment it begins. The model
   already fits this; the danger is letting a *current* rain reading veto a recovery the data is
   about to reveal.
2. **The dewpoint depression `T − Td` and especially its trend.** Saturated rain ⇒ spread ≈ 0. As the
   air dries and the sun returns, the spread *opens up*. **A widening `T − Td` is a direct, continuous
   signal that headroom is coming back**; a spread pinned near zero says "still saturated, still
   capped." This is the recovery sensor we are currently not using.

---

## 3. What this says about our model

### 3.1 The flaw in what we built (Levers 1 & 2, doc 08)

Our current cap is a **flat ceiling over the whole afternoon**: `ceiling = obs_max + MAX_RISE ×
rise_factor`. That implicitly assumes the rain suppresses the *entire rest of the day* — i.e. it
hard-codes the §1.3 "all-day overcast" case for *every* precip reading, including passing showers.
That over-penalizes the common "rain now, clears later" day: it permanently clips a recovery that
physically should happen.

It is a defensible *first* cut (it can only tighten an over-extrapolation, and it's correct for the
persistent-rain case), but it does not model the **time structure** the physics demands.

### 3.2 The reframe: separate "suppress the near term" from "cap the whole day"

The two original jobs of the ceiling are now in tension:
- **Guard against morning-fit blow-ups** (its original purpose) — a flat ceiling is right.
- **Encode rain** — a flat ceiling is *wrong* for showers, *right* for overcast.

The physically faithful fix splits them:

**(A) Make the rain cap decay with horizon, not flat.** Pin the near term hard (the next ~1–2 h,
where rain genuinely holds `T` near `Tw`) and **relax back toward the normal headroom further out**,
so a clearing afternoon is *allowed* to recover:

```
cap(t) = obs_max + MAX_RISE × [ rise_factor + (1 − rise_factor)·(1 − e^(−Δt/τ_recover)) ]
```

with `Δt = t − t_last` and `τ_recover` a recovery timescale (~2–3 h). Right now: capped at
`rise_factor`; three hours out: nearly full headroom. This *is* "lowers the near future, then
recovers."

**(B) Let the observed morning carry the persistent-overcast case — don't double-count it.** On a
genuine all-day rain, the harmonic fit is *already anchored to a cool, suppressed morning*, so its
projected afternoon amplitude is small **even with full headroom restored**. We don't need a flat cap
to get a low high on an overcast day — the data already gives us one. The cap's only remaining job is
to stop a *morning* blow-up, which (A) still does in the near term. This avoids the current
double-penalty.

**(C) Gate the recovery rate on persistence (if we track it).** A shower that just appeared ⇒ short
`τ_recover` (fast recovery). Precip that has been continuous for hours ⇒ long `τ_recover` (the deck is
real, recover slowly or not at all). This needs a per-station precip-duration counter (the live
collector sees every tick; `_last_wx` would become a short history). Optional refinement — (A)+(B)
already behave reasonably without it.

### 3.3 Promote Lever 3 — dewpoint depression — from "deferred" to "the recovery sensor"

Doc 08 parked `T − Td` as a nice-to-have. This research **upgrades it to the central upgrade**,
because it is the one observable that distinguishes the three regimes in real time:

- **Spread ≈ 0 and flat** ⇒ saturated, still raining/overcast ⇒ keep the cap tight (slow `τ_recover`).
- **Spread opening up** ⇒ drying/clearing ⇒ release the cap (fast `τ_recover`), expect recovery.
- **Spread already wide** ⇒ dry air, full amplitude ⇒ no cap at all.

Concretely, `T − Td` (and its short-window slope) should **set `τ_recover`** in (A) and/or scale
`rise_factor` continuously, replacing the discrete `wx`-token table with a smooth, physical knob. It
needs one new field — `dewp` — added to `fetch_wx`/`wx_from_raw` (already in the METAR JSON and body).

**(D) Wet-bulb as a soft near-term floor.** While precip is active, the next hour or two won't fall
much below `Tw` (≈ between `T` and `Td`). `Tw` is a cheap physical anchor for the immediate curve and
a sanity floor on the near-term band.

**(E) Energy-deficit shortfall.** Even a fully-cleared post-rain afternoon tends to fall a bit short
of a pristine clear day (lost morning insolation + wet-surface latent partitioning, §1.2). So `(A)`'s
recovery should relax toward *slightly less than* full headroom — don't let a recovered rainy day
predict the same high a dry day would.

### 3.4 Where the uncertainty really lives

The dominant uncertainty on a rainy day is the **clearing *time***, which bifurcates the outcome
(early clear → high; never clears → low). So Lever 2's spread inflation should be **largest in the
mid-afternoon window where clearing is still undecided**, and should *collapse* as `T − Td` resolves
the question — rather than a flat multiplier on `sigma`. This is the order-statistic / "uncertainty
must collapse as the outcome locks" theme from [`05`](05-uncertainty-and-order-statistics.md), applied
to the clearing event.

---

> **Status (2026-06-28): the decaying cap + T−Td recovery sensor are implemented.**
> `forecast.cap_at(t)` relaxes the rain cap from `rise_factor` back toward full headroom over
> `tau_recover` (never above the original `obs_max + MAX_REMAINING_RISE_F`, so the morning-blow-up
> guard is intact); the Monte-Carlo clips each step at its own decaying cap. `fetch_metar.classify_wx`
> now takes `spread` (T−Td, °F) and sets `tau_recover_h` from it — saturated (≤3 °F) → slow 6 h
> recovery, drying (≥9 °F) → fast 1 h. Dewpoint is added to `fetch_wx` (API) and parsed by
> `dewp_f_from_raw` (collector). T−Td is shown on the live dashboard's weather line. Lever 3's
> wet-bulb floor (D) and clearing-time-localized uncertainty (E) remain future work.

## 4. Recommendation

Evolve the doc-08 implementation from a **static, flat, whole-afternoon cap** to a **horizon-decaying
cap driven by the dewpoint-depression recovery sensor**:

1. **Decaying cap (A)+(B)** — replace the flat ceiling with a near-term-tight, horizon-relaxing cap;
   let the fit's cool-morning anchor carry the persistent-overcast case instead of double-capping it.
2. **Lever 3 as the recovery sensor (C)+(D)** — add `dewp`; use `T − Td` and its slope to set the
   recovery timescale `τ_recover` and a continuous suppression strength, and use `Tw` as a near-term
   floor.
3. **Clearing-time uncertainty (E)** — concentrate the spread inflation in the undecided window and
   let it collapse as the spread resolves.

This keeps everything pure-Python and low-memory (a closed-form decay term, one extra METAR field, a
short per-station wx history at most), is still **byte-for-byte identical on a dry day**, and — most
importantly — answers the user's question correctly: rain lowers the **near term** hard, the day is
**allowed to recover** as the obs/`T−Td` show clearing, and only a **persistent deck** (carried by the
suppressed morning fit, not a blanket cap) holds the whole day down.

> All of §3 is design, not yet built. It should be validated against `data/history/` via the replayer
> ([`08 §5`](08-precipitation-and-weather-effects.md)) — specifically on labelled *morning-rain-that-
> cleared* days, where the current flat cap is most likely to under-predict.
</content>
