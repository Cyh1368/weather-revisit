# Strategy review 2026-07-06 — manual trades, auto engine, and the low-frequency pivot

Question asked: the last ~10 days had large swings, some from manual (human) trades placed
off the dashboard graphs. (1) Identify the manual trades and judge whether the human
intervention helps. (2) Design trading logic that, backtested, earns via **low-frequency
big wins** instead of high-frequency scalping.

Data: all 1,260 account fills + settlements pulled from the Kalshi API on Lightsail,
matched against `data/auto_exit_log.jsonl` (a fill within 120 s of a logged auto
buy/liquidate event on the same ticker = auto; everything else = manual). Backtests replay
`data/history/{forecasts,prices}_*.csv` tick-by-tick, Jun-26 → Jul-06, no look-ahead,
fills capped at displayed top-of-book size, taker fees included.

## 1. Manual vs auto attribution (KXHIGH, Jun-23 → Jul-05, FIFO per-lot)

|            | lots | P&L     | win% | avg win | avg loss | shape |
|------------|------|---------|------|---------|----------|-------|
| **Manual** | 179  | +$37.86 | 74%  | +$1.72  | −$4.16   | many small wins, occasional big loss (negative skew) |
| **Auto**   | 101  | +$55.32 | 47%  | +$3.23  | −$1.79   | small losses, occasional big win (positive skew) |

- Manual's worst hits: TSEA-26JUL04-B72.5 **−$30**, TSEA-26JUN30-B64.5 **−$20** — both
  Seattle, both NO positions on bins that settled YES because the NWS continuous max
  cleared our sampled max (the documented settlement bias). The known trap keeps firing.
- Auto's best hit: TSEA-26JUL04-B72.5 **+$54** — the *same market*, opposite side, riding
  the same bias. The auto engine already produces the profile you want; it's just small.
- Manual style ≈ selling NO premium across many bins. Backtested at scale
  (NO ≤50¢, model-agreeing, accumulate): **−$477 over 10 days**. The style itself is
  −EV once sized up; its recent profit came from the benign tape, not repeatable edge.

**Verdict on human intervention:** net positive so far (+$38) but it is exactly the
high-frequency negative-skew style you said you want to leave, and both of its blow-ups
were the documented Seattle settlement-bias trap. Keep the human role at *vetoing/arming*,
not adding scalps.

## 2. Where the big-win edge actually is

Sweeping entry rules over the 11-day tick history, all profit concentrates in one shape:
**cheap "X° or below" tails on days the heat busts.** The market leaves these at 2–10¢
with real size even while the running max + our forecast make them near-certain:

- KXHIGHTSEA-26JUN29-T65 ("64° or below"): ask 2¢ with 500-lot size from 16–21 UTC while
  the observed max was 56–59°F and our model said 59–63 ± ~1.3. Settled YES at 64°F.
  $25 of patience → **+$1,155**. Market only repriced at 22 UTC.
- KXHIGHTPHX-26JUL04-T104 (+$411 on $25), KXHIGHTBOS-26JUL01-T93 (+$206): same pattern.

Controls (same execution model): buy *every* cheap market ≤10¢ → **−$3,997**; every cheap
tail → **−$627**. The model filter is what finds the winners — even though its stated
probabilities are badly overconfident (wp ≥ 0.9 wins only ~43% of the time; the
`peak_reached`/sigma-collapse bug from TRADE_REVIEW_2026-06-29 again).

## 3. The backtested low-frequency ruleset (`backtest_lowfreq.py`)

- YES only. **No NO-side scalping, no exits — hold to settlement.**
- Model prob = P(final high in bin), final = max(day_max + 0.5°F bias, N(pred, σ)),
  σ floored at **2.0°F** (kills the fake-confidence entries), worst case over
  pred ± 1.5°F and σ ×1.25.
- Enter when worst-case prob ≥ **0.85**, ask ≤ **30¢**, edge ≥ 25 pts, **18–23 UTC** only.
- Accumulate displayed size up to **$25/market**; one market can fill across many ticks.

Result over Jun-26 → Jul-06 (11 days):

| config | pos/day | total | win% | avg win | avg loss |
|---|---|---|---|---|---|
| **recommended (above)** | 2.3 | **+$1,029** | 12% | +$426 | −$11 |
| aggressive (16–23 UTC, pmin .80) | 6.2 | +$1,206 | 13% | +$228 | −$14 |
| ultra-tight (19–23 UTC, ≤15¢) | 0.7 | +$557 | 25% | +$77 avgW small | −$9 |

Same-period actual trading (manual + auto) made ≈ +$93.

### Honest caveats

- **Tiny sample.** 11 days; 3 wins produce all the profit. The strategy is structurally a
  lottery-ticket book: expect losing streaks of days-to-weeks (worst backtest stretch:
  8 consecutive negative days ≈ −$250) before a monster hits. That matches the stated
  preference, but the +EV estimate has huge error bars.
- Fills assume you take displayed top-of-book each 10-min tick. Seattle showed 500-lot
  real size, but the smaller wins may execute thinner than backtested.
- The model's absolute probabilities are **not** trustworthy (12% realized vs ≥85%
  claimed); the edge is *relative* selectivity plus price convexity. Fixing the forecast
  sigma-collapse bug should raise the floor further.

### Suggested next steps

1. Paper-trade the ruleset via the dashboard for a week (add it as a surfaced-opps mode)
   before arming; then start at $10/market.
2. Retire manual NO-scalping; keep manual only for vetoes.
3. Fix `forecast.py` sigma collapse / `peak_reached` (already diagnosed) — it directly
   sets this strategy's entry quality.

Reproduce: `python3 archive/backtests/backtest_lowfreq.py` (needs `data/history/` synced and network for
the one-time settlement-results fetch, cached in `data/market_results_cache.json`).
