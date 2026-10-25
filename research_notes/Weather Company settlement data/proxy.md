# Public proxy for Weather Company daily highs

## Which public observations correspond to current Kalshi contracts?

### Takeaway
Current daily-high rules identify a climate-report code for the contract's site. NWS Daily Climate Reports carrying the same codes are the closest verified free public proxy found, but Kalshi explicitly settles on The Weather Company's final value, so the NWS value is not authoritative.

### Cited Findings
- The Chicago Oct 25 event names Chicago `CLIMDW` and The Weather Company. The NWS `CLIMDW` product identifies the Chicago-Midway climate site, and the Weather Company Kalshi page separately lists Chicago Midway `KMDW` and O'Hare `KORD`. [Kalshi Chicago rules](https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26oct25); [NWS CLIMDW](https://marine.weather.gov/product.php?format=CI&glossary=1&issuedby=MDW&product=CLI&site=IWX&version=1); [Weather Company public page](https://weather.com/kalshi).
- Other checked Kalshi events name Dallas `CLIDFW`, Phoenix `CLIPHX`, Washington DC `CLIDCA`, Atlanta `CLIATL`, Miami `CLIMIA`, and San Francisco `CLISFO`, all with The Weather Company as verifier. [Dallas](https://kalshi.com/markets/kxhightdal/dallas-maximum-temperature/kxhightdal-26oct25); [Phoenix](https://kalshi.com/markets/kxhightphx/phoenix-high-temperature-daily/kxhightphx-26oct25); [DC](https://kalshi.com/markets/kxhightdc/washington-dc-daily-max-temp/kxhightdc-26sep25); [Atlanta](https://kalshi.com/markets/kxhightatl/atlanta-max-temperature/kxhightatl-26sep28); [Miami](https://kalshi.com/markets/kxhighmia/highest-temperature-in-miami-on-aug-30-2026/kxhighmia-26aug30); [San Francisco](https://kalshi.com/markets/kx/m/kxhightsfo-26aug15).
- NWS says the daily CLI uses the designated station's internally computed high, whose rolling five-minute values need not equal transmitted five-minute or hourly observations. A full-day CLI is generally issued after midnight; preliminary values can be revised. [NWS observations FAQ](https://www.weather.gov/lot/weather_observations_faq); [NWS climate product directive](https://www.weather.gov/media/directives/010_pdfs/pd01010004curr.pdf).
- NWS provides a public API for observations and text products. Its documented data are free, with reasonable rate limits; the official product API supports `GET /products/types/CLI/locations/{office}` and `GET /products/{id}`. Recent station observations are retained for seven days. [NWS API documentation](https://www.weather.gov/documentation/services-web-api); [NWS API specification](https://api.weather.gov/openapi.json).

### Inferences
- The repo's existing MADIS `KMDW`/METAR/6-hour-max series is a sensible intraday proxy for a `CLIMDW` contract. Its readings should be labeled as same-station public observations, with original observation times and quantization limits, and should never be called a Weather Company reading or certain settlement floor.
- A dashboard should attach each event's actual source code (such as `CLIMDW`) from its rules, rather than deriving all codes from a station ticker. This prevents an O'Hare/Midway mix-up and accommodates exceptions.
- The NWS CLI is a better *after-the-fact* comparator than a maximum of hourly samples, because it reports the designated daily climate maximum. It is not an intraday replacement for the current MADIS and six-hour feeds.

### Gaps
- I verified seven code mappings only. The remaining repository series require event-by-event checks before a static `CLI` mapping can be claimed complete.
- The public NWS product API's archive depth and availability of all old revisions were not tested here. A data-collection implementation should save each received product and its issue time.

## How closely do NWS CLI and the Weather Company settlement agree in examples?

### Takeaway
Six selected post-transition event-days have NWS CLI highs inside the winning Kalshi Weather Company bins. This is preliminary concordance, not an estimated correlation or a measured disagreement rate.

### Cited Findings
- San Francisco, Aug 15: Kalshi gives an exact Weather Company outcome of **69°F**; the NWS `CLISFO` full-day report says **69°F**. [Kalshi event](https://kalshi.com/markets/kx/m/kxhightsfo-26aug15); [NWS CLI](https://forecast.weather.gov/product.php?format=TXT&glossary=1&issuedby=SFO&product=CLI&site=ABR&version=13).
- Miami, Aug 30: Kalshi's winning bin is **91–92°F**; the NWS `CLIMIA` full-day report says **91°F**. [Kalshi event](https://kalshi.com/markets/kxhighmia/highest-temperature-in-miami-on-aug-30-2026/kxhighmia-26aug30); [NWS CLI](https://forecast.weather.gov/product.php?format=TXT&glossary=0&issuedby=MIA&product=CLI&site=PQR&version=47).
- Chicago Midway, Oct 20: Kalshi winning bin **69–70°F**, NWS `CLIMDW` **69°F**. [Kalshi event](https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26oct20); [NWS CLI](https://forecast.weather.gov/product.php?format=CI&glossary=1&issuedby=MDW&product=CLI&site=NWS&version=6).
- Chicago Midway, Oct 21: Kalshi winning bin **70–71°F**, NWS `CLIMDW` **71°F**. [Kalshi event](https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26oct21); [NWS CLI](https://forecast.weather.gov/product.php?format=TXT&glossary=1&issuedby=MDW&product=CLI&site=RAH&version=3).
- Chicago Midway, Oct 22: Kalshi winning bin **72–73°F**, NWS `CLIMDW` **72°F**. [Kalshi event](https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26oct22); [NWS CLI](https://forecast.weather.gov/product.php?format=CI&glossary=1&issuedby=MDW&product=CLI&site=NWS&version=2).
- Chicago Midway, Oct 23: Kalshi winning bin **71–72°F**, NWS `CLIMDW` **71°F**. [Kalshi event](https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26oct23); [NWS CLI](https://marine.weather.gov/product.php?format=CI&glossary=1&issuedby=MDW&product=CLI&site=IWX&version=1).
- The repository's archived price and forecast history ends July 10, before Kalshi's stated August 14 source transition; it therefore has no local paired post-transition values for a systematic study. [Repository audit](../../research/trading-audit/audit_results.json); [Kalshi transition notice](https://kalshi.com/markets/kxhighmia/highest-temperature-in-miami-on-aug-30-2026/kxhighmia-26aug30).

### Inferences
- These examples justify offering NWS CLI and same-station ASOS as **proxies** in the dashboard, with an explicit source label. They do not justify a numerical correlation claim, a zero-mismatch claim, or restoring guaranteed-trade automation.
- The Chicago dates are adjacent and correlated. They should not be treated as independent evidence of rare boundary behavior. An unbiased comparison should include all available post-August-14 station-days and measure exact-degree, winning-bin, and boundary-crossing disagreements by station.

### Gaps
- The event page text exposed the exact Weather Company value only for the SF example. Other checked pages exposed the winning bin, so a true Pearson correlation or degree-level bias cannot be calculated from these six pairs.
- The six cases were convenience-selected and none establish the accuracy of *intraday* ASOS floor estimates relative to a final Weather Company high. In particular, a different day's mismatch near a two-degree bin boundary could change settlement despite a high overall correlation.
