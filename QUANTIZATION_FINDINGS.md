# MADIS whole-°C quantization — findings & fix

*Investigation 2026-06-27/28. Why our daily-high readings disagree with Kalshi
settlements, in both directions, and what we do about it.*

## 1. Summary

Our live daily-high numbers (the "MADIS-max" and the forecast fit) come from the
MADIS HF-METAR 5-minute feed. That feed delivers temperature **rounded to whole
degrees Celsius**. Converting a whole-°C value to °F and rounding again lands the
daily high on the wrong side of Kalshi's 1°F-wide bins often enough to make whole
boards look mispriced. The error is **not** one-directional — it undercounts some
days (Washington DC) and overcounts others (Las Vegas, Philadelphia).

The only faithful temperature is the one carried at native 0.1°C — the METAR
`T########` group (instantaneous) and, for the settled high, the `1xxxx`
**6-hour-max** group. Everything else is a quantized proxy.

## 2. Root cause

`fetch_madis.py` reads the `temperature` variable from the LDAD `hfmetar` netCDF.
Empirically every value it returns is an exact whole °C (verified live across
KDCA/KLAS/KMIA/KORD/… — each distinct value is an integer °C). The 5-minute ASOS
`rawMessage` itself carries only integer °C (`...,0,25,22`), so this is a property
of the feed, not our parsing.

Whole-°C → °F → round gives values spaced **1.8°F** apart (…84.2, 86.0…), and we
take the **max of those quantized samples** as the day's high. Two mechanisms,
opposite signs:

* **Undercount** — when the true peak's fractional °C is ~0.3–0.5 above a whole
  degree, rounding *down* to the whole °C strips the bit that would have carried
  it over a °F bin edge. DC 2026-06-27: true 6h-max 29.4°C = 84.9°F → **85**, but
  MADIS saw 29.0°C → 84.2 → **84**.
* **Overcount** — when the true peak's fractional °C is ~0.5–0.6, rounding *up* to
  the next whole °C inflates it. Vegas 2026-06-27: true 6h-max 35.6°C = 96.1°F →
  **96**, but one MADIS sample read 36.0°C → 96.8 → **97**. Philadelphia: true
  25.6°C = 78.1°F → **78**, MADIS 26.0°C → 78.8 → **79**.

## 3. Why point values can't be de-biased

Taking the max of quantized samples is a biased estimator of the settled high in
*either* direction depending on where the fractional °C falls, and the error is
temporally correlated: while the true temperature sits in one half-degree band
*every* sample there rounds the same way (Vegas held 36.0°C for ~55 min), so the
error does not average out — and the daily **max** lands exactly on such a
plateau. There is no point-estimate correction; the information needed (the
sub-degree value at the peak) is simply not in the feed.

## 4. The data-source landscape

| Source | Cadence | Resolution | Daily-max groups | Use |
|---|---|---|---|---|
| MADIS `LDAD/hfmetar` (current) | 5-min | **whole °C** | none | live chart line |
| MADIS `point/metar` | hourly | 0.1°C (`tempFromTenths`) | `maxTemp6Hour`/`maxTemp24Hour` (typed vars) | redundant precise source |
| AviationWeather METAR | hourly | 0.1°C (`T` group) | `1xxxx` 6h-max (regex) | **what we use for the anchor** |
| IEM `asos1min` | 1-min | whole °F | — | dead end (~18 h lag) |

Key facts:
* **No free path gives 5-minute cadence *and* 0.1°C.** The 5-minute product is
  inherently whole-°C; precision only exists at hourly cadence.
* `point/metar` and the AviationWeather `T`/`1xxxx` groups are the **same METAR
  data** reaching us two ways — identical resolution and cadence. `point/metar`'s
  only edges are typed fields + QC flags and being a second endpoint; no accuracy
  gain. Not worth switching while our regex works.
* The `1xxxx` **6-hour-max** group (00/06/12/18Z) and `4xxxxxxxx` 24-hour group are
  the settlement-grade continuous maxima to 0.1°C. They are authoritative but only
  4×/day, so the afternoon peak's value isn't confirmed until ~00Z.

## 5. The rounding rule is round-to-nearest (verified)

Before modelling each reading as an interval we confirmed the quantization is
round-to-nearest, not truncation. Matching 79 simultaneous hfmetar whole-°C
readings to the near-simultaneous METAR `T`-group (0.1°C):

| Statistic | Result | round-to-nearest | truncate |
|---|---|---|---|
| mean residual (wholeC − tenths) | **−0.015 °C** | ~0.0 | ~−0.5 |
| median residual | **0.000 °C** | 0.0 | −0.5 |
| `wholeC == round(tenths)` | **77/79** | — | — |
| `wholeC == floor(tenths)` | 48/79 | — | — |

So a stored value of **n°C** means true temperature ∈ **[n−0.5, n+0.5)°C** — a
symmetric band. In °F: a reading of `v` means true ∈ **[v−0.9, v+0.9)°F** (width
exactly 1°C = 1.8°F). The few residuals beyond ±0.5 are time-offset artifacts (the
5-min mark and the METAR are ~2–3 min apart); the zero-centred mean is decisive.

## 6. The fix: always be quantization-aware

We treat **every hfmetar reading as uniform over its ±0.9°F band** and propagate
that everywhere, rather than pretending each value is exact:

1. **Plot** — the 5-minute series is drawn as a **±0.9°F uncertainty ribbon**
   (the continuous form of a per-point error bar; 200 discrete bars would be
   unreadable) with a thin centre line and an explicit error-bar tick on the
   latest reading.
2. **Fit** — the harmonic regression keeps the band **midpoints** as inputs (with
   a symmetric error the midpoint is the correct estimator, so the central curve
   is unchanged), but the predictive uncertainty is **floored at the quantization
   std** σ_q = 1.8/√12 ≈ 0.52°F so a deceptively smooth day cannot claim
   sub-quantization certainty. The daily-high Monte-Carlo seeds each path's
   observed peak with a uniform draw across its ±0.9°F band, so the settled-bin
   distribution spreads across the 2–3 °F bins the peak could really occupy
   instead of collapsing onto one.
3. **MADIS-max** — no longer a single number. Displayed as **central ± band with
   the implied settled-°F range**, e.g. `96.8° ±0.9 (96–98°)`, and the day-max
   reference on the chart is drawn as a band, not a line. The point estimate stays
   the **midpoint** (never the upper bound — that would just re-bias high; Vegas's
   true peak sat at the *low* end of its band).

## 7. The authoritative anchor

The `1xxxx` 6-hour-max collapses all of the above to a 0.1°C truth the moment it
covers the (passed) peak. We collect and display it already (see
`fetch_metar.fetch_6h_max`, the "6-hour max" strip, and the bin-elimination floor
in `build_model_markets`). For now the trader applies it **manually** as ground
truth; the quantization-aware estimate governs the live intraday view until it
arrives.

## 8. Limits

* The ±0.9°F band models **only** quantization. The real daily-high uncertainty
  also includes the missed-between-samples peak and the 5-min-average-vs-sample
  question, so the true error bar on the *high* is somewhat wider and asymmetric.
* Quantization error is temporally correlated, not iid; the uniform-per-point
  model is an approximation that is conservative for the central fit but slightly
  understates correlation on plateaus.
* None of this is needed once the 6h-max is in hand — that is exact.
</content>
