# weather-revisit — model-vs-market trading on Kalshi daily-high temperature markets

A live system that builds its own probability distribution over each city's
settled daily-high temperature, compares it bin-by-bin against Kalshi's
`KXHIGH*` market prices, and trades only the edges that survive a battery of
robustness sweeps. It runs as one process — `live_dashboard.py` (dashboard,
data collectors, auto-buy and auto-exit engines, port 8099) — fed by
`collector.py` on a Lightsail box, with `forecast.py` as the model.

This README documents the **methodology**. For the current operating state,
repository map, historical timeline, and development handoff, start with
[`docs/REPOSITORY_GUIDE.md`](docs/REPOSITORY_GUIDE.md). For operations
(commands, deployment, gotchas) see [`CLAUDE.md`](CLAUDE.md). Two earlier strategies
(settlement-lag and cross-bucket arb) are parked; see
[Parked strategies](#parked-strategies).

## Current operational status

The dashboard and collectors are maintained. **Automatic entry and exit are
both disabled in code** (`AUTO_BUY_ENABLED = False` and
`AUTO_EXIT_ENABLED = False`, as of 2026-07-10), so a local run is
observational and does not place orders. The historical NO-only model-edge
entry leg was deleted on 2026-07-07; the latest experimental entry leg is
lotto-tail **YES**, while the separately model-free guaranteed-win **NO** path
remains implemented. Do not treat the historical NO-only discussion below as
the currently enabled strategy.

---

## The trade

**Current settlement notice (October 2026):** Kalshi's event rules name The
Weather Company as the verifier. Its public Daily Climate page says US values
relay NWS/NOAA CLI reports, with CF6 as a backup. The dashboard now shows each
event's source code from Kalshi's rules, a direct link to that page, and NWS
CLI/ASOS values labeled as proxies. The old automatic entry rules remain
blocked. The strategy discussion below describes the pre-August research and
must not be read as a current validated trading plan. See
[`Weather Company settlement data`](results/Weather%20Company%20settlement%20data.md).

Historically, the NWS Climatological Report (Daily) supplied the daily-high
maximum, rounded to a whole °F and grouped
into 2°F bins plus open-ended tails. The market prices each bin all day; our
model prices them too. When the model says a bin is very unlikely and the
market still charges meaningfully for it, we buy **NO** on that bin — but only
after the edge survives sweeping the model's most uncertain assumptions
(peak time, peak magnitude) and clearing execution costs. A separate exit
engine liquidates positions the moment the day's evolution threatens them.

The engine is **NO-only** by design: a NO's loss mode (the high lands *in* the
bin) is bounded and observable intraday, and for any YES worth holding there is
a comparable NO available; holding YES adds data-noise risk on the held side
for no extra edge.

## Methodology

### 1. Know exactly what settles — and how your data lies about it

Everything downstream depends on treating observations as **bands, not
points**. The findings (all verified empirically, details in
[`QUANTIZATION_FINDINGS.md`](docs/research/forecast/QUANTIZATION_FINDINGS.md)):

- **Settlement exceeds any sample.** The NWS max is continuous; a peak between
  observations is still counted. The settled high routinely lands ~1°F above
  our sampled running max (proven: Seattle 2026-06-26, our max 64°F, settled
  65). No sampled max is ever treated as the true high.
- **MADIS 5-minute temps are whole-°C** (verified: every value an exact integer
  °C), i.e. quantized in 1.8°F steps → each reading carries a ±0.9°F band
  (`MADIS_HW_F`). Taking the max of such samples is biased in *either*
  direction and the error is temporally correlated (a plateau rounds the same
  way for an hour), so there is no point-estimate de-bias — the band must be
  propagated.
- **Hourly METAR is whole-°F, not the 0.1°C it advertises** (verified across
  215 obs: everything within 0.08°F of a whole °F) → ±0.5°F band
  (`METAR_HW_F`).
- The only faithful values are the METAR 0.1°C `T`-group and the **6-hour-max
  group**, which is the official confirmed max — used as a hard anchor.
- `asos_temp.py` computes the settlement-faithful daily high (rolling 5-minute
  average, matching how ASOS actually reports).

These half-widths appear everywhere: as noise floors in the fit, as the seed
band in the Monte-Carlo, and as de-rates in the two observation bounds (§5).

### 2. Data sources

| Feed | Cadence | Resolution | Role |
|---|---|---|---|
| MADIS `hfmetar` | 5 min | whole °C (±0.9°F) | live intraday curve, the fit's main input |
| Hourly METAR | hourly | whole °F (±0.5°F) | tighter points in the fit; 6h-max anchor; present weather |
| Open-Meteo multi-model ensemble | 3 h fetch (quota-bound) | — | independent predicted peak **time** per station: the entry timing gate, the exit sweep window, a cross-check on our fit |
| Kalshi API | 60 s | — | bin quotes (YES mid + book) and portfolio positions |

### 3. Forecast: a solar-anchored diurnal fit (`forecast.py`)

Intraday temperature is dominated by the 24-hour solar cycle, so the mean curve
is a harmonic regression — with the crucial choice that the **phase is pinned
to the solar clock, and only amplitudes are fitted**. On a partial intraday
arc a free phase is not identifiable: measured across stations, the predicted
high's spread across fit windows was 12.5°F free vs 0.9°F pinned (~14× worse),
and sweeping the pin 14:00↔16:00 moves the prediction a median of only 1.7°F —
pinning buys enormous stability for a tiny bias. The pin defaults to a
**per-station peak prior** (coastal/Gulf stations genuinely peak early via sea
breeze; continental/desert stations climb into mid-afternoon; see
[`peak-timing-report.md`](docs/research/forecast/peak-timing-report.md)) and is exactly the parameter
the robustness sweep (§5) later perturbs.

Around the mean curve:

- **AR(1) residual structure.** Intraday residuals are strongly autocorrelated,
  so the classic iid band is the wrong shape. The lag-1 autocorrelation gives a
  correlation time τ; the band starts narrow at the last reading (the current
  anomaly is known and carried forward — persistence correction) and fans out
  to the residual spread. The residual σ is floored at the quantization std
  (0.52°F) so a smooth-looking day can never claim sub-measurement precision.
- **Remaining-rise cap.** A morning fit can extrapolate an impossible afternoon
  (a KDEN fit once predicted 137°F). The predicted high may not exceed the
  running observed max by more than 22°F — anchored to each station's *own*
  obs max, so it is tight where it must be and never binds an afternoon fit.
- **Turnover guard.** The pinned cosine always slopes up toward mid-afternoon,
  so once the day has demonstrably rolled over (max is ≥75 min old *and* temps
  have since dropped ≥2°F — a flat plateau deliberately does not count), all
  further rise is forbidden and residual uncertainty collapses to the peak
  reading's own measurement band.
- **Peak-latch gate.** `peak_reached` (which collapses the CI onto the obs max)
  may only fire on a confirmed turnover or once the clock has actually reached
  the pinned peak — the 2026-06-29 loss came from latching hours early
  ([`TRADE_REVIEW_2026-06-29.md`](docs/research/strategy/TRADE_REVIEW_2026-06-29.md)).
- **Weather awareness.** Present weather (rain/fog from METAR) scales the model
  through two levers: active precip caps how far the afternoon can still climb
  (decaying with horizon, so a clearing day recovers) and widens the predictive
  spread. Dry days are untouched. See
  `docs/research/intraday-weather/08-precipitation-and-weather-effects.md`.

Full write-ups: [`FORECAST_MODEL.md`](docs/research/forecast/FORECAST_MODEL.md),
[`FORECAST_AR1_DISTRIBUTION.md`](docs/research/forecast/FORECAST_AR1_DISTRIBUTION.md), and the
research deep-dive in [`docs/research/intraday-weather/`](docs/research/intraday-weather/).

### 4. From curve to bin probabilities: running-max Monte-Carlo

The settled high is a **binned integer maximum** — an order statistic, not a
Gaussian draw. The max of a noisy curve is biased upward, the rounding is
non-linear, and once the real peak passes the uncertainty collapses. So no
closed form: 2,500 simulated finishes of the day, each path carrying

1. a coherent draw of the fit coefficients β\* ~ N(β, σ²(XᵀX)⁻¹) — the
   whole-curve uncertainty that dominates in the morning;
2. AR(1) residual noise on top, started from the last observed anomaly;
3. a peak seeded at `obs_max` ± its **own measurement band** (±0.9°F if a MADIS
   reading holds the max, ±0.5°F if a METAR does) — the quantization of §1
   entering the settlement distribution directly;
4. every step clipped at the (weather-decaying) rise cap.

Each path's running max, rounded to integer °F, is tallied into `high_dist`
(e.g. `{96: 0.33, 97: 0.56, 98: 0.11}`), which maps directly onto Kalshi's
bins → `model_p` per bin. Details: [`MONTE_CARLO_HIGH_DIST.md`](docs/research/forecast/MONTE_CARLO_HIGH_DIST.md).

### 5. Edge, and whether the edge is robust

Raw edge per bin is `model_p − kalshi_p` (Kalshi YES mid). A raw edge is not
tradeable — the screens are the strategy:

- **Peak-time sweep.** The pinned peak is the model's most uncertain input, so
  the server re-runs the distribution across a grid of peak times (12:00–19:00
  local, 30-min steps; lighter 800-path sims) and asks: what fraction of sweep
  points agree on the edge's *sign* (`p0` gate), and what fraction show a
  *strong* edge — model_p beyond a probability bar with edge beyond a margin
  (`p1` gate)? An edge that flips when the assumed peak moves an hour is
  fragile and skipped. (Same idea as `peak_robustness.py`, run server-side for
  every bin.)
- **Magnitude sweep.** The whole fitted curve is shifted ±1°F and the gates
  must still hold. "We under-predicted the high by 1°F" is the canonical NO
  loss mode (every 2026-06-29 loser was ≤1°F clear); BELOW bins are also swept
  down, since over-prediction is *their* loss mode.
- **Two observation bounds bracket reality.** `synth_high` = max(model
  prediction, MADIS max + its band) is the highest *plausible* true high —
  above-bin NOs must clear it by a margin (the settled high can exceed our
  samples, §1). Its mirror, the **observation floor** = strongest of {6h-max,
  METAR max, MADIS max}, each conservatively de-rated by its own band, is the
  lowest the settlement can possibly be — it marks bins **impossible** and
  powers the guaranteed-win path below.
- **Danger zone.** A bin whose bottom sits within a small margin of a
  still-rising `synth_high` needs the stricter 2°F magnitude shift to qualify.

### 6. Entry engine (auto-buy)

Every 60 s, each station-bin must pass **all** gates (constants and rationale
at the top of `live_dashboard.py`; change them via the `tune-auto-trade`
skill):

- sign-consistency and strong-edge fractions across the sweep (§5), evaluated
  over the **ensemble peak ± sd** window;
- the one-sided band, magnitude-sweep, synth-margin, and danger-zone tests (§5);
- **dry weather only** — the model's weather levers reduce but don't eliminate
  precip risk, so rain/fog days simply don't trade;
- **timing gate**: no entry until local time is within 4 h of the ensemble
  predicted peak — early-morning fits produce the model's most confident and
  most wrong calls (replay-verified: a 5 h lead opened bin-edge NOs that won
  40%);
- **execution-quality gates**: the edge tests run on the YES mid, but a NO
  fills at the NO ask (worse by half the spread) plus a fee — so the candidate
  must also clear a hard price ceiling (~70¢; expensive insurance isn't edge)
  and a positive *worst-case* net: (1 − max sweep model_p) − cost − fee ≥
  minimum. Order placement refuses book levels above the same ceiling rather
  than walking a thin book.

**Guaranteed-win path** (model-free, sized larger): once the observation floor
(§5) has passed *above* a bin's entire range, the settled high can never land
in it — its NO is a locked win regardless of any forecast. If the market still
sells that NO below 90¢, buy it. No edge, timing, weather, or synth gate
applies, because those all guard against the model being wrong and here there
is no model.

### 7. Exit engine (auto-exit)

Every 60 s, each held position is checked against exit rules; any hit
liquidates at market with repeated fill-or-kill orders (capped, rate-limited).
Exit when any of:

1. the swept model band breaches a threshold on the held side;
2. **synth-margin decay** — an above-bin NO's cushion over `synth_high` erodes
   (peak-aware: once the ensemble peak has passed *and* fresh obs confirm a
   decline, the bar relaxes so a ratcheted `synth_high` doesn't force exits on
   non-threats);
3. the 6h-max floor makes the held bin impossible;
4. hard stop: price < 20% of entry;
5. take-profit at ≥ 96¢;
6. **danger-zone +1°F sweep breach** — immediate, no debounce: the
   "under-predicted by 1°F" loss mode materializing;
7. nervous take-profit: a +1°F sweep breach anywhere while in profit — take the
   bid rather than ride a model-flagged risk to settlement;
8. risk-cap trim: partial liquidation when a sweep-flagged position's max loss
   exceeds the per-position dollar cap.

A **physically locked** position (post-peak, confirmed decline, bin
unreachably far above the day's max) suppresses the model-based rules — only
price rules can still fire. Live orders require the per-host
`data/AUTO_EXIT_ARMED` marker; everything runs dry (evaluate + log) otherwise.

### 8. The feedback loop: replay, post-mortem, encode

The methodology is self-correcting by procedure:

- **`replayer.py`** (port 8100) rebuilds the dashboard's full state from the
  archived per-tick CSVs at any past moment, with **no look-ahead**, and calls
  the *same* `build_payload` — so any trade, signal, or rule change can be
  inspected exactly as the live system would have seen it.
- Each live auto-trade attempt also writes one immutable, versioned record to
  `data/auto_trade_replays.jsonl`. It contains the station-day MADIS/METAR/
  six-hour temperature history, full model/ensemble inputs and bin probabilities,
  all event-bin bid/ask quotes with their capture ages, and the selected
  contract's order-book depth. The matching `replay_id` is included in
  `data/auto_trade_decisions.jsonl` claim/result records.
- Every loss gets a dated review (e.g.
  [`TRADE_REVIEW_2026-06-29.md`](docs/research/strategy/TRADE_REVIEW_2026-06-29.md)); the conclusions
  land as constants whose comments carry the date and incident that set them.
  Reading the constants block of `live_dashboard.py` *is* reading the
  strategy's history.
- `scripts/check.sh` (syntax + imports + unit tests, including the
  settlement-faithful `test_asos_temp.py`) gates every change; the
  `deploy-lightsail` skill gates what reaches the live box.

## Running it

```bash
bash scripts/check.sh                     # verification loop
python3 live_dashboard.py --port 8099     # local dashboard (dry-run, no orders)
python3 replayer.py                       # replay a past day at :8100
./fetch_data.sh --weather                 # sync Lightsail archives -> data/history/
```

Dependencies: `requests`, `cryptography`, `flask`; Kalshi credentials in `.env`
(see `.env.example`). The live deployment (Lightsail, pm2, arming, the 2 GB
memory constraint) is documented in [`CLAUDE.md`](CLAUDE.md).

## Repository map

| File | Role |
|---|---|
| `live_dashboard.py` | the live system: constants → payload build → auto-exit/auto-buy → inline HTML/JS frontend |
| `forecast.py` | solar-anchored diurnal fit + running-max Monte-Carlo (§3–4) |
| `asos_temp.py` | settlement-faithful rolling-5-min daily high |
| `fetch_madis.py` / `fetch_metar.py` / `fetch_ensemble.py` | data sources (§2) |
| `collector.py` | Lightsail per-tick CSV writer feeding the archives |
| `dashboard.py` | shared library (+ legacy hourly dashboard) |
| `replayer.py` | no-look-ahead replay of any past day (§8) |
| `kalshi_auth.py` | signed Kalshi API client (RSA-PSS) |
| `peak_robustness.py` | standalone peak-sweep screen (network I/O at import — never import it) |

## Parked strategies

Two earlier deterministic-edge strategies are kept runnable but inactive — the
settlement-lag lock trader (`archive/legacy/weather_trader.py`, buys bins that realized
observations have already decided; see
[`SETTLEMENT_LAG_STRATEGY.md`](docs/research/strategy/SETTLEMENT_LAG_STRATEGY.md)) and the
cross-bucket arbitrage scanner (`archive/legacy/arb_scanner.py`; see
[`ARB_SCANNER.md`](docs/research/strategy/ARB_SCANNER.md)). Everything `poly_*` (Polymarket) is
likewise parked. Do not modify these unless explicitly asked.

## Weekly walk-forward daily-high strategy

The weekly model uses the 19:00 UTC Kalshi midpoint as its starting
probability. A ridge-regularized logistic regression adjusts its log odds
using the current midpoint, the change since 18:00 UTC, and the difference
between the market and the station's empirical remaining-warming forecast.
That forecast adds historical station-specific temperature rises to the
current day's observed maximum through 17:00 UTC. The model updates both
components every seven days using the trailing 29 calendar days, omitting the
immediately preceding day and requiring finalized labels before the refit cutoff.

The strategy selects the highest modeled edge per city-day when it clears the
ask, rounded taker fee and 1¢ execution allowance by 3¢. Each order is for **one
contract with a $1 maximum modeled cost including fees and allowance**.
Before submission, it rechecks settlement rules, price and displayed depth,
then sends a fill-or-kill limit order. Positions are held through settlement.

| Schedule | Trades | October net | Nov 1–Dec 6 net | Combined net |
|---|---:|---:|---:|---:|
| Frozen September | 84 | +$1.16 | −$1.79 | −$0.63 |
| Weekly, trailing 29 days | 52 | −$0.41 | +$1.40 | +$0.99 |
| Every 28 days, trailing 29 days | 69 | +$1.16 | −$1.68 | −$0.52 |
| Weekly, expanding | 57 | +$0.26 | +$0.99 | +$1.25 |

The selected weekly rolling schedule improved modeled P&L by $1.62, with a
paired 95% day-block interval of −$4.77 to +$8.10. The replay uses candle closes
and modeled costs. Actual fills depend on available liquidity after the close.
[Research report and replay](results/Daily%20high%20strategy%20validation.md#does-retraining-improve-profit)

Run the autonomous process from the repository root. It wakes daily between
19:00:20 and 19:05 UTC, snapshots the public inputs, fits or reuses that week's
model, and evaluates entries. Omit `--loop` for a single invocation inside
that window. Paper mode is the default. Explicit `--live` uses the repository
Kalshi credentials. Use it as the sole auto-entry process for the account and
these markets, since the dashboard has its own independent entry engine.

```sh
.venv/bin/python research/trade_weekly_weather.py --loop
.venv/bin/python research/trade_weekly_weather.py --loop --live
```

The dated captures under `data/weekly_weather/{paper,live}` retain both hourly
books, weather inputs, exchange settlement timestamps, model coefficients and
station distributions, selected signals, and live quote checks and order
responses. Later runs refresh settlement outcomes in their own captures.
Retain the directory across restarts. Per-event claims and stable client
order IDs prevent duplicate attempts, including after an ambiguous exchange
response. Use the client order ID to locate the exchange record in that case.
The hourly archive records candle prices and volume. The IEM archive provides
observation timestamps, while historical publication and revision timing is
approximated by the observation cutoff.

The collection and fitting stages also run independently. For example, the
following saves an input capture and fits the scheduled week for December 8.

```sh
.venv/bin/python research/collect_weekly_weather.py 2026-12-08 data/weekly_capture
.venv/bin/python research/train_weekly_weather.py 2026-12-08 data/weekly_capture data/weekly_capture/model.json
```

### Run on an always-awake computer

Use a Linux host or Mac with continuous power and internet access. Disable
system sleep while plugged in. The display can sleep. Keep the host clock
synchronized. The trading window uses UTC regardless of the host time zone.

```sh
git clone https://github.com/Cyh1368/weather-revisit.git
cd weather-revisit
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python research/trade_weekly_weather.py --loop
```

Use Python 3.11 or later. The command above runs in paper mode and takes
its first capture during the next 19:00 UTC decision window.

#### Kalshi credentials

In your Kalshi production account, create a trading API key and save its API
key ID and downloaded RSA private key. From the repository root, create a
private `.env` using the template, then edit it locally.

```sh
umask 077
test -e .env || cp .env.example .env
chmod 600 .env
${EDITOR:-vi} .env
```

Set `KALSHI_API_KEY` to the key ID. Put the full multiline PEM on
`KALSHI_PRIVATE_KEY`, with the opening line starting immediately after the
equals sign. Keep the original header, footer and line breaks.

```dotenv
KALSHI_API_KEY=your-production-api-key-id
KALSHI_PRIVATE_KEY=-----BEGIN RSA PRIVATE KEY-----
paste-the-original-key-body-here
-----END RSA PRIVATE KEY-----
```

The runner reads `.env` from the checkout root. Git ignores that file.
To confirm the credentials without submitting an order, run a read-only
balance request and print only a success message.

```sh
PYTHONPATH=scripts .venv/bin/python -c 'from kalshi_auth import Kalshi; Kalshi().balance(); print("Kalshi authentication OK")'
```

#### Linux service with automatic restart

Create `~/.config/systemd/user/weather-weekly.service` with the following
contents. These paths assume the repository is in your home directory.
Adjust both paths if you cloned it elsewhere.

```ini
[Unit]
Description=Kalshi weekly daily-high strategy

[Service]
WorkingDirectory=%h/weather-revisit
ExecStart=%h/weather-revisit/.venv/bin/python -u research/trade_weekly_weather.py --loop
Restart=on-failure
RestartSec=15
UMask=0077

[Install]
WantedBy=default.target
```

```sh
sudo loginctl enable-linger "$(id -un)"
systemctl --user daemon-reload
systemctl --user enable --now weather-weekly.service
journalctl --user -u weather-weekly.service -f
```

After verifying a paper capture, append `--live` to the service's `ExecStart`
line to enable real orders. Run `systemctl --user daemon-reload` and
`systemctl --user restart weather-weekly.service` after editing. Stop it with
`systemctl --user stop weather-weekly.service`. Keep
`data/weekly_weather/live` across restarts so the runner retains its order
claims. Check that the dashboard's independent auto-entry process is stopped
before enabling live mode on the same account.

On macOS, a foreground run with
`caffeinate -i .venv/bin/python -u research/trade_weekly_weather.py --loop`
keeps the computer awake while the command runs. Keep that terminal session
open. Use the Linux service setup above for unattended restart after a reboot.
