# Kalshi Cross-Bucket Arbitrage Scanner

## Overview

`arb_scanner.py` + `arb_server.py` form a second, independent trading system that hunts for **cross-bucket arbitrage** on Kalshi temperature markets — a fundamentally different edge from the settlement-lag strategy in `weather_trader.py`.

The core insight: for any given city and date, Kalshi lists a set of mutually exclusive, exhaustive temperature buckets (e.g. "≤82°", "83–84°", "85–86°", …, "≥91°"). Exactly **one** bucket will settle YES and pay $1; all others settle at $0. The sum of all YES fair values must therefore equal exactly 100¢. When the market mispricies these buckets relative to each other, a risk-free profit exists.

---

## Types of Arbitrage

### BUY_ALL
When the sum of all YES ask prices is **below 100¢**:

```
sum(yes_ask) < 100¢
→ buy YES on every bucket
→ guaranteed 100¢ payout
→ profit = 100 − sum(yes_ask)
```

### SELL_ALL
When the sum of all YES bid prices is **above 100¢**:

```
sum(yes_bid) > 100¢
→ sell YES on every bucket (creates long-NO positions)
→ exactly one pays 100¢, you keep the rest
→ profit = sum(yes_bid) − 100
```

---

## Fee Structure

Kalshi charges a **taker fee** on each filled order:

```
fee_per_contract = 7% × yes_price × (1 − yes_price)
```

At 50¢ this is 1.75¢/contract. At extremes (e.g. 4¢ YES) it falls to 0.27¢. Across 6 legs, total fees typically range from 4–9¢ — often larger than the gross arb.

**Net profit = gross arb − sum of all leg fees.**

A positive gross arb is not enough; only opportunities with **net > 0** are real. The scanner enforces a configurable minimum (`--min-net`, default 5¢) before firing any trade.

### Empirical validation

Denver SELL_ALL trade (Jun 25, 2026):

| Leg | YES price | Fee formula | Actual fee |
|---|---|---|---|
| T83 (≤82°) | 4¢ | 0.07×4×96/100 | 0.27¢ |
| B83.5 (83–84°) | 9¢ | 0.07×9×91/100 | 0.58¢ |
| T90 (91°+) | 14¢ | 0.07×14×86/100 | 0.85¢ |
| B89.5 (89–90°) | 21¢ | 0.07×21×79/100 | 1.17¢ |
| B85.5 (85–86°) | 23¢ | 0.07×23×77/100 | 1.24¢ |
| B87.5 (87–88°) | 32¢ | 0.07×32×68/100 | 1.53¢ |
| **Total** | **103¢ gross** | | **5.64¢ fees → net −2.64¢** |

---

## Execution

For each leg, one **fill-or-kill (FOK)** order is placed at the quoted bid/ask:

- **BUY_ALL**: `side="bid"` at `yes_ask` price
- **SELL_ALL**: `side="ask"` at `yes_bid` price (creates long-NO positions)

If any leg is FOK-missed, the opportunity is **not** marked as traded and retries on the next scan. If all legs fill, the `(series, date_code)` key is added to a session-level `traded` set and will not be re-entered.

### Execution risk

Multi-leg arb is not atomic — there is no simultaneous multi-leg order API. Between the first and last leg fill, market makers can reprice the remaining legs. In practice:

- Thin gross arbs (≤5¢) are dangerous: a single 1¢ adverse move on any leg eliminates the entire profit.
- A market maker who sees 5 of 6 legs swept will often immediately widen the quote on the remaining leg.
- The `--min-net 5` threshold provides a buffer against 1–2¢ of slippage across legs.

---

## Liquidity Filter

A leg is only included if:

- `yes_ask > 0` and `yes_ask < 100` (a real market exists)
- `yes_ask_size > 1` (for BUY_ALL) or `yes_bid_size > 1` (for SELL_ALL)

If **any leg** fails the liquidity check, the entire group is excluded — a partial arb is not an arb.

---

## Temperature Conversion and Rounding

The scanner operates purely on market prices and does not depend on weather data. Settlement correctness (the guarantee that exactly one bucket resolves YES) is enforced by Kalshi's own settlement rules against the NWS CLI report. No METAR or temperature conversion is involved here.

---

## Series Discovery

Rather than a static list, the scanner auto-discovers series on startup by:

1. Fetching all KX series from `/series`
2. Filtering by regex `^KX(HIGH|LOWT|HIGHT|LOW)[A-Z]{2,6}$`
3. Merging with a hardcoded seed list as fallback

The series list is refreshed every 6 hours (~2160 scans at 10s interval). This means new Kalshi temperature series are picked up automatically without code changes. New date contracts within existing series are always discovered on every scan since each scan hits `/markets?series_ticker=X&status=open`.

**Why not use auto-discovery for `weather_trader.py`?** The settlement-lag trader requires three pieces of per-series configuration that cannot be derived from the Kalshi API: the ICAO weather station, the city timezone, and whether the series tracks HIGH or LOW temperature. These must be manually verified against the NWS CLI rules for each market.

---

## Files

| File | Purpose |
|---|---|
| `arb_scanner.py` | Scanner + trader loop |
| `arb_server.py` | Flask dashboard on port 8098 |
| `arb_state.json` | Latest scan snapshot (overwritten each tick) |
| `arb_log.jsonl` | Append-only scan log (one JSON line per scan) |
| `arb_trades.jsonl` | Append-only trade log (one JSON line per executed arb) |

---

## Running

```bash
# Scan only — no trades
python3 arb_scanner.py --dry-run

# Live trading, fire when net profit > 5¢
python3 arb_scanner.py --min-net 5

# Dashboard → http://localhost:8098
python3 arb_server.py --port 8098

# Options
#   --interval N    scan every N seconds (default 10)
#   --min-net N     minimum net-after-fee profit in cents to trade (default 5)
#   --dry-run       log intended trades, place nothing
```

---

## Dashboard

The dashboard at `http://localhost:8098` polls every 5 seconds and shows:

- **KPIs**: mode, scan number, market count, series count, tradeable arbs (net > threshold), trades executed this session
- **Current opportunities**: series, city, arb type, gross profit, fees, net profit, action required, leg breakdown with price×size
- **History heatmap** (last 60 scans):
  - 🟩 Green — net-positive arb found (tradeable)
  - 🟨 Yellow — gross arb exists but net ≤ 0 after fees
  - ⬛ Grey — no arb
- **Log table**: last 50 scans with gross/fee/net breakdown per opportunity

---

## Lessons from Live Testing

1. **Fees dominate thin arbs.** A 3¢ gross arb on a 6-leg trade produces ~5.6¢ in fees — a guaranteed loss. The minimum viable gross arb is roughly `n_legs × 0.9¢` (average fee per leg near 50¢).

2. **Multi-leg execution is not atomic.** The Austin BUY_ALL experiment (Jun 25, 2026): 5 of 6 legs filled at quoted prices; the 6th had no liquidity. On retry, the market maker had repriced from 34¢ to 53¢, turning a 6¢ gross arb into a 14¢ guaranteed loss. After unwinding, total realised loss was −32¢ including bid/ask spread.

3. **Slippage is secondary to fees** for opportunities that do fill. The Denver SELL_ALL (Jun 25, 2026) filled every leg at exactly the quoted bid — zero slippage — but 5.64¢ in fees turned the 3¢ gross arb into a −2.64¢ net loss.

4. **Market makers reprice immediately.** Arb opportunities visible in the scanner rarely survive more than a few scans (yellow/grey pattern in history). When they do persist, it is usually because one or more legs have no liquidity at the quoted size.
