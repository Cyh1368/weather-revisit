# Kalshi — Survey for Other Settlement-Lag Markets

**Question:** Beyond weather, which Kalshi markets share the structure — a third-party agency
releases a publicly-available value, after which some contracts are **100% determined** while
still trading — and do any of them carry an exploitable settlement-lag edge?

**Verdict: the structure is widespread, but the exploitable edge is not.** The annual
financial/economic extremal markets and the agency count markets are **efficient or
impractical**. The weather edge appears specific to its combination of *daily frequency +
quiet intraday locks + many illiquid per-instance markets*.

---

## Method
- Enumerated all open Kalshi events by category (Politics, Sports, Economics, Financials,
  Science/Tech, Companies, Climate/Weather, …).
- Identified the families with the weather-like "running extremal / cumulative vs buckets on a
  public feed" shape.
- Pulled their bucket ladders + live bid/ask, read `rules_primary` for the data source, and
  compared market pricing against the **actual third-party data** (FRED for econ/financial;
  market-implied counts for CDC) to find any bucket already locked but mispriced.
- Ran a candlestick backtest on the one family with settled crossings (CPI).

---

## Families examined

### A. Annual financial/economic extremal — "how high/low will X get this year"
`KXDJIA` (Dow), `KXFTSE/KOSPI/NIKKEI/NIFTY/IBOV/ME` (indices), `KXWTIMAX/MIN` (oil),
`KXNGASMAX/MIN` (Henry Hub natgas, EIA), `KXAAAGASMAX/MIN_*` (AAA gas), `KXUSDBRLMAX`,
`KXUSDX` (DXY), `KXMORTGAGERATE` (Freddie Mac 30Y), `KXU3MAX` (BLS unemployment),
`KXHIGHINFLATION/KXLCPIMAXYOY` (BLS CPI).

Structure is **identical to weather** (running max/min vs "above/below X" buckets, public
agency feed). But checking live data (FRED) vs the ladders:

| Series | Public YTD extreme | Lowest open strike | Locked? |
|---|---|---|---|
| 30Y mortgage | max 6.53% | Above 6.6% | No (not crossed) |
| WTI | max $114.58 | $115.01+ | No |
| Dow | max 51,999 | $53,000+ | No |
| U-3 unemployment | max 4.4% | Above 4.5% | No |
| Henry Hub natgas | max $30.72 (Jan) | $4.01+ | **No** — spike was *pre-issuance* |

Two reasons there's no edge:
1. **Strikes sit above the current running extreme** — open buckets are genuine forward
   probabilities, not locked.
2. **The "after Issuance" rule** neutralizes pre-open spikes. Natgas hit $30.72 on Jan 23, but
   the markets opened Mar 11; post-issuance natgas stayed ~$3, so nothing is locked. The market
   correctly prices "$7+" at ~34¢ as a *future* winter-spike probability.

These markets are also **slow (annual horizon) and well-watched**, so when a threshold does
cross it is a known event and reprices immediately — the opposite of weather's quiet lock.

### B. Agency cumulative counts
`KXH5N1COUNT`, `KXTBCOUNT`, `KXMPOXCOUNT`, `KXSCREWWORMCOUNT`, `KXGONORRHEACOUNT` (CDC/agency
case counts; monotonic; "Above N" buckets). Right structure, and **illiquid** (promising on
paper). But:
- **No buckets are locked**: "Above 0" trades at 44–45¢ (H5N1, screwworm) → the running count is
  still ~0, so the whole ladder is forward probability, not locked.
- Agency counts publish with **long lags at obscure times**, and **lock events are rare**
  (a few per year). Even if a lag appeared, it's not a recurring, capacity-bearing edge.

### C. CPI backtest (the only family with settled crossings) — `KXHIGHINFLATION`
"Any CPI YoY report above X% in 2026." 12 settled markets, all YES. Pulled the full daily
candlestick history of the high-volume **T3.5** ("above 3.5%"):

> Price climbed **gradually** Jan→May: ~0.10 → 0.30 (Feb) → 0.45–0.69 (mid-Mar) → 0.86–0.95
> (early Apr) → 0.97–0.99 (late Apr) → settled YES (May 12).

There is **no sharp lock-then-lag**: no point where a BLS release deterministically locked the
bucket while it kept trading far below 1. By the time the locking print landed, the market was
already ~0.98. CPI is the **most-watched** release on the calendar — efficient by construction.

---

## Why weather is special (and these aren't)
The weather edge needs all four; these families miss ≥1:
1. **Deterministic intraday lock** ✔ (all families have it)
2. **Quiet / non-obvious lock moment** — weather: a mid-afternoon METAR print few watch.
   Macro releases are scheduled, watched to the second; annual crossings are headline events. �’
3. **High frequency** — weather: ~dozens of bucket-locks per day across 9 cities. Annual markets
   lock a handful of times per year; counts even less. ✗
4. **Many illiquid per-instance markets** — weather: a fresh, thin market per city per day.
   Annual/count markets are single, more-watched ladders. ✗

## Conclusion
No deployable settlement-lag edge found outside weather on Kalshi today. Closest *latent*
candidate is the agency-count family (illiquid, deterministic) — worth a periodic re-check if a
count ever crosses a bucket while the ladder lags — but it is low-frequency and not currently
mispriced. The financial extremal family is efficient. Recommend staying with the weather
trader; re-survey if Kalshi launches **daily** non-temperature weather (rain/wind) or
**per-release** macro ladders that stay open post-print.
