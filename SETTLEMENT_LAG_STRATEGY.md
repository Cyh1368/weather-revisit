# Kalshi Weather Markets — Settlement-Lag Edge

**Status: live (1 contract per trade).** This document covers the problem, the research that
killed the original idea and surfaced a real one, the validation, and the production code.

---

## 1. The problem

Kalshi runs daily high/low temperature markets per city (`KXHIGH<CITY>`, `KXLOWT<CITY>`).
Each event tiles the day's high (or low) into ~1–2°F buckets plus tails
("85° to 86°", "87° or above", "78° or below"). Each market settles YES/NO on the
**NWS Climatological Report (Daily)** for one specific station.

We wanted an edge that produces profit. Two candidate edges were investigated:

1. **Forecast edge** — compute our own P(YES) per bucket from weather models and trade the
   gap vs the market. *(Original parked idea.)*
2. **Settlement-lag edge** — once realized observations physically lock a bucket's outcome,
   does the market lag in pricing it to 0/100? *(The one that survived.)*

---

## 2. Methods & data sources (all free, no API key)

| Source | Use |
|---|---|
| **Open-Meteo Ensemble API** (`ensemble-api.open-meteo.com`) | 122-member multi-model ensemble for the forecast approach |
| **IEM ASOS archive** (`mesonet.agron.iastate.edu`) | Historical minute/hourly station METAR temps — for backtesting lock timing |
| **aviationweather.gov METAR API** | Real-time station obs — for the live bot |
| **Kalshi public API** (`api.elections.kalshi.com`) | Markets, settled results, minute candlesticks (bid/ask history) |
| **Kalshi authenticated API** (RSA-PSS signed) | Balance, positions, fills, **order placement** |

Resolution stations: NY=Central Park (KNYC), CHI=Chicago Midway (KMDW), LAX (KLAX),
DEN=Denver Intl (KDEN), MIA=Miami Intl (KMIA), AUS=Austin-Bergstrom (KAUS),
PHIL=Philadelphia Intl (KPHL), NOLA=New Orleans MSY (KMSY), BOS=Boston Logan (KBOS, **LOW**).

---

## 3. Finding #1 — the forecast edge is dead

Running the ensemble engine live produced huge apparent edges (+40–67¢). They were **model
error, not market error**:

- **Boston low:** our ensemble said P(low ≥ 62°) = 61%; the low had already printed 64° at
  dawn (locked YES). Market: 98¢. We were wrong.
- **Miami high:** ensemble said the 92–93° bucket = 22%; the station had already hit 92°.
  Market: 89¢. We were wrong.

Causes (all known): ensemble **gridpoint ≠ NWS station** (urban siting biases of several °F),
no bias-correction, and no ingestion of realized intraday obs. **The market is priced off the
same models, bias-corrected, and ingests realized obs — it beats our naive ensemble.** Parked.

---

## 4. Finding #2 — the settlement-lag edge is real

### Mechanics
A bucket becomes **physically locked** when realized obs cross its boundary:
- **DEAD** — the high already exceeded the bucket's top ⇒ guaranteed **NO**. To monetize: *sell
  YES at the residual `yes_bid`* (≡ buy NO at `100 − yes_bid`), keep the residual at settlement.
- **LOCKED-YES** — an "X or above" bucket the high already hit ⇒ guaranteed **YES**. To
  monetize: *buy YES at `yes_ask` (< 100)*, keep `100 − yes_ask`.

### Backtest (May 5 – Jun 23 2026, 9 cities, 758 locked markets)
Lock time pinned from IEM ASOS minute METAR; prices from Kalshi minute candlesticks.

- The edge is **real but rare and ultra-short-lived**: the residual lives in the **same minute**
  the temperature crosses (25/33 events at minute 0; the rest within 1–3 min). The market
  self-corrects within ~60 seconds.
- When it fires it's **fat**: avg ~12¢/contract; the ≥5¢ subset avg ~19¢.
- Volume is dominated by the **1¢ residual** (8,279 of 12,613 profitable contracts) — i.e.
  buying a guaranteed-100 contract at 99¢.
- Estimated P&L (correct fees, margin ≥ 1°F): upper bound ~$690/50d (~$414/mo) on ~$12k of
  cycled capital; realistic 25%-fill ~$104/mo. **Lumpy** — a few tail days dominate.

> ⚠️ An early run reported false +79¢ edges. That was a **timezone bug** (naive obs times
> mislabeled pre-lock candles as post-lock). Fixed by localizing each station to its IANA zone.

### Two corrections that matter
1. **Fees are fractional cents, not whole-cent-rounded.** A real fill showed `fee = $0.0007`
   for a 1-contract trade at 99¢. Fee ≈ `0.07 · P · (1−P)`. So buying a guaranteed-100 contract
   at **99¢ nets +0.93¢** even at 1 contract. My first filter wrongly rounded the fee up to a
   cent and zeroed these out.

---

## 5. Finding #3 — settlement is deterministic, not probabilistic

The key objection: *if you read the settlement source and see the boundary crossed, the outcome
is fixed.* Correct. The "risk" is not meteorological; it can only be (a) reading the wrong
source, (b) a real-time tick that gets QC'd out, or (c) a backtest alignment bug.

**Settlement source = NWS Climatological Report (Daily) = the day's MAX (or MIN) in whole °F.**
The CLI daily max is a *continuous* max (catches peaks between hourly METARs) and rounds up from
the precise reading, so structurally:

> **settlement high ≥ rounded hourly METAR max, always.**

Therefore the two safe lock types only ever get *safer*: a DEAD bucket stays dead, a LOCKED-YES
stays YES. (For lows it's symmetric: settlement low ≤ observed min.)

**Empirical check (`qcheck.py`):** across **147 city-days**, settlement came in *against* the
observed extreme **0 times**; 36% came in *above* (the safe direction), 64% consistent.
⇒ **q ≈ 0.** The penny trades are bankable. The binding constraints are **fill rate and
capital**, not settlement risk. Residual risk = a real-time bad tick later QC'd out (rare for
temperature); mitigated by requiring a **≥1°F safety margin** and logging supporting-ob counts.

---

## 6. Production system

Files in `~/weather-revisit/`:

| File | Role |
|---|---|
| `kalshi_auth.py` | Authenticated Kalshi PROD client (RSA-PSS request signing) using this repo's `.env` |
| `weather_trader.py` | Live trader: poll METAR → find guaranteed locks → buy 1 contract when net > 0 |
| `status_server.py` | Stdlib HTTP dashboard (port 8099) reading `state.json` / `trades.json` |
| `events.jsonl` | Append-only forensic log: every tick, obs, evaluation, order, settlement |
| `state.json` | Current snapshot (rewritten each tick) |
| `trades.json` | Every trade with price, edge, est+actual fee, lock details, settlement P&L |

Research scripts: `lag3.py`, `lag4.py` (backtest), `qcheck.py` (determinism check),
`weather_fair.py` (dead forecast engine), `paper_logger.py` (earlier read-only prototype).

### Decision logic (per market, each ~30s tick)
1. Read real-time METAR → running daily extreme for the market's date.
2. Parse the bucket; determine if realized obs **guarantee** the outcome (`evaluate_lock`).
3. Compute the side we'd own and the buy price (YES@ask, or NO@`100−yes_bid`).
4. **Fire one contract** only if ALL gates pass (else log the skip reason):
   - guaranteed lock with **margin ≥ 1°F** (bad-tick guard)
   - buy price **≤ 99¢** and **net-after-fee > 0**
   - real liquidity (price < 100) and **not already traded** this ticker

### Order mechanics (Kalshi **V2** endpoint)
`POST /portfolio/events/orders`. Price is always the **YES-leg** price in dollars:
`side="bid"` buys YES; `side="ask"` sells YES (= buys NO at `1−price`). `time_in_force="fill_or_kill"`
so we take the guaranteed contract immediately or nothing (never rests). Verified with a real
fill (1 NO @1¢, fee $0.0007).

### Safety
- **1 contract max per ticker, ever** (dedup on filled trades only).
- Default **DRY-RUN**; `--live` required to place real orders.
- ≥1°F margin guard; fill-or-kill (no resting exposure); full audit log.

### Run
```bash
cd ~/weather-revisit
python3 status_server.py            # dashboard → http://localhost:8099
python3 weather_trader.py           # DRY-RUN (logs intentions, places nothing)
python3 weather_trader.py --live    # ARMED: real 1-contract orders
#   options: --interval 30  --margin 1  --maxprice 99  --once
```

### Expected behavior
Long stretches of **zero trades are normal and healthy** — the edge is rare and the market
usually self-corrects within ~1 minute. The bot is designed to sit, watch, and pounce.

---

## 7. Key code

### `weather_trader.py` — lock evaluation (the heart of the edge)
```python
def evaluate_lock(kind, lo, hi, day_obs, is_low, min_margin):
    """Is this bucket GUARANTEED by realized obs? Returns (lock_type, margin, support)."""
    if not day_obs:
        return None, "no_obs", None
    ext = day_obs["ext_min"] if is_low else day_obs["ext_max"]
    fs = [f for _, f in day_obs["temps"]]
    if is_low:   # settlement low <= observed min, always
        if kind == "le" and hi is not None and ext <= hi:
            return "LOCKED_YES", (hi - ext), sum(1 for f in fs if f <= hi)
        if kind in ("rng", "ge") and lo is not None and ext < lo:
            return "DEAD_NO", (lo - ext), sum(1 for f in fs if f < lo)
    else:        # settlement high >= observed max, always
        if kind == "ge" and lo is not None and ext >= lo:
            return "LOCKED_YES", (ext - lo), sum(1 for f in fs if f >= lo)
        if kind in ("rng", "le") and hi is not None and ext > hi:
            return "DEAD_NO", (ext - hi), sum(1 for f in fs if f > hi)
    return None, "not_locked", None
```

### `weather_trader.py` — V2 order placement
```python
def place_order(self, ticker, own_side, yes_leg_cents):
    side = "bid" if own_side == "yes" else "ask"   # bid=buy YES, ask=sell YES(=buy NO)
    body = {"ticker": ticker, "client_order_id": uuid.uuid4().hex, "side": side,
            "count": "1.00", "price": f"{yes_leg_cents/100:.4f}",
            "time_in_force": "fill_or_kill", "self_trade_prevention_type": "taker_at_cross"}
    return self.k.req("POST", "/portfolio/events/orders", json=body)
```

### Fee model (matches real fills exactly)
```python
def fee_cents(price_cents):
    p = price_cents / 100.0
    return 0.07 * p * (1 - p) * 100      # fractional cents; e.g. 99¢ -> 0.07¢
```

Full source lives in the repo files listed in §6.

---

## 8. Honest open items
- **Fill rate at 99¢ is unproven live** — candlestick volume ≠ guaranteed fill; the live run
  measures this.
- **Variance is high** — P&L is concentrated in a few tail days; weeks can be flat.
- **Competition** — this is the most obvious edge; market makers already correct in <1 min, so
  what we capture is the leftover. It will shrink as more bots chase it.
- **Scale** — at 1 contract/ticker the absolute dollars are small; sizing up requires confidence
  in fill rates and the ≥1°F determinism guarantee holding under bad-tick stress.
