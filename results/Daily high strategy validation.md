# Can the Kalshi daily-high strategy earn its trading costs?

December 7, 2026 · One-contract paper strategies across 19 US stations

## Decision

**The supervised strategy made $1.16 in its October backtest and lost $1.79 from November 1 through December 6. Across both periods it lost $0.63 on $51.63 of cumulative modeled outlay.** It came close enough that the cost assumption matters: at every recorded ask, with the rounded entry fee and zero slippage, it would have made $0.21. That leaves just **0.25¢ per contract** for all execution shortfall. The archive cannot establish fills that precise. I implemented the strategy for paper trading and would assign it zero live capital on this evidence.

The research covers **11,058 exchange contracts, 1,843 city-days, 19 stations and 97 dates**, together with 44,633 routine station observations, the repository's earlier weather and price archives, and the candidate, fill and Grok records. There were 1,842 resolved events with exactly one winning bin each. The six contracts for Houston on December 4 remained unresolved. The supervised strategy made no selection requiring an imputed outcome. [Backtest results and input checksums](daily_high_backtest.json)

## How the models make a decision

Each strategy has to clear an executable price. A buyer of YES pays the YES ask. For NO, the equivalent ask is one dollar less the YES bid. For the new models, we charge the general one-contract taker fee rounded up to a cent, plus 1¢ per contract for execution uncertainty. At an 85¢ ask, a winner makes 13¢ on that basis and a loser costs 87¢. Seven wins cover one loss, while six leave a loss of 9¢. This arithmetic explains why a respectable weather forecast can still be a poor trade. [Kalshi fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf)

**Market calibration.** At 18:00 UTC, group earlier markets by interior bin or tail and by the midpoint's ten-cent band. Estimate the average difference between the binary settlement and the quoted YES midpoint in each group. Shrink that difference toward zero with 100 observations' worth of weight on the market and require 100 actual observations before using a group. Apply the correction to today's midpoint. Enter the side with the largest estimated advantage only if it clears ask, fee and allowance by at least 3¢. Limit exposure to one contract per city and event date. September 1–October 30 supplies training data, using only results settled before the first evaluation cutoff. November 1–December 6 is the later evaluation period. [Implementation](../research/hourly_market_calibration.py)

**Weather and market blend.** At the same cutoff, estimate how much more a station will warm. For each earlier training day with at least 18 hours of observations, subtract the as-of running maximum from the day's eventual hourly-report maximum. Add the resulting station-specific rises to today's observed maximum and count how many projections fall in each exchange bin. Give this estimate 30% weight and the market midpoint 70%. The latest eligible observation must be between 16:00 and 17:00 UTC, providing at least an hour of publication lag at decision time. The archive has observation times but cannot reconstruct every historical revision. Hourly readings can miss an intrahour peak. There were 1,139 usable training station-days. [Weather model](../research/weather_rise_calibration.py) · [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/request/download.phtml)

For both 18:00 strategies the primary paper replay waits for 19:00, requires the same side to be offered at or below the original limit, and charges that original limit. Both hour closes must have positive hourly trading volume, an interior two-sided quote and a spread of at most 10¢. A missing next-hour book produces a missed entry. We also score buying immediately and paying the displayed 19:00 ask on the confirmed subset. Hourly closes and aggregate volume do not identify queue position, available quantity at a particular price, or an actual fill. Results are measured at one contract per entry and held through exchange settlement. [Exchange candlestick definitions](https://docs.kalshi.com/api-reference/market/get-market-candlesticks)

**Supervised weather update.** A third model learns the weight on weather from actual exchange settlements. At 19:00 it starts with the market's log odds and fits a regularized correction using the level of the market odds, their change since 18:00, and the gap between the weather-only probability and the current midpoint. Fitting uses September 1–29 settlements known before October 1 at 19:00. Each September training row excludes its own day's eventual high from the station-rise distribution. The penalty is fixed at 20. The model ranks opportunities at the 19:00 executable sides and requires the same 3¢ advantage after costs, with one contract per event. Its first evaluation is October, followed by a separate November–December check. A five-day moving-block bootstrap preserves clustered weather and market behavior when estimating uncertainty. [Model and paper entry point](../research/market_weather_update.py)

## Later-period results

| Paper rule and period | Selected | Scored trades | Wins | Modeled outlay | Net | Return on outlay |
|---|---:|---:|---:|---:|---:|---:|
| Supervised update, October | 35 | 35 | 22 | $20.84 | **+$1.16** | +5.57% |
| Same fitted model, Nov 1–Dec 6 | 49 | 49 | 29 | $30.79 | **−$1.79** | −5.81% |
| Same model, both periods | 84 | 84 | 51 | $51.63 | **−$0.63** | −1.22% |
| Price calibration, Nov 1–Dec 6 | 0 | 0 | 0 | $0 | $0 | — |
| 30% weather blend, Nov 1–Dec 6, confirmed at original limit | 578 | 316 | 49 | $95.27 | **−$46.27** | −48.59% |

The supervised model trained on 1,557 eligible September contracts. It learned a positive weight of 0.247 on the recent change in market log odds and 0.095 on the weather-minus-market probability. The October profit has a wide 95% day-block return interval of **−12.8% to +27.7%**. The later interval is **−33.3% to +2.6%**. Across both periods, the worst day lost $1.13 and the largest peak-to-trough decline in cumulative daily P&L was $5.18. The midpoint had a slightly better Brier score in October (0.12259 versus 0.12293, 1,524 forecasts) and in the later period (0.12012 versus 0.12114, 1,745 forecasts). The later difference favors the midpoint even under day-block resampling. These intervals describe the fitted rule on these dates. They do not include model-selection or fill uncertainty.

The separate price-calibration model trained on 3,736 September–October contracts. Its corrections cleared the entry threshold on none of the 666 later city-days with an eligible quote. In the downloaded sample, 131 markets lacked the 18:00 quote and 126 lacked the 19:00 quote. Another 2,380 and 2,533 hour closes respectively were flagged as possible carry-forwards. The code preserves these distinctions and excludes the affected books. These are chronological historical tests. Previously published November research and the comparisons made during this study limit claims of independent discovery. [Detailed results](daily_high_backtest.json)

The weather blend shows why waiting for the quote to persist changes the sample. Buying all 578 original signals at 18:00 cost $172.07 including the modeled costs. They returned $138, a **$34.07 loss**. The 316 signals still available an hour later returned only $49. Booking those at the original limits lost $46.27. Paying the actual 19:00 closing asks reduced the loss to **$19.55** on $68.55 modeled outlay. The weather estimate also worsened the Brier score, a measure of squared probability error for which lower is better. On the same 2,075 settled forecasts, the market scored 0.1293, weather alone 0.2380, and the blend 0.1401. Better execution assumptions recover part of this loss. They cannot fix the forecast error.

## Does retraining improve profit?

On the October 1–December 6 replay, refitting weekly improved modeled P&L relative to the frozen September fit. The main comparison used the most recent 29 eligible calendar dates and held each refit fixed for seven days. Two sensitivity checks used the same 29-day lookback with a 28-day refit interval, or retained all available history with weekly refits. These schedules were chosen before running this comparison, after the original frozen-model results were known.

| Training schedule | Scored trades | October net | Nov 1–Dec 6 net | Total net | Total outlay |
|---|---:|---:|---:|---:|---:|
| Frozen September fit | 84 | +$1.16 | −$1.79 | −$0.63 | $51.63 |
| Weekly, trailing 29 days | 52 | −$0.41 | +$1.40 | +$0.99 | $33.01 |
| Every 28 days, trailing 29 days | 69 | +$1.16 | −$1.68 | −$0.52 | $42.52 |
| Weekly, expanding history | 57 | +$0.26 | +$0.99 | +$1.25 | $34.75 |

Every refit updates both the per-station weather distributions and the supervised coefficients, with the same model, entry threshold, one-contract sizing, book filters and costs. Training ends two calendar dates before the first scoring day, and only exchange labels finalized before 19:00 UTC on that scoring day can enter the fit. The first fold of every schedule reproduced the frozen model's daily scores and trades in aggregate.

The weekly rolling schedule made 10 trades in the later period, winning eight, while the frozen strategy made 49 and won 29. The rolling schedule earned a 3.0% return on modeled outlay overall. Removing the single day with the largest improvement over the frozen model leaves +$0.57 of its +$1.62 advantage. A paired 95% bootstrap interval for the 67-day cumulative improvement is −$4.77 to +$8.10, using 10,000 resamples of circular five-day blocks. The analogous interval for weekly expanding history is −$4.21 to +$9.54. These intervals describe historical variability in daily P&L and exclude fill uncertainty. The evidence supports keeping the preselected weekly rolling schedule as a paper challenger; it is too weak to establish a durable advantage or choose an optimal cadence.

Run `.venv/bin/python research/walk_forward_weather.py` to print the fold dates, training counts, period returns, forecast scores and paired uncertainty. [Walk-forward replay](../research/walk_forward_weather.py)

## What the trading logs establish

The harmonic and hybrid research incorporates five-minute MADIS data, historical station paths, weather, ensembles and peak-time stress tests. We evaluate their recorded decisions at the inputs and quotes available then. Reconstructing a missing forecast from a later daily file would introduce information unavailable at entry. Hourly NYC contracts, daily-low markets and Polymarket prices have different payoffs and are excluded from the daily-high returns.

The 5,289 candidate snapshots from October 29 through November 14 contain repeated evaluations of 105 ticker/side pairs over 84 station-days. Candidate timestamps differ slightly within a sweep. All 5,289 matched a following decision-ledger sweep marker within 250 milliseconds. The replay ranks same-sweep opportunities by payoff, uses the historically recorded distance and freshness gates, reserves one entry per station-day, then joins settlements. Of the historical rows, 4,245 predate the freshness field. An additional replay requires explicit freshness. These tables use the old ledger's continuous estimated fees and displayed entry quotes. [Candidate replay](../research/candidate_forward_evaluation.py)

| Frozen after-fee maximum-profit floor | Entries | Wins | Modeled net | Net requiring known freshness |
|---|---:|---:|---:|---:|
| 5¢ | 76 | 63 | −$1.99 | −$0.33 |
| 10¢ | 63 | 50 | −$2.04 | −$0.55 |
| 15¢ | 54 | 41 | −$2.55 | −$0.76 |

The prior 12:50-local entry filter earned $0.55 on 22 later selections, falling to −$0.06 without November 8. Requiring 1°F ensemble agreement and a 5¢ robust gap earned $0.78 on nine selections across three later event dates, falling to −$0.22 without November 8. Neither result justifies promoting a challenger on the strength of that one day. A previous hybrid replay selected a 15-for-15 configuration from a large parameter search on 28 labeled attempts. The summer cheap-YES study reported $1,680 at a $25 stake, with 91% of profit from two winners and thousands of forecast/quote joins exposed to future observations. Those studies informed the choice of chronological joins, fixed stakes and separate evaluation dates. [Hybrid replay](../docs/research/forecast/HYBRID_RULE_TUNING_2026-11-05.md) · [Prior evidence audit](Weather%20trading%20evidence%20review.md)

**Actual orders.** Of 80 recorded order outcomes, 65 had a nonzero fill, 13 had zero fills and two had errors. Fifty-three entries bought the side that ultimately won. Their logged contracts cost approximately $102.70, with $96.75 of hypothetical settlement proceeds and approximately $1.34 of entry fees, for **−$7.29** if all positions had been held. Sixty-four fees matched post-entry portfolio snapshots and one was estimated. Valuing the logged Los Angeles exit at its order limit, with an estimated exit fee, gives −$7.49. The exit log lacks the average fill price and charged fee. Fee allocation, fractional size, exits and other account trades matter. [Fill audit](../research/filled_strategy_audit.py)

**Grok trades.** The supplied ZIP contains an eight-title Notion index. Four titles concern daily highs. The Denver 40–41°F YES and Seattle 52–53°F NO trades are marked won, the DC ≤52°F NO trade is marked lost, and Miami 76–77°F NO is marked filled and open. Matching exchange contracts resolved in favor of Denver, Seattle and Miami. Denver's matching event was November 23 and DC's was November 25, one day later than their title dates. The two closed high trades with dollar amounts contribute +$0.38 and −$1.02, respectively. Denver lacks a stated payoff, and Miami's result does not establish how long it was held. Rain, lows and an unplaced trade do not count toward daily-high performance. [Supplied index](../grokbot-logs)

## Can a correct weather observation still be bought cheaply?

Among 188 unique archived full-day NWS climate reports with issuance timestamps, 95 matched a Weather Company event's final winning bin and quote geometry. All 95 highs fell in the winning bin. Among 665 evaluated contracts with a finite upper bound and station observations, 177 on 101 station-days saw a METAR at least 2°F above the highest integer that would pay YES. All 177 settled NO. This is retrospective agreement; the quote must still be available after the report arrives. The verifier changed in August, so the replay keeps the 15 June–July daily files separate from November. [Settlement audit](../research/settlement_source_audit.py) · [Event terms](https://kalshi.com/markets/kxhighmia/highest-temperature-in-miami-on-aug-30-2026/kxhighmia-26aug30)

The implemented crossing rule uses a recent, already-received report, a 2°F buffer against the last losing high, and a 5¢ winning payoff after fee and allowance. An upper tail can qualify for YES and a crossed finite upper bound can qualify for NO. It makes one attempt per station-day and requires the next distinct poll within two minutes to confirm the limit. November produced 19,272 eligible crossing observations across quote polls, with **zero corresponding purchase asks strictly between 0¢ and 100¢**. The summer replay also produced zero attempts. That contrast between 177 correctly ruled-out contracts and zero purchasable entries is the clearest evidence about this particular edge. [Crossing rule](../scripts/observed_high_strategy.py)

A second scanner verifies that all integer bins tile the event before pricing the whole ladder. An all-YES basket pays $1, and an all-NO basket of six pays $5 under ordinary settlement and complete fills. Among 108,319 complete event ladders in 3,108 November polls, the best margins after per-leg fees and reserves were **−8¢ all YES and −9¢ all NO**. Neither side produced a qualifying basket. The old live scanner also recorded the cost of filling only part of a basket. [Ladder scanner](../scripts/ladder_strategy.py) · [Historical execution record](../docs/research/strategy/ARB_SCANNER.md)

## Reproduce or collect forward evidence

From the repository root, use the project virtual environment. Refreshing outcomes and public candles uses unauthenticated market-data endpoints. The public collectors store inputs under the repository's ignored data directory. The December 7 smoke test loaded the saved model, scored 13 eligible city-days from 114 then-active contracts, and issued one paper signal. Loading the saved artifact and refitting produced identical output. This check contributes zero observations to the reported P&L.

```sh
.venv/bin/python research/fetch_strategy_outcomes.py
.venv/bin/python research/fetch_weather_hourly_sample.py
.venv/bin/python research/fetch_weather_rise_metar.py
.venv/bin/python research/candidate_forward_evaluation.py
.venv/bin/python research/filled_strategy_audit.py
.venv/bin/python research/settlement_source_audit.py
.venv/bin/python research/hourly_market_calibration.py
.venv/bin/python research/weather_rise_calibration.py
.venv/bin/python research/market_weather_update.py
.venv/bin/python scripts/observed_high_strategy.py
.venv/bin/python scripts/ladder_strategy.py
```

For a new event date, collect its hourly books in a separate file and extend the METAR download through that date. The following example uses December 7. The scorer loads the [frozen September model](daily_high_paper_model.json) and prints the day's paper candidates, sides and price limits without consulting that day's outcomes.

```sh
.venv/bin/python research/fetch_weather_hourly_sample.py --live-only --start 2026-12-07 --end 2026-12-07 --output data/paper_2026-12-07.csv
.venv/bin/python research/fetch_weather_rise_metar.py --end 2026-12-07 --output data/paper_weather.csv
.venv/bin/python research/market_weather_update.py --model results/daily_high_paper_model.json --paper-day 2026-12-07 --paper-sample data/paper_2026-12-07.csv --weather data/paper_weather.csv
```

Use the public recorder to run this experiment separately. The existing trading dashboard has its own enabled auto-entry setting. The commands below use the paper recorder and replay only. A single invocation takes one poll. Adding `--interval 60` collects successive polls for the crossing and ladder paper strategies. It records receipt times, bid/ask size when supplied, and partial-feed failures. A smoke poll collected 228 active quotes and 38 METARs across all 19 stations. The collector also passed partial-response and stale-poll checks. [Public recorder](../scripts/collect_strategy_inputs.py)

```sh
.venv/bin/python scripts/collect_strategy_inputs.py --interval 60
.venv/bin/python scripts/observed_high_strategy.py --period modern --data-dir data/strategy_forward
.venv/bin/python scripts/ladder_strategy.py data/strategy_forward/kalshi_quotes_history/quotes_*.jsonl
```

## Weekly strategy runner

The implementation adopts the weekly trailing-29-day schedule from the
walk-forward comparison. It collects timestamped public books and weather,
freezes one model per seven-day block, and saves the inputs and decision
records for replay. The live path requires one contract of displayed depth
at or below the signal limit and caps modeled total cost at $1. The runner
uses paper mode by default. [README and run commands](../README.md#weekly-walk-forward-daily-high-strategy)
