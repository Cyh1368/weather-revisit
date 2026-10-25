# External settlement and statistical methods

## What source settles these temperature contracts now?

### Takeaway
The source changed during 2026. Kalshi's dated daily temperature event rules are the controlling source. The October 25 Chicago high event specifies The Weather Company, while an older Kalshi help article still describes NWS settlement.

### Cited Findings
- Kalshi's August 30 Miami daily-high event notice says daily temperature markets transitioned from NWS to The Weather Company effective August 14, 2026. It says The Weather Company uses NWS as its primary underlying source and makes settlement data available at weather.com/kalshi. [Kalshi Miami event](https://kalshi.com/markets/kxhighmia/highest-temperature-in-miami-on-aug-30-2026/kxhighmia-26aug30).
- The October 25 Chicago daily-high event identifies Chicago CLIMDW and states that The Weather Company verifies its outcome. It warns that preliminary Weather Company data may differ from final data because of rounding and conversion. The event also provides for a delay when the exchange finds a material error, and for resolution to the last fair price if source data are unavailable at the end of the stated period. [Kalshi Chicago event](https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26oct25).
- The October 24 New York City daily-high event likewise names The Weather Company and CLINYC. [Kalshi NYC event](https://kalshi.com/markets/kxhighny/highest-temperature-in-nyc/kxhighny-26oct24).
- Kalshi's August 27 announcement says it will use The Weather Company's data to verify weather-market outcomes, and describes values drawn from one official station or several observation sources. [Kalshi announcement](https://news.kalshi.com/p/kalshi-weather-company-partnership).
- Kalshi's July 22 weather help article still says daily markets use the NWS Daily Climate Report and hourly markets use The Weather Company. That article also tells readers to check each market's own rules. [Kalshi help article](https://help.kalshi.com/en/articles/13823837-weather-markets).
- Kalshi's market-outcomes article says each contract's terms state the determining information and source. [Kalshi market outcomes](https://help.kalshi.com/en/articles/13823826-market-outcomes).

### Inferences
- Historical NWS-based backtests before August 14 should be evaluated separately from later TWC-settled events. They do not validate an October 2026 live rule without checking the new source's final values, day boundaries, station mapping, revision policy, and relation to the observations used for trading.
- A continuously observed NWS temperature does not by itself prove a TWC event impossible. A physical-lock or guaranteed-win claim needs a source-specific proof and an event-rule check. The fact that TWC uses NWS as its primary source is insufficient to show equality for every market.
- The event rules should be captured with each trade or decision, including source and text/version, because the help page and current event pages conflict.

### Gaps
- The publicly rendered weather.com/kalshi landing page says it offers verified daily climate observations but does not expose a machine-readable historical series in the fetched text. [Weather Company landing page](https://weather.com/kalshi). We did not verify how each final TWC daily value differs from NWS CLI, or whether its daily-high computation follows the same local-standard-time boundaries.
- The exact effective date for every listed series and whether any event was grandfathered requires an event-by-event rule audit. The August 14 statement is a general notice on a later event, not a complete series archive.

## What do NWS observations establish, and what do they not establish?

### Takeaway
NWS METAR values are useful intraday evidence, but the NWS itself warns that the reported 5-minute and hourly readings need not equal the final climate-report maximum. This matters even for contracts still tied to NWS.

### Cited Findings
- NWS Chicago explains that ASOS internally builds rolling five-minute temperature averages each minute and uses those values for daily highs and lows. Five-minute METAR reports convert to whole Celsius, which can produce Fahrenheit display differences of one or two degrees; hourly and special METARs include tenths Celsius. [NWS Chicago observations FAQ](https://www.weather.gov/lot/weather_observations_faq).
- NWS states that the day's high may occur between transmitted METARs, and that its calendar day runs midnight to midnight local standard time even during daylight saving time. It also describes quality-control corrections and preliminary CLI revisions. [NWS Chicago observations FAQ](https://www.weather.gov/lot/weather_observations_faq).
- NWS Phoenix gives a concrete example where rounded Celsius five-minute reports imply 117°F while the climate high from the internal rolling-average series is 116°F. It tells readers to use the daily climate report for official values. [NWS Phoenix high-resolution ASOS explanation](https://www.weather.gov/psr/HiResASOS).
- NWS Los Angeles says five-minute airport reports can be one or two degrees from the internally tracked temperature and that real-time one-minute data are not publicly available. [NWS Los Angeles temperature explanation](https://www.weather.gov/index.php/lox/asostemperature).

### Inferences
- The display should show provenance and observation resolution beside any probability or elimination flag. Treat rounded five-minute Celsius readings as intervals, and keep direct six-hour maximum reports separate from instantaneous METAR temperature.
- Backtests that use final CLI or final TWC observations as intraday information would leak future knowledge. Replays should use only observations available by each simulated decision time.

### Gaps
- The cited NWS documentation describes NWS/ASOS mechanics, not the complete TWC final-value algorithm. TWC source verification needs a separate paired-value study.

## How should forecast skill and trading edge be tested?

### Takeaway
Use predeclared, chronological evaluation on finalized outcomes, compare probability quality with executable-price economics, and account for selection among many rule sweeps. A positive selected backtest alone is not evidence of a durable edge.

### Cited Findings
- Gneiting and Raftery explain that strictly proper scoring rules reward truthful probability forecasts and discuss Brier and logarithmic scores. [Original JASA paper](https://sites.stat.washington.edu/people/raftery/Research/PDF/Gneiting2007jasa.pdf).
- ECMWF describes reliability diagrams as observed frequency against forecast probability and cautions that sparse probability bins do not support confident conclusions. It defines the Brier score as a probability verification measure. [ECMWF forecast guide](https://confluence.ecmwf.int/pages/viewpage.action?pageId=363864334).
- Hyndman describes rolling-origin time-series validation: each test point uses a training set consisting only of earlier observations. [Hyndman's time-series cross-validation explanation](https://otext.robjhyndman.com/hyndsight/tscv/).
- White's original data-snooping paper notes that reusing one history for model selection and inference can produce apparent success by chance and proposes a test against a benchmark after a specification search. [White, Econometrica](https://doi.org/10.1111/1468-0262.00152).
- Hansen proposes a superior-predictive-ability test that compares many candidate models with a benchmark and is less sensitive than White's test to poor alternatives. [Hansen paper](https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID264569_code244328.pdf?abstractid=264569).
- Kalshi's fee schedule gives the general taker-fee formula as a rounded-up function of contract price and quantity, with product exceptions. [Kalshi fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf). Kalshi warns that trading losses include entry cost and fees. [Kalshi market page](https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26oct25).

### Inferences
- For existing snapshots with final outcomes, compute model and market Brier/log scores at fixed lead times, plus reliability by probability range and city. Use paired day-level comparisons because intraday rows for one city-day share one outcome. If sample size is small, report intervals and counts rather than call a threshold calibrated.
- For a proposed trade, assess expected payoff using the executable ask, the applicable fee, and observed fill/size, not market midpoint or a price labeled as probability. Compare net realized return with simple benchmarks such as always using the contemporaneous market price, and group performance by event date to avoid treating adjacent snapshots as independent.
- Freeze the current strategy and use a prospective holdout or rolling-origin evaluation for future modifications. Record every tried threshold and gate. If past sweeps are numerous, a post-selection test such as White's or Hansen's addresses a different question than a naive confidence interval on the selected winner.

### Gaps
- These sources do not establish that the repository's model has positive edge. That requires source-matched final outcomes, immutable decision-time predictions and executable quotes, fee/fill records, and a long enough prospective record spanning changing weather and market conditions.
