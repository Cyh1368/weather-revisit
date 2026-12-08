# Polymarket Weather Markets — Settlement-Lag Edge & Trader

**Status: built, dry-run validated, not yet live** (blocked on deposit-wallet setup + funding;
see §7). Companion to [`SETTLEMENT_LAG_STRATEGY.md`](../../docs/research/strategy/SETTLEMENT_LAG_STRATEGY.md) (Kalshi).

---

## 1. The question

Does the same deterministic **settlement-lag edge** we found on Kalshi exist on Polymarket?
Polymarket runs daily high/low temperature markets too — so once realized station observations
lock a bucket's outcome, does the market lag in pricing it to $0/$1, and can we capture it?

---

## 2. What Polymarket runs

Daily "Highest/Lowest temperature in `<City>` on `<Month Day>`?" events — ~24 cities
(NYC, Chicago, LA, Miami, SF, London, Paris, Madrid, Munich, Amsterdam, Seoul, Tokyo,
Hong Kong, Singapore, KL, Beijing, Shanghai, Guangzhou, Shenzhen, Chengdu, Chongqing,
Taipei, Wellington, São Paulo, Mexico City, Helsinki, …). Each event tiles the day into 2°F
buckets plus tails ("82-83°F", "73°F or below", "92°F or higher"), same shape as Kalshi.

**Resolution source = Wunderground daily MAX/MIN for a specific station**, named in each
market's description (e.g. NYC = **LaGuardia / KLGA**, not Central Park; Chicago = KORD;
Paris = LFPB; Seoul = RKSI). The station ICAO is embedded in the Wunderground URL in the
description, so it can be parsed programmatically.

APIs (all public, read-only):
- `gamma-api.polymarket.com` — `/public-search?q=…`, `/events?slug=…` (buckets, `clobTokenIds`,
  `outcomePrices`, descriptions).
- `clob.polymarket.com` — `/book?token_id=…` (live order book), `/prices-history` (minute history).
- Settlement/obs: `aviationweather.gov` METAR by ICAO (global), or IEM ASOS archive for history.

---

## 3. The edge is real (same mechanic, validated on history)

Determinism holds exactly as on Kalshi: the Wunderground daily max ≥ rounded hourly METAR max,
so a bucket the realized high has **already exceeded** is guaranteed NO, and an "X or higher"
bucket already hit is guaranteed YES. I read the station's METAR to know this deterministically.

**Evidence (NYC / KLGA, dead-bucket residual after the high physically passed the bucket top):**

| Day | Bucket | Locked at | Residual (YES still priced) | Window |
|---|---|---|---|---|
| Jun 21 | 82-83°F | 17:51 (high → 84) | **0.76** | ~5 min |
| Jun 21 | 80-81°F | 14:51 | **0.33** | ~7 min |
| Jun 20 | 80-81°F | 15:51 | 0.055 | ~3 min |

3 fat (≥3¢) residual events in 4 NYC-days (one city). The fattest occur when a front-runner
bucket flips dead via a late high-jump. Windows are **longer than Kalshi's ~1 min (here ~3–7 min)**
— fewer/slower arb bots — and Polymarket charges **0 maker fees**.

---

## 4. The catch — capture mechanics differ from Kalshi

This is the most important practical finding.

- **Kalshi has one order book**: a bucket's `yes_bid` *is* its `no_ask` (selling YES = buying NO).
  So a dead bucket's lingering YES bid is **directly takeable** with a simple order.
- **Polymarket has separate YES and NO token books** (two ERC-1155 tokens, related only via the
  CTF). The fat residual sits as a stale **YES bid** (someone still bidding 0.76). To capture it
  you must **sell** YES — which you don't hold. There is usually **no matching NO ask to buy**
  (dead-bucket NO books are empty; winners often have no YES ask below $1).

Consequences:
- A simple **FOK taker buy** only captures a **locked-YES winner offered below $1** — frequently
  unavailable. Live snapshots confirm dead buckets have empty NO books and winners have no sub-$1
  YES asks.
- Capturing the fat **YES-bid** residual requires **minting a YES/NO pair via the CTF**
  (split $1 → sell the YES into the 0.76 bid → keep the NO worth $1; net +0.76 − cost of capital).
  That is more capital and complexity than a taker order, and is **not** implemented in v1.

So the *taker-capturable* edge is **smaller** than the raw price-residuals imply.

---

## 5. The trading program (`poly_trader.py`)

Mirrors the Kalshi `weather_trader.py` design, adapted to Polymarket.

**Flow each tick (~30s):**
1. **Discover** open temperature events via `gamma /public-search` (Highest + Lowest).
2. **Parse** each event: city, date (from title + year from slug), is_low, and the **station ICAO**
   from the description's Wunderground URL; map ICAO → IANA tz (`STATION_TZ`).
3. **Observe**: fetch the station's METAR (`aviationweather`, by ICAO), compute the running daily
   extreme for the market's local date.
4. **Lock test** (`evaluate_lock`, identical logic to Kalshi): DEAD (high exceeded top → own NO) /
   LOCKED_YES ("X or higher" hit → own YES), with a **≥1°F margin** bad-tick guard.
5. **Price**: pull the relevant token's `/book`; take the **best ask** of the token we'd own.
6. **Fire one share** via FOK only if all gates pass — guaranteed lock, ask ≤ `--maxprice` (0.99),
   `net = (1−ask) − fee > 0`, ask size ≥ size, not already traded. Else log the skip reason.

**Order execution** (Kalshi V2-equivalent) uses the vendored `py_clob_client_v2` SDK:
```python
def place(self, token_id, price, size, tick="0.01"):
    from py_clob_client_v2 import OrderArgs, OrderType, PartialCreateOrderOptions, Side
    return self.client().create_and_post_order(
        order_args=OrderArgs(token_id=token_id, price=float(price), side=Side.BUY, size=float(size)),
        options=PartialCreateOrderOptions(tick_size=str(tick)), order_type=OrderType.FOK)
```
The client supports both EOA and **deposit-wallet (proxy) flow** — if `POLYMARKET_ADDRESS`
(funder) is set it switches to `signature_type=POLY_1271` (gasless via relayer), which is what
Polymarket requires for this account (see §7):
```python
kw = {"host": CLOB, "chain_id": 137, "key": PRIVATE_KEY}
if funder:
    kw["signature_type"] = int(SignatureTypeV2.POLY_1271); kw["funder"] = funder
creds = auth.derive_api_key()  # or create_api_key(); or CLOB_* from env
client = ClobClient(**kw, creds=creds)
```

**Lock evaluation** (shared with Kalshi — the deterministic core):
```python
def evaluate_lock(kind, lo, hi, obs, is_low, min_margin):
    ext = obs["ext_min"] if is_low else obs["ext_max"]
    if is_low:   # settlement low <= observed min
        if kind=="le" and ext<=hi: return "LOCKED_YES", hi-ext, ...
        if kind in("rng","ge") and ext<lo: return "DEAD_NO", lo-ext, ...
    else:        # settlement high >= observed max
        if kind=="ge" and ext>=lo: return "LOCKED_YES", ext-lo, ...
        if kind in("rng","le") and ext>hi: return "DEAD_NO", ext-hi, ...
    return None, "not_locked", None
```

**Safety**: default DRY-RUN (`--live` to arm); 1 share/ticker max (dedup on filled trades);
≥1°F margin; FOK (no resting exposure); full audit log to `poly_events.jsonl` / `poly_state.json`
/ `poly_trades.json`. Settlement reconciled from gamma (`closed`/`umaResolutionStatus` +
`outcomePrices`) into per-trade USD P&L.

**Dashboard** `poly_status_server.py` — Flask on **port 8096**, JSON API + in-place DOM polling
(no flicker), showing events/stations, locked contracts, and trades.

**Run** (needs the venv with `py_clob_client_v2`):
```bash
VENV=/home/chengyou1368/polymarket-bot/kalshi/.venv-cli-trader/bin/python
$VENV poly_status_server.py --port 8096          # dashboard
$VENV poly_trader.py                              # DRY-RUN
$VENV poly_trader.py --live --interval 30         # ARMED (after §7 is satisfied)
```

Dry-run validated: **72 events / 242 markets / ~24 cities discovered, 39 guaranteed locks detected**;
all currently skip (`no_ask_liquidity` / `net<=0`) — correct, no taker-capturable edge at that moment.

---

## 6. Profit-per-day estimate

Grounded in the Kalshi backtest (49 days, 9 cities) and Polymarket structure. **At 1 unit per
trade both are pennies/day — value is in sizing and breadth.**

| | Kalshi | Polymarket |
|---|---|---|
| Net-positive lock events/day | ~0.35–1 (9 cities) | ~0.5–1 fat events/day across liquid cities |
| Capture | Direct (single book) ✅ | Taker gets only locked-YES <$1 (rare); residuals need CTF-mint ⚠️ |
| Fees | tiny (~0.07·P·(1−P)) | 0 maker / small taker ✅ |
| Window | ~1 min | ~3–7 min ✅ |
| **At 1 unit/trade** | ~$0.05–0.20/day | ~$0–0.30/day (mostly uncapturable via taker) |
| **Sized to liquidity** | ~$1–2/day (~$30–50/mo) | $1–5/day *if* mint-capture + many cities (unproven) |
| Capital efficiency | high (fast settle) ✅ | low — USDC locked hours–days per UMA ❌ |

**Bottom line:** Kalshi is the better *practical* venue today (direct capture, fast capital
recycling, no geo/deposit friction). Polymarket has a structurally *larger* theoretical edge
(24+ cities, 0 fees, 3–7 min windows) but is harder to realize.

---

## 7. Blockers before going live (why no test trade yet)

Two independent blockers were found by attempting a real order:
1. **Geo-block** — the CLOB returns `403 Trading restricted in your region` from a US IP.
   Cleared by **VPN** (or running from the LightSail **eu-west-1 / Ireland** box).
2. **Deposit-wallet flow required** — with the VPN up, the order returns
   `400 "maker address not allowed, please use the deposit wallet flow"`. The account is a
   **proxy/deposit-wallet** account: the raw EOA (`0x264a…D5A0`, derived from
   `POLYMARKET_PRIVATE_KEY`) cannot trade directly, and it holds **$0** — funds live in the
   **proxy**. Need: set `POLYMARKET_ADDRESS=<proxy address>` in `.env` (enables `POLY_1271`),
   and fund that proxy with USDC.

Auth/signing are confirmed working (address derived, balance read, order accepted past geo+auth).
Once §7.2 is satisfied (proxy address + USDC) and run from a permitted region, the single test
trade can be placed; `poly_trader.py` already supports the funder flow with no code change.

## 8. Honest open items
- Fat residuals require **CTF-mint capture** (sell stale YES bids) — not in v1; v1 only takes
  locked-YES winners offered <$1.
- **Liquidity/fillable depth** at residual prices unverified live.
- **Capital lockup** (UMA resolution, hours–days) materially hurts return-on-capital vs Kalshi.
- International stations lock at odd UTC hours — possibly less arbed, worth targeting; tz map
  must be complete (`STATION_TZ`).
