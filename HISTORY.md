# HISTORY.md

=====
[2026-10-25 08:36:10]
[Audited weather trading evidence and odds, added current-source and per-fill safety guards, and wrote a prospective validation plan.]
- [Found that current Kalshi daily-temperature events use The Weather Company after an August 2026 source change, outside the repository's July backtests.]
- [Classified the historical lotto-tail profit as an unvalidated proxy concentrated in two winners, with some forecast-after-quote joins.]
- [Traced displayed odds to an uncalibrated running-maximum simulation and a Kalshi YES midpoint rather than an executable return.]
- [Blocked the old automatic entry paths for later settlement dates and capped each YES fill at the candidate's required gross edge.]
- [Added a dashboard source alert and a report specifying source-matched snapshots, strict as-of replay, calibration, and prospective testing.]
=====

=====
[2026-10-25 08:54:31]
[Researched Weather Company settlement access and upstream data, then added event-specific source and NWS proxy reporting to the live dashboard.]
- [Confirmed the public Weather Company portal shows daily highs for free, but its terms restrict automated collection without permission.]
- [Verified that its US Daily Climate page primarily relays NWS CLI with CF6 backup, while hourly METAR observations remain intraday proxies.]
- [Compared one October 24 snapshot: 12 official and six preliminary Weather Company highs matched their NWS CLI values; one station had no Weather Company report.]
- [Updated the dashboard to read Kalshi rule source and climate ID, show NWS CLI reports and ASOS highs, and link to the Weather Company publication.]
- [Removed post-transition NWS hard-floor strikeouts, kept automatic buying blocked, and documented the access and validation limits.]
=====
