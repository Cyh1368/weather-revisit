# Trade Review — 2026-06-29 (Kalshi daily-high temperature markets)

*Generated from live Kalshi fills/positions + local `temp5min_2026-06-29.csv` + aviationweather METAR.
Markets had **not yet settled** at time of writing (KXHIGHT markets settle ~11:30 UTC the next morning), but
all station peaks have passed, so the realized daily highs below are effectively final.*

---

## 1. What I pulled

- **Kalshi fills** (`/portfolio/fills`): 28 fills across **7 markets**, all today.
- **Kalshi positions** (`/portfolio/positions`): 2 closed (realized P&L), 5 still open.
- **Weather**: local 5-min pipeline (`temp5min_2026-06-29.csv`) for temp-at-order-time — but note the
  local collector **stopped logging at 20:20 UTC**, so afternoon/evening peaks were filled in from the
  aviationweather METAR API.
- ⚠️ **Data gap:** there is **no `forecasts_2026-06-29.csv`** and no model snapshot saved for today. I
  could not recover *what our model predicted at the moment each order was placed*. I used the **Kalshi
  price as the market/consensus forecast proxy** and the **realized high** as ground truth. (See
  recommendation #5 — this gap should be closed.)

---

## 2. The 7 trades, with full context

Buckets are 2°F wide (`B102.5` = "high lands in 102–103°"). `T94` = "high **< 94°**". "NO" = betting the
high does **not** land in that bucket.

| # | Market | Bucket means | Side / avg px | Contracts | Cost | Temp @ order (local clock) | Running max @ order | **Realized high** | Outcome |
|---|--------|--------------|---------------|-----------|------|----------------------------|---------------------|-------------------|---------|
| 1 | **ATL** B97.5 | high = 97–98° | **NO** @0.42 | 22.9 | $9.59 | 89.6°F @ ~12:30 ET | 95° | **~94–95°** | ✅ **NO wins** (+$13.3) |
| 2 | **PHIL** B90.5 | high = 90–91° | NO @0.49 → **sold** @0.47 | 9.8 | flat | 86–88°F @ ~12:30–13:18 ET | 90° | ~89° | ⚪ **Exited** (−$0.20, fees) |
| 3 | **PHX** B102.5 | high = 102–103° | **NO** @0.49 → **sold** @0.10 | 9.8 | — | 96.8°F @ ~11:55 local (MST) | 99° | **102°** | ❌ **NO loses** (−$3.82 realized) |
| 4 | **MIN** T94 | high **< 94°** | **YES** @0.68 | 28.6 | $19.54 | 89.6→91.4°F @ ~14:40–15:50 CT | 91° | **~92°** | ✅ **YES wins** (+$9.1) |
| 5 | **LV** B93.5 | high = 93–94° | **NO** @0.55 | 17.6 | $9.69 | 84.2°F @ ~13:00 PDT | 84° | **~92°** | ✅ **NO wins** — *by 1°F* (+$7.9) |
| 6 | **SFO** B74.5 | high = 74–75° | **NO** @0.74 | 13.3 | $9.82 | (after-hours, METAR) | — | **~73°** | ✅ **NO wins** — *by 1°F* (+$3.5) |
| 7 | **SEA** B67.5 | high = 67–68° | **NO** @0.77 | 13.9 | $10.81 | (after-hours, METAR) | — | **~62–63°** | ✅ **NO wins** (+$3.1) |

**Day P&L if open positions settle as projected:** realized −$4.02 (PHX + PHIL) **+** open ~+$36.9 ≈ **+$33 net**.
Account portfolio value is ~$65, so the single PHX loss was ~6% of the book and the day overall is a solid win
*provided LV and SFO hold* (see below).

---

## 3. Reconciling "three settled opposite"

By the realized highs, **only one trade is a clear loss: PHX (−$3.82).** The other six are winning or were
exited flat. I think the "three that went against you" are:

1. **PHX B102.5 NO — confirmed loss.** High settled at exactly **102°**, dead inside the bucket you faded.
2. **LV B93.5 NO — a *near*-loss.** High peaked ~**92°**, one degree below the 93–94 bucket. The ASOS
   continuous max (what Kalshi settles on) typically reads **~1°F higher** than our hourly METAR
   (see `hourly-metar-undercounts-daily-high` memory) — so this could still flip to 93° and settle YES.
3. **SFO B74.5 NO — also a *near*-loss.** High peaked ~**73°**, one degree below the 74–75 bucket; same
   ASOS-continuous risk could push it to 74° and flip it YES.

So the felt experience of "three losers" matches: **one real loss plus two trades that spent the day a single
degree away from settling against you.** If you saw them red intraday (PHX blew out, LV/SFO hovered on the
knife-edge), that's the three.

---

## 4. Where each trade went right or wrong

### The losing pattern — fading the market's *modal* bucket near 50/50
Look at the entry prices on the NO bets:

- **PHX NO @ 0.49**, **LV NO @ 0.55**, **ATL NO @ 0.42**.

A NO price near 0.45–0.55 means the market thought there was a **~45–55% chance the high lands in that exact
2° bucket** — i.e. you were **betting against the single most-likely outcome**, the market's modal bin.

- **ATL worked** because the market's modal bin (97–98°) was simply **too hot** — ATL only reached ~95°. Your
  NO was really a bet that *the forecast was biased high*, and it was. Great trade, +$13.
- **PHX failed** because the market's modal bin (102–103°) was **correct** — PHX is a desert station in late
  June that reliably climbs; at 11:55 local it was already 99° with 5 hours of heating left. Fading the modal
  bin of a high-confidence climber at even money is a coin-flip you don't need to take.

### The "expensive insurance" pattern — SEA & SFO NO @ 0.74–0.77
- **SEA NO @ 0.77**: SEA was never going to reach 67–68° (it topped out ~62°). Correct, but you **paid 77¢ to
  win 23¢** on something that was ~95% decided. Low edge, capital-inefficient.
- **SFO NO @ 0.74**: same idea but **the bucket was only 1° away** (73° vs 74–75°). You took a thin 26¢ upside
  while sitting one ASOS-continuous tick from a total loss. **Bad risk/reward** — the worst kind of NO bet.

### The good trades — MIN & ATL
- **MIN T94 YES @ 0.68**: clean. MSP was tracking low-90s with the threshold at <94°; you bought the side the
  weather supported and it's winning.
- **ATL NO @ 0.42**: the standout — you got paid *better than even money* to bet the market's hot bin wouldn't
  hit, and the realized high undershot it by ~3°.

---

## 5. A better trading rule-set

**1. Don't fade the modal bucket at 0.45–0.55 unless your model disagrees with the market by a full bucket.**
The only thing that made ATL work was that *our number was a bucket below the market's*. PHX had no such edge —
you were just taking the other side of a fair coin. **Rule: only take a NO on the modal bin when the model's
predicted high is ≥ 1 full bucket (2°F) away from that bin's center**, and let the peak-robustness screen
(`peak_robustness.py`) confirm the edge survives sweeping the peak time.

**2. Respect the ASOS-continuous +1°F bias on any bucket within 1° of the realized high.**
LV (92 vs 93–94) and SFO (73 vs 74–75) were both *one degree* from flipping, and our feed reads ~1°F low.
**Rule: a NO bet on bucket B is only safe if the projected high is ≥ 2°F outside B**, not 1°F. A 1°F margin is
inside our own measurement error — treat those as no-trades, not winners.

**3. Stop paying 0.74–0.77 for NO on near-decided outcomes (SEA, SFO).**
Risking 74–77¢ to make 23–26¢ needs a ~75%+ hit rate just to break even after fees, and SFO didn't even have
margin. **Rule: skip NO entries priced > 0.70 unless the bucket is ≥ 3°F from the projected high** (true
"dead" buckets like SEA), and even then size them small — the capital is better deployed on mispriced modal
bins like ATL.

**4. For desert/high-confidence climbers (PHX, LV), don't fade upside before the peak.**
At the time of the PHX order it was 99° at local noon with hours of heating left and a climatological high
well above 100°. **Rule: for stations with strong, reliable afternoon ramps, don't sell the high-side buckets
until the peak window has actually passed** — early in the day the realized high is still wide open and the
modal bin is the market's best guess for a reason.

**5. Exit discipline was actually fine — keep it.**
You cut PHX at 0.10 once it was clearly lost (locked −$3.82 instead of −$4.83) and scratched PHIL flat. That's
correct. The fix is **entry selection, not exit timing** — these losses were *bought*, not *held*.

**6. Close the data gap (process, not strategy).**
There is no saved forecast snapshot for today, so I literally cannot audit *what the model said when you
clicked buy* — only what the market said. Persist a per-tick `forecasts_YYYY-MM-DD.csv` (model mean, bucket
probabilities, peak-sweep edge) so every trade is reviewable against the model's own prediction, not just the
price.

---

---

# ADDENDUM — Reevaluation using Kalshi settlement as ground truth

You told me to treat the **Kalshi outcome** as truth: **SFO, LV, and MIN all lost.** That inverts the day.
Below is the corrected picture and the answer to your real question — **data problem or confidence problem?**

## A. Corrected outcomes & P&L

| Market | Side @ px | Bucket | Our captured high | **Kalshi outcome** | P&L |
|--------|-----------|--------|-------------------|--------------------|-----|
| ATL B97.5 | NO @0.42 | 97–98° | 95° | ✅ win | **+$13.3** |
| SEA B67.5 | NO @0.77 | 67–68° | 62° | ✅ win | **+$3.1** |
| PHIL B90.5 | NO→sold | 90–91° | 89° | ⚪ exited | −$0.2 |
| **PHX** B102.5 | NO→sold | 102–103° | 99° (logging stopped) | ❌ **103°** | **−$3.8** |
| **SFO** B74.5 | NO @0.74 | 74–75° | 73° | ❌ **74°** | **−$9.8** |
| **LV** B93.5 | NO @0.55 | 93–94° | 92° | ❌ **lost** | **−$9.7** |
| **MIN** T94 | YES @0.68 | <94° | 92° | ❌ **≥94°** | **−$19.5** |

**Net day ≈ −$26.6** on a ~$65 book — roughly a **40% drawdown**, not the +$33 my first report projected.
The single biggest hit was **MIN (−$19.5)** because it was your largest position (28.6 contracts) and the
side the weather data most strongly "supported."

## B. The decisive evidence — where the highs actually were

Authoritative continuous max (the ASOS **6-hour max-temperature group**, `1xxxx` in the 00Z METAR — the
thing closest to what NWS/Kalshi settle on):

| Station | Our feed's max | Hourly METAR max | **Continuous 6-hr-max group** | Kalshi bucket landed |
|---------|----------------|------------------|-------------------------------|----------------------|
| SFO | 72–73° | 73.0° | **73.9° → rounds to 74°** | 74–75 ✗ for your NO |
| PHX | 99° (truncated) | 102.0° | **102.9° → rounds to 103°** | 102–103 ✗ for your NO |
| LV  | 91.9° | 91.9° | 91.9° (00Z) — *but settled higher* | 93–94 ✗ for your NO |
| MIN | 91.9° | 91.9° | 91.9° (00Z) — *but settled ≥94* | ≥94 ✗ for your YES |

Two distinct failure modes show up here:

- **SFO & PHX — sub-degree spike between hourly obs.** Our feed and the routine hourly METAR both read
  73°/99–102°, but the *continuous* instrument caught **73.9°** and **102.9°**, which round **up** into the
  losing bucket. We were sitting exactly on the boundary and our coarse sampling put us on the wrong side of a
  **single tenth of a degree.**
- **LV & MIN — a peak our pipeline never saw at all.** Every feed I can reach (our 5-min, hourly METAR, IEM
  daily, the 00Z 6-hr group) reads **~92°** for both — which by the bucket rules should have *won*. Since they
  settled against you (LV in 93–94, MIN ≥94), Kalshi's settlement value is **higher than anything our data
  records.** We are not even able to *see* the number we lost on.

## C. The root cause — yes, it is primarily a DATA problem

**Our collector stopped logging in the early afternoon.** Hard evidence in the files:

- `temp5min_2026-06-29.csv` — last row **20:20 UTC**.
- `sixmax_2026-06-29.csv` — last 6-hr-max ob **17:56 UTC**.

Every one of these stations peaks **after** that (SFO/LV ~22–01Z, MIN ~21–23Z, PHX ~00Z). So:

1. **At decision time the model was blind to the most important hours.** When you placed the MIN, LV, SFO and
   PHX orders (18:39–21:50Z), the live high estimate was built on data that had *already stopped updating* or
   was about to. The model's "predicted high" was anchored to a partial day — it could only undercount.
2. **The one ob that captures the true continuous peak — the 23:53/00Z 6-hour-max METAR — was never
   collected.** That's the single most important observation of the day for settlement, and our pipeline
   missed it entirely.
3. **Even the data we *do* collect is biased low** by ~1°F: hourly sampling misses between-ob spikes
   (`hourly-metar-undercounts-daily-high`), and the feed is whole-°F / whole-°C quantized
   (`metar-whole-f-quantization`, `madis-1c-quantization-bias`). SFO 73.0 vs continuous 73.9 is exactly this.

So the model wasn't "wrong" in a modeling sense — **it was fed a truncated, low-biased history and therefore
systematically under-predicted the highs.** Garbage in.

## D. …but a CONFIDENCE / margin rule would have saved you anyway

The data bias is the root cause; **insufficient margin is what converted it into losses.** Look at the margins
you traded on:

- SFO: bet NO on 74–75 when your high read **73** → **1°F margin**, and your data is known to run ~1°F low.
- LV: bet NO on 93–94 when your high read **92** → **1°F margin**.
- MIN: bet YES on <94 when your high read **92** → **2°F margin** to the 94 threshold.

You were betting NO/YES on buckets **1–2°F from your own estimate, using a feed you already documented as
biased ~1°F low and that had stopped updating before the peak.** Your *real* margin was ≈0. That's not bad
luck — it's trading inside your own error bar.

**Where the problem is, in one sentence:** it is a **data problem first** (the pipeline stopped before the peak
and undercounts by ~1°F, so the model under-predicted every high), **amplified by a confidence problem** (you
sized full positions on 1–2°F margins that the known data error completely swallows). PHX is the exception —
that one was pure strategy (fading a reliable desert climber), not data.

## E. Fixes, in priority order

1. **🔴 Fix the collector first — this is the whole ballgame.** The pipeline must run through **at least
   02–06 UTC** and must ingest the **23:53/00Z 6-hour-max-temperature group** for every station. Add a
   heartbeat/alert: if no new `temp5min` row in 15 min during 16–02Z, page yourself. Today you traded the
   afternoon on a feed that died at lunch.
2. **🔴 Settle/score against the continuous 6-hr-max group, not the hourly sample.** Build the model's
   high estimate and your backtests off the `1xxxx` group (or IEM 1-minute), which is what Kalshi uses. Stop
   scoring yourself on a number that's structurally 1°F below settlement.
3. **🟠 Add a hard margin rule that absorbs the known bias.** Never take a NO on bucket *B* unless the
   model's predicted high is **≥2°F outside** *B* **after** adding a **+1°F bias correction** to the live
   feed. SFO/LV/MIN all fail this test; they become no-trades. ATL/SEA still pass.
4. **🟠 Down-weight (or refuse) trades when the data is stale.** If the last ob is >20 min old or pre-peak,
   widen the model band hard or don't trade — you were most confident exactly when you were most blind.
5. **🟡 Size inversely to margin.** Your biggest position (MIN, $19.5) had one of the thinnest true margins.
   Position size should scale with *bias-corrected* margin, not with how good the raw number looks.

## F. Bottom line of the reevaluation

> The losses were **not** a modeling failure and **not** mainly bad luck. Our data pipeline **stopped
> collecting before the daily peak and never ingested the continuous-max observation Kalshi settles on**, so
> the model under-predicted every high by 1–2°F. You then placed **full-size bets on 1–2°F margins** — i.e.
> entirely inside that known error. Fix the collector and adopt a +1°F-corrected ≥2°F margin rule, and four of
> today's five losses (SFO, LV, MIN, and the PHIL scratch) either flip or never get placed.

---

# ADDENDUM 2 — VERIFIED against the live Lightsail data (supersedes the "collector stopped" claim in C–F above)

I was wrong in Addendum §C that the collector died — that was only the **stale local copy**. The Lightsail
box (`ubuntu@52.208.3.202:~/weather-revisit/data/`) ran cleanly all night: `temp5min` to 02:55Z, `sixmax` to
03:00Z, and a full `forecasts_2026-06-29.csv`. Here is what the pipeline **actually recorded** and **actually
predicted**, which lets me test your hypothesis directly.

## G. The pipeline recorded TWO different peaks — and the model used the wrong one

| Station | `temp5min` day_max (5-min sampled) | `sixmax` 6-hr continuous max (true NWS peak) | Kalshi bucket | Captured the settle? |
|---------|-----------------------------------|----------------------------------------------|---------------|----------------------|
| SFO | **73** | **74** | 74–75 | ✅ `sixmax` got it, `temp5min` missed by 1° |
| PHX | **102** | **103** | 102–103 | ✅ `sixmax` got it, `temp5min` missed by 1° |
| LAS | 91 | **92** | 93–94 | ❌ both read 92 |
| MSP | 91 | **92** | ≥94 | ❌ both read 92 |
| ATL | 95 | 95 | 97–98 | ✅ (NO won anyway) |
| SEA | 64 | 64 | 67–68 | ✅ (NO won anyway) |

**Your hypothesis is CONFIRMED for SFO and PHX.** The true continuous peak (74°, 103°) *was* sitting in our
`sixmax` file — it matched Kalshi exactly. But the forecast model keyed off the **5-min-sampled `day_max`**
(73°, 102°), which misses the brief sub-degree spike between 5-minute samples (and is smoothed by the
rolling-5-min average). The correct number existed in our own data; the model just didn't use it.

## H. The bigger culprit — the model declared `peak_reached` too early and collapsed its uncertainty

Pulling the model's prediction **at each order time** from `forecasts_2026-06-29.csv` exposes the real failure:

| Trade | Model `predicted_high` @ order | `peak_reached`? | CI95 | True high | Miss |
|-------|-------------------------------|-----------------|------|-----------|------|
| **LV** B93.5 NO @20:00Z | **82°** | **YES (locked)** | ±3.7 | 92° | **−10°F** |
| **SFO** B74.5 NO @21:06Z | **72°** | **YES (locked)** | ±1.4 | 74° | −2°F |
| **MIN** T94 YES @19:48Z | **90°** | **YES (locked)** | **±0.9** | ≥92° | −2 to −4°F |
| **PHX** B102.5 NO @18:55Z | 98.2° | no | ±5.8 | 103° | −5°F |
| ATL NO | 90° | yes | ±3.0 | 95° | −5° (NO still won) |
| SEA NO | 62° | yes | ±1.7 | 64° | −2° (NO still won) |

The pattern is unmistakable: **the model fired `peak_reached=1` hours before the actual peak and froze
`predicted_high` at the temperature reached so far, then shrank the confidence interval to near-zero.**

- **LV**: at 20:00Z (1pm local) it declared Las Vegas had *already peaked at 82°* and predicted a final high of
  **82**. The real high was **92** — a **10°F** error. You bought NO on 93–94 partly because the model said the
  high was nowhere near it. The model was catastrophically, confidently wrong.
- **MIN**: predicted **90° with a ±0.9°F CI** and `peak_reached=1`. That razor-thin band is exactly what made
  you put your **largest** position ($19.5) on YES <94. A ±0.9° CI on a day that finished ≥92–94 is dangerous
  overconfidence.
- **SFO**: predicted **72°, peak_reached=1**, when the continuous max was 74°. Same premature-peak bug + the
  `day_max`-vs-`sixmax` gap stacked together.

ATL and SEA "won" only because those highs happened to stay below the bucket *despite* the model also
under-predicting them by ~2–5°F. You were right for the wrong reason there too.

## I. So: data problem or confidence problem? — the verified answer

It is **three layered problems, and the data is the smallest of them**:

1. **Model bug (primary):** premature `peak_reached=1` + frozen `predicted_high` + collapsed CI → the model
   under-predicted *every* station by 2–10°F and reported near-certainty while doing it. This alone explains
   LV, MIN, and the over-sizing.
2. **Wrong-field data issue (secondary, your hypothesis — confirmed for SFO/PHX):** the true peak was in
   `sixmax` but the model consumed the low-biased 5-min `day_max`. Fixing this flips SFO and PHX inputs to the
   correct 74°/103°.
3. **Possible source discrepancy (unconfirmed, LAS/MSP):** *every* number we hold — `temp5min`, `sixmax`,
   hourly METAR, and IEM's official daily — says **LAS 92° and MSP 92°**. At 92°, LV-NO (93–94) and MIN-YES
   (<94) should **win**. If Kalshi truly settles them as losses, its settlement source recorded ≥93/≥94, which
   is **higher than anything our pipeline or the public NWS feeds report**. ⚠️ The markets were still `active`
   (unsettled, empty overnight book) when I checked — so the LV/MIN "loss" may be an overnight mark, not a
   final settle. **This must be confirmed at ~11:30Z settlement.** If they do settle against you at a number no
   public source shows, that's a genuine "different source" problem worth escalating.

**Bottom line:** Your instinct was half right. There *is* a data issue — but it's narrow (the model reads the
5-min `day_max` instead of the continuous `sixmax`, costing exactly the 1° on SFO/PHX). The **dominant** cause
is a **model bug**: it called the peak too early, under-predicted by up to 10°F, and broadcast false
confidence (±0.9°F) that drove your biggest, worst-margined bet (MIN). And for LV/MIN there may be a *third*
issue — a settlement-source gap — that I cannot confirm until the markets actually settle.

## J. Fixes (verified, replaces §E)

1. **🔴 Feed the model the `sixmax` continuous-max group, not the 5-min `day_max`.** This is a one-field change
   that would have corrected SFO and PHX inputs. Backtest/settle everything against `sixmax`.
2. **🔴 Fix the `peak_reached` logic — it is firing hours early.** LV was flagged "peaked" at 1pm local at
   82°; SFO and MIN likewise. Until the climatological peak window has *passed* (and ideally until temps have
   actually fallen for N consecutive obs), `peak_reached` must stay 0 and the CI must stay wide.
3. **🔴 Floor the CI / forbid sub-1°F confidence intervals.** A ±0.9° CI that drove a $19.5 position on a day
   that missed by 2–4° is the single most expensive line in the model. Floor sigma at the empirical
   peak-prediction error (several °F early in the afternoon).
4. **🟠 Trust the market over a model that disagrees by >1 bucket.** On every loser the market's modal bucket
   was *above* the model's frozen prediction (market 93–94 vs model 82 for LV). When the market sits a full
   bucket above your model near peak, that is the market pricing the afternoon ramp the model just zeroed out —
   defer to it.
5. **🟠 Confirm the LAS/MSP settlement at ~11:30Z** and, if they settle above 92°, open a data-source ticket:
   our `sixmax`/METAR/IEM all read 92 and that needs reconciling with Kalshi's source before trusting any
   Vegas/Minneapolis edge again.

---

## 6. One-line takeaway (original analysis)

> **Your winners (ATL, MIN) came from betting against a biased market forecast; your loss (PHX) and your two
> knife-edge trades (LV, SFO) came from fading the market's modal bucket at ~even money with ≤1°F of margin —
> which is inside our own measurement noise. Trade the model-vs-market disagreement, not the bucket; and never
> take a NO that's only 1°F from the realized high.**
