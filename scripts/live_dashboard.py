#!/usr/bin/env python3
"""
Live weather dashboard — port 8099 — MADIS HF-ASOS 5-minute source.

Replaces the old hourly-METAR data path for BOTH collection and display:

  * a background thread polls MADIS HF-ASOS (5-min) every REFRESH_SEC and keeps one
    5-minute temperature series per station (current Local-Standard-Time day);
  * that series is what the charts plot and what the diurnal forecast curve is fit
    to — so the displayed daily high matches the ASOS/CLI value Kalshi settles on
    (no more 64-vs-65);
  * because we re-poll every REFRESH_SEC (< 30 s), the data-freshness age shown
    never exceeds 30 s; a 5-minute obs is "kept" between refreshes and "updated"
    the moment a new 5-minute mark arrives.

Kalshi contracts / bin cutoffs / opportunities still come from the collector's
``data/snapshot.json`` (kept fresh by sync_live.sh); only the temperature/forecast
half is replaced.

Persistence (the "data collection"):
  data/temp5min_<LSTdate>.csv   5-minute series  (ts_utc,icao,temp5_f,day_max5_f,day_min5_f)
"""
import csv, os, json, time, datetime, threading, random, uuid, math, re, queue
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import gzip
from flask import Flask, jsonify, render_template_string, request, Response

import dashboard as dash
import forecast
import forecast_calibration
import temperature_shape
import asos_temp
import fetch_madis
import fetch_metar
import fetch_ensemble
import fetch_nws_cli
import kalshi_auth

app = Flask(__name__)
DATADIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
SNAPSHOT = os.path.join(DATADIR, "snapshot.json")

# Daily-high model selection.  The selected hybrid keeps the bounded harmonic
# extrapolation, but anchors its future *path* to similarity-weighted completed
# station days.  It corrects the immediate-drop failure mode without looking at
# any current/future observations.  The raw harmonic is still archived every
# five minutes as an immutable baseline for prospective comparison.
FORECAST_MODEL = "harmonic-analog-blend"
FORECAST_MODELS = ("harmonic", "harmonic-analog-blend", "harmonic-kalman-bias")
ANALOG_BLEND_WEIGHT = 0.50
# Hybrid replay tuning (28 immutable trade-time snapshots): a half-harmonic,
# half-analog blend and the five most similar completed station days gave the
# best in-sample $1-stake P&L.  The prior-day cap is deliberately explicit so
# the live model and retrospective replay cannot silently diverge.
ANALOG_MAX_PRIOR_DAYS = 5
ANALOG_MIN_PRIOR_DAYS = 3
# New live snapshots and the corresponding daily labels both live in DATADIR.
# The older data/history archive is retained for research and the visualizer.
KALMAN_BIAS_HISTORY_DIR = DATADIR
KALMAN_BIAS_MIN_HISTORY_DAYS = 5
KALMAN_BIAS_MAX_HISTORY_DAYS = 30
KALMAN_BIAS_REFRESH_SEC = 300
# Archive one baseline-harmonic snapshot per station per five-minute interval.
# This is deliberately independent of trade eligibility, orders, and model choice.
FORECAST_SNAPSHOT_INTERVAL_SEC = 5 * 60
FORECAST_SNAPSHOT_QUEUE_SIZE = 4096

STATIONS = sorted(asos_temp.ICAO_TO_LST_OFFSET)
REFRESH_SEC = 20            # MADIS poll cadence (< 30 s -> displayed age < 30 s)
MADIS_HOURS = 2
METAR_REFRESH_SEC = 300     # official hourly-METAR poll cadence (changes ~hourly)
METAR_HOURS = 20            # hourly-METAR look-back (covers the LST day so far)
PRICES_REFRESH_SEC = 60     # live Kalshi market-quote poll cadence (value updates, 1 min)
POSITIONS_REFRESH_SEC = 60  # live Kalshi portfolio-positions poll cadence (1 min)
# ── Automatic position-exit ──────────────────────────────────────────────────────────
# Every AUTO_EXIT_CHECK_SEC, evaluate each live position against the exit rules below and,
# when one fires, liquidate the contract at market with repeated fill-or-kill orders.
# LIVE order placement is ON by default.  Set AUTO_EXIT_ARMED=0 in .env to force dry-run.
AUTO_EXIT_CHECK_SEC = 60          # exit-criteria sweep cadence (1 minute)
AUTO_EXIT_ENABLED = False         # Auto-exit disabled by operator; no liquidation sweeps.
                                  # below; auto-entry is independently controlled by
                                  # AUTO_TRADE_ENABLED.
# Armed = env AUTO_EXIT_ARMED set, OR the per-host marker file data/AUTO_EXIT_ARMED exists.
# The marker is per-host (data/ is local, not in git), so "armed by default" persists across
# restarts on the host that has it WITHOUT arming the other host — running both armed would
# double-submit liquidations.  Evaluated once at startup; restart to change.
AUTO_EXIT_ARM_FILE = os.path.join(DATADIR, "AUTO_EXIT_ARMED")
AUTO_EXIT_ARMED = (os.environ.get("AUTO_EXIT_ARMED", "1").strip().lower() in ("1", "true", "yes", "on")
                   or os.path.exists(AUTO_EXIT_ARM_FILE))
# ── Signal-armed stops (2026-07-07 redesign) ─────────────────────────────────────────
# Model-based signals no longer liquidate directly: grading every model-anxiety exit
# (band/synth/danger/nervous, Jun-23..Jul-06) showed 6 of 11 threw away positions that
# settled winners (coin flip).  The 11-day tick study found the discriminating variable
# is post-signal PRICE action: once the mid moves ≥5¢ against a flagged position the move
# averages +9.6¢ total (38% keep going), while unflagged-by-price scares recover −7.6¢ in
# our favor.  So: the model ARMS a stop (records the held-side exit value as a mark);
# only a subsequent price drop through the stop level — or an observation/price truth —
# actually fires.  Only obs truths (6h-max impossible) and price truths (take-profit,
# data-issue fallback) liquidate directly.  Single arm: the strong (unshifted band ≥ 0.20)
# arm was removed 2026-07-07 — a 38-position replay showed it never led the weak arm
# (the +1°F band ≥ the unshifted band against a lower bar → the weak arm always arms first)
# and P&L was identical with it gone.  We never hold YES, so the removed both-sides arm
# left no coverage gap.
AUTO_EXIT_ARM_WEAK_C = 0.20       # WEAK arm: the +1°F-shifted model band breaches this.
                                  # 2026-07-07 grid backtest (backtest_exit_params.py, 24
                                  # positions Jun30–Jul6): 0.10 armed early on winners and the
                                  # stop fired on noise (+$8.7 vs hold; 0.15 was −$22.9);
                                  # 0.20 was best and leave-one-out robust (+$30.1).
AUTO_EXIT_ARM_OBS_GAP_F = 1.5     # WEAK arm (observation form): day-max has climbed to within
                                  # this °F of the bin bottom — the same predicate as the
                                  # blow-through event study (24% of these continue ≥10¢ adverse)
AUTO_EXIT_STOP_WEAK = 0.05        # stop distance below the weak-arm mark: −5¢ was the best
                                  # salvage/forfeit trade-off in the 192-event study (3–8¢ all
                                  # worked directionally; revisit with more data)
AUTO_EXIT_DECLINE_N = 3           # consecutive non-rising obs required to confirm the decline
AUTO_EXIT_DECLINE_FRESH_S = 45 * 60  # decline only counts if the latest ob is this fresh
AUTO_EXIT_PHYS_LOCK_F = 1.5       # physical lock: once the peak has passed with a confirmed
                                  # decline, a NO whose bin bottom sits ≥ this °F above the
                                  # observed day-max (+MADIS_HW_F) cannot lose — the temperature
                                  # would have to re-rise past its own peak.  Suppress the
                                  # model-based ARMS there: 2026-07-02 the old direct rules
                                  # sold SEA 70-71° NO (day max 65°) and SFO ≥72° NO (day max 70°),
                                  # both settled winners.  Price rules (take-profit) still apply.
AUTO_EXIT_MAX_RISK_DOLLARS = 5.0  # worst-case-loss cap per position: while any stop is armed and
                                  # the AUTO-BOUGHT cost basis (= max loss for a NO) exceeds this,
                                  # trim back under the cap.  2026-07-07: previously gated on "no
                                  # other rule fired", which made it dead code (0 fires ever) —
                                  # LAX-26JUL06 held $14.43 through a blow-through.  Manual
                                  # top-ups are never trimmed (only auto-attributed dollars).
AUTO_EXIT_PRICE_FLOOR = 0.20      # "price < 20% of entry" catastrophic stop — data-issue
                                  # fallback ONLY (2026-07-07: as a normal rule it never fired
                                  # once in 2 weeks; band/synth always preempted it)
AUTO_EXIT_TAKE_PROFIT = 0.96      # take-profit: exit unconditionally when held-side price ≥ this
AUTO_EXIT_MAX_FAK = 40            # safety cap on consecutive FAK orders per liquidation
AUTO_EXIT_FAK_GAP_S = 1.0         # seconds between consecutive FAK orders
# ── Automatic entry (auto-buy): lotto-tail YES leg ─────────────────────────────────────
# 2026-07-07 STRUCTURAL REDESIGN: the model-edge NO leg was DELETED.  An 11-day corrected
# backtest (Jun-26..Jul-06, entries rebuilt from forecasts_+prices_ history) showed it lost
# at EVERY min-edge threshold (−6% ROI at the live 0.30; worse both looser and tighter),
# that trailing stops made it worse (−$168 vs −$78 hold: 259/264 stopped on book noise),
# and that no gate combination (bias shift, distance-from-forecast, market-confidence cap)
# pushed it past breakeven — the mid-priced bins are efficiently priced against us, and the
# losers concentrate in the settlement bin the model systematically under-reads (~1 bin;
# see MADIS/METAR quantization + peak_reached notes).  Replaced with the lotto-tail YES
# ruleset backtested at +$1029/11d (backtest_lowfreq.py, 25 trades, 3 tail winners carry
# it; docs/research/strategy/STRATEGY_REVIEW_2026-07-06.md): cheap convex YES whose WORST-CASE model prob stays
# high.  Every AUTO_BUY_CHECK_SEC, buy $AUTO_BUY_DOLLARS of any qualifying contract.
# Live order placement shares the AUTO_EXIT_ARMED marker (dry-run otherwise).
AUTO_TRADE_ENABLED = True         # Live entry is enabled under the fixed controls below.
AUTO_TRADE_DOLLARS = 1.00         # Fixed stake per contract; never read from UI controls.
AUTO_TRADE_MIN_PROFIT_CENTS = 10  # Do not risk near-full stake for 4–5¢ after-fee upside.
AUTO_TRADE_MIN_ROBUST_GAP_CENTS = 4  # Existing independently-confirmed edge floor.
AUTO_TRADE_MIN_SIDE_PRICE_CENTS = 75  # Oct-24..27 replay: all four losers failed this
                                      # or ensemble direction; all five winners passed
                                      # both (Chicago was the boundary case at 76¢).
# A forecast may be internally coherent while its newest temperature input is old.
# The 2026-11-05 Atlanta loss was evaluated 15m39s after its input cutoff.  Do
# not submit based on a stale cutoff; this is an operational data-quality guard,
# deliberately separate from the model's statistical gates above.
AUTO_TRADE_MAX_OBSERVATION_AGE_SEC = 15 * 60
# Hybrid-era replay retuning: a 2°F absolute high disagreement cap removed the
# two replay losses while retaining the highest replay P&L.  This is an entry
# veto, not a forecast-model change; the raw harmonic and full ensemble remain
# archived for diagnostics.
AUTO_TRADE_MAX_ENSEMBLE_DISTANCE_F = 2.0
AUTO_TRADE_RESEARCH_MIN_ROBUST_GAP_CENTS = 4  # Frozen candidate-ledger comparison floor.
AUTO_TRADE_MAX_PER_LOCATION_EVENT = 1  # Cap correlated exposure to one contract per
                                       # station/event date, including across restarts.
AUTO_TRADE_LEDGER = os.path.join(DATADIR, "auto_trade_decisions.jsonl")
AUTO_TRADE_CANDIDATE_LEDGER = os.path.join(DATADIR, "auto_trade_candidates.jsonl")
# A normalized, self-contained input snapshot for every live auto-trade attempt.
# Keep this separate from the decision ledger: replay snapshots are deliberately
# larger than the operational claim/result records and should not make claim
# recovery depend on parsing model history.
AUTO_TRADE_REPLAY_LEDGER = os.path.join(DATADIR, "auto_trade_replays.jsonl")
AUTO_TRADE_RESEARCH_PROFIT_THRESHOLDS_CENTS = (5, 10, 15)
AUTO_BUY_ENABLED = AUTO_TRADE_ENABLED  # compatibility for older status/config references
# Kalshi changed daily-temperature settlement from NWS to The Weather Company
# effective 2026-08-14.  The observation-floor and forecast rules below were
# researched against NWS settlements ending in July.  Keep both entry paths
# retained for the legacy observation-floor conditioning path; the current auto-trade rule
# below uses the surfaced model/market/ensemble rule instead.
AUTO_BUY_LAST_VALIDATED_DATE = datetime.date(2026, 8, 13)
AUTO_BUY_CHECK_SEC = 60           # entry-criteria sweep cadence (1 minute)
AUTO_BUY_DOLLARS = 1.00           # Retained for historical constants and old reports only.
                                  # $25; $5 at launch → $1 → $0.50 the same day as trial size,
                                  # then back to $1 per user after the ensemble-gate retune
                                  # (docs/research/strategy/STRATEGY_REVIEW_2026-07-07.md: 30% win rate, +$285 even
                                  # minus the top-2 winners).  ~70% of these trades lose the
                                  # full stake by design; the rare tail pays for the leg)
AUTO_BUY_TAIL_PMIN = 0.80         # worst-case model P(YES) over the peak sweep AND the ±1°F
                                  # magnitude shifts must stay ≥ this.  2026-07-07 re-sweep with
                                  # the ensemble-in-bin gate: flat plateau 0.75–0.85 (same
                                  # winners, pnl within $40 of the peak) — 0.80 is the plateau
                                  # middle; the launch 0.85 sat on the plateau edge
AUTO_BUY_TAIL_MAX_PRICE = 0.60    # max YES ask.  2026-07-07 sweep WITH the ensemble gate:
                                  # winners/pnl rise to 0.55–0.60 then go flat to 0.80
                                  # (0.30→0.60: 7→11 winners, +$1416→+$1529, minus-top-2
                                  # +$172→+$285) — the gate qualifies mid-priced bins the
                                  # ensemble supports, not just lottery tails.  0.60 = plateau
                                  # start.  Launch value 0.30 (pure-lottery leg, pre-gate)
AUTO_BUY_TAIL_MIN_EDGE = 0.25     # worst-case P(YES) − ask ≥ this: never pay near fair value.
                                  # Inactive at the 2026-07-07 optimum (flat 0.10–0.40) — kept
                                  # as a guard so a mid-priced ask still needs real model edge
AUTO_TRADE_LOCAL_MIN = (660, 1080)     # active decision window, station-local [11:00, 18:00).
AUTO_BUY_TAIL_LOCAL_MIN = AUTO_TRADE_LOCAL_MIN  # legacy tail-rule compatibility.
                                  # 2026-07-07 window sweep (11d): replaces the launch 18-23 UTC
                                  # gate — a fixed UTC window cut west-coast mornings while the
                                  # winners fill cheaper on the late-morning rise.  Same-day
                                  # re-sweep with the ensemble gate moved the start 11:00→10:00
                                  # (+$1416 vs +$840, minus-top-2 +$172 vs +$138): the gate
                                  # guards the thin-early-obs failure that had pinned the start
                                  # at 11:00.  09:00 adds headline pnl but its minus-top-2
                                  # collapses to +$131 — still not taken.
AUTO_BUY_TAIL_ENS_MARGIN_F = 1.0  # ensemble-in-bin gate (2026-07-07): the ensemble-mean daily
                                  # high (max of the mean curve over the station's local day)
                                  # must sit INSIDE the bought bin by ≥ this many °F (≤ cap−m /
                                  # ≥ floor+m).  Root finding: every backtest loser was the
                                  # model calling the peak while the ensemble said more rise
                                  # was coming — settlement landed on the ensemble every time;
                                  # winners had the ensemble ≥~2°F inside the bin.  Sweep: flat
                                  # 0.5–1.5, degrades at 2.0 (starts killing winners).  Missing
                                  # ensemble = PASS (blocking starved entries in quota gaps:
                                  # 37→5 positions and it dropped the +$846 Seattle tail)
AUTO_BUY_MAG_SWEEP_F = 1          # ±°F magnitude shift evaluated alongside the peak-time sweep.
                                  # A global ±2°F rule disproportionately suppresses one-degree
                                  # buckets. Market confidence + ensemble direction reject the
                                  # Seattle loss while retaining all five available winners.
MARKET_FOLLOW_MIN_EDGE = 0.08     # dashboard/auto-entry: minimum model-vs-market gap
                                  # (model_ps_up/model_ps_down in the payload).  The tail gate
                                  # takes the MIN P(YES) across unshifted/up/down — the model's
                                  # documented failure is magnitude, not just peak time.  Also
                                  # feeds the exit weak-arm (+1°F band).  2→1 set 2026-07-02.
# ── Guaranteed-win auto-buy (observation floor) ───────────────────────────────────────
# Separate, model-free entry path.  Once the day's observed running high has passed ABOVE a
# bin's entire range, the settled high (which can only be ≥ what we've already observed) can
# never land in that bin, so a NO on it is a locked-in win — no forecast, edge, peak-lead,
# dry-weather or synth gate needed (those all guard against the model being wrong; here there
# is no model).  The impossible flag on the model-vs-market rows already encodes this, computed
# from a hard floor = the strongest of {6h synoptic max, hourly-METAR running max, MADIS 5-min
# running max}, each conservatively de-rated by its own measurement band (whole-°C MADIS reads
# ~1 bin low; see _obs_high_floor + MADIS_HW_F/METAR_HW_F).  This automates the manual Dallas
# bumps of 2026-07-03: an observation whose value already exceeds a bin ⇒ that bin's NO is free
# money while the market still prices YES above zero.
AUTO_BUY_GUARANTEED = True         # master switch for the guaranteed-win entry path
AUTO_BUY_GUARANTEED_DOLLARS = 25.0 # $ notional bought per guaranteed bin (larger than the
                                   # model-edge AUTO_BUY_DOLLARS: no model risk to size against).
                                   # 2026-07-07: $15→$25; sizes down to the remaining cash
                                   # balance instead of refusing when the account holds less.
AUTO_BUY_GUARANTEED_MAX_COST = 0.90  # only buy while the NO still fills below this — above it the
                                   # locked-in profit (1−cost) is too thin to bother, and it means
                                   # the market already agrees the bin is dead (per user 2026-07-03)
AUTO_EXIT_LOG = os.path.join(DATADIR, "auto_exit_log.jsonl")
METAR_BACKUP_DIR = os.path.join(DATADIR, "metar_history")
KALSHI_QUOTES_BACKUP_DIR = os.path.join(DATADIR, "kalshi_quotes_history")
NWS_CLI_BACKUP_DIR = os.path.join(DATADIR, "nws_cli_history")
ENSEMBLE_REFRESH_SEC = 10800 # multi-model ensemble poll cadence.  The NWP runs only update
                             # ~every 6h, so polling 3-hourly (19 calls × 8/day ≈ 150) stays
                             # well under Open-Meteo's free daily quota; 30-min polling
                             # (≈900/day) plus restart re-fetches blew the limit (429s).
MADIS_HW_F = 0.9            # MADIS 5-min is whole-°C: ±0.9°F measurement band
# Hourly METAR is NOT the 0.1°C it advertises.  Verified empirically (215 obs across
# 12 stations): every value sits within 0.08°F of a whole °F, while only 12% are whole
# °C — the station reports in WHOLE °F and the API re-expresses it as 0.1°C.  So the
# true resolution is 1°F → ±0.5°F band, not the ±0.09°F we assumed.  Still tighter
# than MADIS's ±0.9°F, but it no longer collapses the daily-high distribution onto a
# single value when a METAR is the running max.
METAR_HW_F = 0.5
FORECAST_START_HOUR = 6      # don't forecast/signal a new day before 6am wall-clock local
PEAK_SEARCH_END_HOUR = 19    # search the daily-high peak out to 7pm local (matches the
                             # peak-time slider's 7pm max, so a late pin is captured;
                             # dry/western stations can peak well after the 4pm default)
DEFAULT_FIT_START_HOUR = 8   # default fit-window start (local): the stable zone — drops the
                             # flat overnight plateau and clears the ~05:30-06:30 dawn-edge
                             # instability (see fit-window start-time study). User can drag earlier.
WX_MAX_AGE_S = 75 * 60       # ignore present-weather older than this (stale rain)
# ── Surfaced-opportunities peak-time sweep ──────────────────────────────────
# A bin is "surfaced" only when its model-vs-Kalshi edge is ROBUST to the assumed
# diurnal peak (the pin is uncertain).  So for every candidate daily-high bin we
# re-pin the peak across SURF_GRID (wall-clock-local minutes) and read the model
# probability at each setting; the surfacing rule (in renderSurfaced) then asks
# what fraction of the swept peaks give a positive (or negative) edge.  Computed
# server-side over the FULL grid once per payload; the dashboard's two sliders —
# the report-time window and the sweep interval — just re-slice this grid client-
# side, so moving them is instant (no server round-trip).
SURF_GRID_LO_MIN = 12 * 60   # 12:00 — widest sweep interval the UI slider can request
SURF_GRID_HI_MIN = 19 * 60   # 19:00
SURF_GRID_STEP_MIN = 30      # sweep granularity (30-min steps -> 15 peak settings)
SURF_GATE_LO_MIN = 10 * 60   # only sweep a station whose local time is within this
SURF_GATE_HI_MIN = 21 * 60   # window (cost bound; superset of the report-time slider)
SURF_N_SIMS = 800            # MC paths per sweep point (lighter than the main 2500)
SURF_GRID = list(range(SURF_GRID_LO_MIN, SURF_GRID_HI_MIN + 1, SURF_GRID_STEP_MIN))

# Per-station DEFAULT diurnal-peak prior, in LOCAL-STANDARD-TIME hours (the pin the
# forecast uses when the user hasn't dragged the peak slider).  Set to each station's
# OBSERVED most-likely peak time (the dry-day argmax of the diurnal curve) — coastal /
# Gulf / tropical stations peak hours earlier (sea breeze, marine layer), interior
# stations later; see docs/research/forecast/peak-timing-report.md.  LST = observed wall-clock peak − 1h (DST);
# wall conversion (default_peak_wall) re-adds the live DST offset.  Values are a prior
# from a short history, meant to be tuned as more days land; anything not listed (or with
# too little / too variable data, e.g. KDCA, KDEN) falls back to DEFAULT_PEAK_LST_H.
DEFAULT_PEAK_LST_H = 15.0
# IMPORTANT: the prior should sit where the daily max is REACHED, not at an early argmax.
# Coastal/Gulf/marine stations genuinely reach their max early then hold or decline (sea
# breeze) — keep them early.  But continental/desert stations (KATL, KPHX) keep CLIMBING
# through the early afternoon; an early pin truncates that climb and makes the model badly
# UNDER-predict the daily high (verified live 2026-06-29: a 12:30 pin gave KPHX 93° while
# it was still rising at 9am toward a Kalshi-implied 103°; KATL 90° vs Kalshi 97°).  For
# those we pin mid-afternoon (≈ the plateau, not the early argmax of one flat-top day).
PEAK_PRIOR_LST_H = {
    # Eastern — coastal early-reachers (hold/decline after) stay early; interior climbs later
    "KMIA": 11.0, "KATL": 14.5, "KPHL": 12.0, "KBOS": 12.5,   # KDCA: no clean day -> default
    # Central
    "KHOU": 11.5, "KMSY": 13.5, "KMDW": 13.5, "KOKC": 13.5,
    "KDFW": 13.5, "KAUS": 14.0, "KMSP": 14.0, "KSAT": 14.5,
    # Mountain — desert peaks mid-to-late afternoon
    "KPHX": 15.0,                                             # KDEN: genuinely late -> default
    # Pacific
    "KLAX": 11.5, "KSFO": 10.5, "KLAS": 14.5, "KSEA": 15.0,
}
PEAK_SLIDER_LO_MIN = 11 * 60   # 11:00 — peak slider's lower bound (wall clock); coastal
PEAK_SLIDER_HI_MIN = 19 * 60   # stations genuinely peak this early (sea breeze / marine)

# Likely window (LOCAL wall-clock minutes) in which the station SETTLES to its daily high
# — i.e. when the contract is effectively decided — from the last ~3 days of observations,
# DRY/normal-weather days only.  A confident RANGE (not a point): bracket of when the max
# is typically reached/held.  Shown as text by each chart.  See docs/research/forecast/peak-timing-report.md;
# tune as more days land.  Wall-clock (current season); stations not listed get no caption.
PEAK_RANGE_WALL = {
    "KMIA": (690, 840),  "KATL": (720, 1020), "KPHL": (780, 960),  "KDCA": (840, 990),
    "KBOS": (600, 1020), "KMDW": (810, 990),  "KMSP": (840, 1020), "KMSY": (810, 960),
    "KDFW": (810, 1050), "KHOU": (690, 990),  "KOKC": (840, 1020), "KSAT": (870, 1020),
    "KAUS": (840, 1020), "KDEN": (900, 1050), "KPHX": (780, 1020), "KLAS": (900, 1050),
    "KLAX": (690, 900),  "KSFO": (660, 810),  "KSEA": (900, 1050),
}


def default_peak_wall(ic, off_s):
    """Per-station default peak as wall-clock minutes-after-midnight (DST-aware), clamped
    to the slider range.  ``off_s`` is the station's current UTC offset in seconds.  Mirror
    of the client's ``defPeakWall`` so the model pin and the slider's default thumb match."""
    prior = PEAK_PRIOR_LST_H.get(ic, DEFAULT_PEAK_LST_H)
    lst_h = asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0)
    wall = round((prior + (off_s / 3600.0 - lst_h)) * 60)
    return max(PEAK_SLIDER_LO_MIN, min(PEAK_SLIDER_HI_MIN, wall))
# Wall-clock (DST-aware) timezone per station, used ONLY for the 6am wake-up gate.
# Day BOUNDARIES still use the LST standard offset (settlement-correct); but the
# "morning ramp has begun" check follows the sun, i.e. real local time — so in summer
# Eastern stations wake at 6am EDT, not 6am EST.  Arizona (KPHX) never observes DST,
# which America/Phoenix handles automatically.
_OFFSET_TO_TZ = {-5: "America/New_York", -6: "America/Chicago",
                 -7: "America/Denver", -8: "America/Los_Angeles"}
ICAO_TO_TZ = {ic: ("America/Phoenix" if ic == "KPHX"
                   else _OFFSET_TO_TZ.get(off, "UTC"))
              for ic, off in asos_temp.ICAO_TO_LST_OFFSET.items()}
# Short symbol for chart x-axis labels, by LST offset (KPHX is Mountain).
_OFFSET_TO_TZLABEL = {-5: "ET", -6: "CT", -7: "MT", -8: "PT"}
ICAO_TO_TZLABEL = {ic: _OFFSET_TO_TZLABEL.get(off, "Z")
                   for ic, off in asos_temp.ICAO_TO_LST_OFFSET.items()}

if FORECAST_MODEL not in FORECAST_MODELS:
    raise ValueError(f"FORECAST_MODEL must be one of {FORECAST_MODELS}, got {FORECAST_MODEL!r}")
KALMAN_BIAS_ARCHIVE = forecast_calibration.KalmanBiasArchive(
    KALMAN_BIAS_HISTORY_DIR, ICAO_TO_TZ, refresh_sec=KALMAN_BIAS_REFRESH_SEC)


def apply_selected_forecast_model(raw_forecast, icao, asof, running_max_f,
                                  analog_path=None, peak_end_epoch=None):
    """Apply the configured live daily-high model without changing the harmonic fit seam."""
    if raw_forecast is None or FORECAST_MODEL == "harmonic":
        return raw_forecast
    if FORECAST_MODEL == "harmonic-analog-blend":
        return temperature_shape.blend_harmonic_with_analog(
            raw_forecast, analog_path, running_max_f,
            peak_end_epoch if peak_end_epoch is not None else raw_forecast["peak_time_epoch"],
            weight=ANALOG_BLEND_WEIGHT)
    estimate = KALMAN_BIAS_ARCHIVE.estimate(
        icao, asof, min_history_days=KALMAN_BIAS_MIN_HISTORY_DAYS,
        max_history_days=KALMAN_BIAS_MAX_HISTORY_DAYS)
    return forecast_calibration.apply_kalman_bias(raw_forecast, estimate, running_max_f)

UTC = datetime.timezone.utc

# Kalshi series we quote: HIGH (model-vs-market + opportunities) and LOW (chart bin
# edges + contracts).  Fetched live so the dashboard no longer depends on the
# collector's synced snapshot.json for prices.
_PRICE_SERIES = ([(s, False) for s in sorted(set(dash.ICAO_TO_SERIES.values()))]
                 + [(s, True) for s in sorted(set(dash.ICAO_TO_LOW_SERIES.values()))])
_MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
           "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}
_KALSHI = None              # lazy Kalshi client (needs .env keys)

# in-memory state, guarded by LOCK
LOCK = threading.Lock()
STATE = {
    "raw": {ic: {} for ic in STATIONS},   # ic -> {minute_epoch: temp_f}  (MADIS 5-min)
    "metar": {ic: {} for ic in STATIONS}, # ic -> {obs_epoch: temp_f}     (official hourly)
    "sixmax": {ic: {} for ic in STATIONS},# ic -> {obs_epoch: six_c}      (6-hour max, 0.1°C)
    "nws_cli": {},                          # CLI location -> date -> parsed NWS report
    "last_nws_cli": None,
    "wx": {},                              # ic -> {wx, precip_in, visib, ts} (present weather)
    "ensemble": {},                        # ic -> ensemble summary (fetch_ensemble.fetch_station)
    "prices": [],                          # live Kalshi price rows (snapshot-shaped)
    "positions": [],                       # live Kalshi portfolio positions (non-zero, raw)
    "balance": None,                       # live Kalshi cash balance (for portfolio snapshots)
    "last_madis": None,                    # epoch of last successful MADIS refresh
    "last_positions": None,                # epoch of last successful positions refresh
    "last_position_check": None,           # epoch of last auto-exit criteria sweep
    "auto_exit_recent": [],                # recent auto-exit actions (for the UI)
    "last_ensemble": None,                 # epoch of last successful ensemble refresh
    "last_metar": None,                    # epoch of last successful METAR refresh
    "last_sixmax": None,                   # epoch of last successful 6h-max refresh
    "last_prices": None,                   # epoch of last successful Kalshi quote refresh
    "errors": [],                          # recent fetch errors
}


# ── cross-check + merge ──────────────────────────────────────────────────────
def _minute(ep):
    return int(ep // 60) * 60


# ── persistence ──────────────────────────────────────────────────────────────
def _iso(ep):
    return datetime.datetime.fromtimestamp(ep, UTC).isoformat()


def persist():
    """Write the 5-min series (with per-LST-date running extremes) for each date."""
    by_date = {}     # date -> list of rows
    with LOCK:
        for ic, slots in STATE["raw"].items():
            pts = [(ts, v) for ts, v in slots.items()]
            ext = asos_temp.daily_extremes(ic, pts)
            for ts in sorted(slots):
                v = slots[ts]
                d = asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ts, UTC))
                ed = ext.get(d, {})
                by_date.setdefault(d, []).append(
                    {"ts_utc": _iso(ts), "icao": ic, "temp5_f": round(v, 2),
                     "day_max5_f": ed.get("max_f_round"), "day_min5_f": ed.get("min_f_round")})
    for d, rows in by_date.items():
        _write(os.path.join(DATADIR, f"temp5min_{d}.csv"),
               ["ts_utc", "icao", "temp5_f", "day_max5_f", "day_min5_f"], rows)


def _write(path, cols, rows):
    rows.sort(key=lambda r: (r["ts_utc"], r["icao"]))
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


FORECAST_SNAPSHOT_FIELDS = (
    "ts_utc", "icao", "event_date", "predicted_high_f", "high_ci95_f",
    "peak_time_utc", "model", "running_max_f", "n_obs", "high_dist_json",
)
_forecast_snapshot_queue = queue.Queue(maxsize=FORECAST_SNAPSHOT_QUEUE_SIZE)
_forecast_snapshot_seen = set()
_forecast_snapshot_seen_lock = threading.Lock()


def make_forecast_snapshot(icao, event_date, asof, raw_forecast, running_max_f, n_obs):
    """Build the baseline-harmonic record used for future calibration.

    ``raw_forecast`` is intentionally captured before the optional Kalman layer:
    future residuals must measure the harmonic model's error, not feed a prior
    correction back into its own training label.
    """
    peak = raw_forecast.get("peak_time_epoch")
    return {
        "ts_utc": asof.astimezone(UTC).isoformat(),
        "icao": icao,
        "event_date": event_date,
        "predicted_high_f": raw_forecast.get("predicted_high"),
        "high_ci95_f": raw_forecast.get("high_ci95"),
        "peak_time_utc": _iso(peak) if isinstance(peak, (int, float)) else "",
        "model": raw_forecast.get("model", "harmonic"),
        "running_max_f": round(running_max_f, 2),
        "n_obs": n_obs,
        "high_dist_json": json.dumps(raw_forecast.get("high_dist") or {},
                                    sort_keys=True, separators=(",", ":")),
    }


def queue_forecast_snapshot(snapshot):
    """Queue a snapshot without delaying a chart, decision, or order path.

    A station can contribute at most one record for each five-minute bucket.
    If the archival worker is unavailable or its bounded queue is full, the
    snapshot is dropped; forecasting and trading continue unchanged.
    """
    try:
        stamp = datetime.datetime.fromisoformat(snapshot["ts_utc"]).timestamp()
        key = (snapshot["event_date"], snapshot["icao"],
               int(stamp // FORECAST_SNAPSHOT_INTERVAL_SEC))
    except (KeyError, TypeError, ValueError):
        return False
    with _forecast_snapshot_seen_lock:
        if key in _forecast_snapshot_seen:
            return False
        try:
            _forecast_snapshot_queue.put_nowait(snapshot)
        except queue.Full:
            return False
        _forecast_snapshot_seen.add(key)
    return True


def write_forecast_snapshot_batch(snapshots, directory=DATADIR):
    """Append already-computed forecasts, grouped by local settlement date."""
    grouped = {}
    for snapshot in snapshots:
        event_date = snapshot.get("event_date")
        if not isinstance(event_date, str):
            continue
        grouped.setdefault(event_date, []).append(snapshot)
    for event_date, rows in grouped.items():
        path = os.path.join(directory, f"forecasts_{event_date}.csv")
        exists = os.path.exists(path) and os.path.getsize(path) > 0
        with open(path, "a", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=FORECAST_SNAPSHOT_FIELDS,
                                    extrasaction="ignore")
            if not exists:
                writer.writeheader()
            writer.writerows(rows)


def forecast_snapshot_writer_loop():
    """Best-effort asynchronous writer; never runs on a trading thread."""
    while True:
        first = _forecast_snapshot_queue.get()
        batch = [first]
        while len(batch) < 256:
            try:
                batch.append(_forecast_snapshot_queue.get_nowait())
            except queue.Empty:
                break
        try:
            write_forecast_snapshot_batch(batch)
        except Exception:
            # Persistence is research-only.  In particular, never surface an
            # archival failure as a trade failure or retry an order because of it.
            pass


def reload_today():
    """On startup, repopulate STATE from today's 5-min series CSVs."""
    now = datetime.datetime.now(UTC)
    dates = {asos_temp.lst_date(ic, now) for ic in STATIONS}
    for d in dates:
        path = os.path.join(DATADIR, f"temp5min_{d}.csv")
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for r in csv.DictReader(f):
                try:
                    ts = _minute(datetime.datetime.fromisoformat(r["ts_utc"]).timestamp())
                    v = float(r["temp5_f"])
                except (ValueError, KeyError):
                    continue
                ic = r["icao"]
                if ic not in STATE["raw"]:
                    continue
                # only keep current-LST-day points for this station
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ts, UTC)) \
                        == asos_temp.lst_date(ic, now):
                    STATE["raw"][ic][ts] = v


# ── background refresher ─────────────────────────────────────────────────────
def _prune_stale(now=None):
    """Drop any point whose LST date is no longer the station's current day.

    ``_ingest``/``refresh_*`` only ever ADD current-day points; without this a
    process running across local midnight would keep yesterday's readings forever,
    so the daily-high fit would span two days and report yesterday's afternoon peak
    as today's high.  Pruning makes the day genuinely renew at local midnight.
    Call under LOCK."""
    now = now or datetime.datetime.now(UTC)
    for key in ("raw", "metar", "sixmax"):
        for ic in STATIONS:
            slots = STATE[key].get(ic)
            if not slots:
                continue
            today = asos_temp.lst_date(ic, now)
            # sixmax reports are dated by their 6h coverage window (see _sixmax_lst_date);
            # raw/metar are dated by the obs epoch itself.
            dt = _sixmax_lst_date if key == "sixmax" else \
                (lambda ic, ep: asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)))
            stale = [ep for ep in slots if dt(ic, ep) != today]
            for ep in stale:
                del slots[ep]


def _ingest(fetched):
    """Merge a {icao: [(epoch,f)]} MADIS fetch into STATE['raw'], keeping only
    current-LST-day points per station."""
    now = datetime.datetime.now(UTC)
    with LOCK:
        for ic in STATIONS:
            today = asos_temp.lst_date(ic, now)
            for ep, f in fetched.get(ic, []):
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) == today:
                    STATE["raw"][ic][_minute(ep)] = f


def _backfill_hours():
    """Hours back to the earliest station's current-LST-midnight (capped), so a
    deep fetch can fill the whole day-so-far rather than just the last MADIS_HOURS."""
    now = datetime.datetime.now(UTC)
    hrs = 0.0
    for ic in STATIONS:
        off = asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0)
        d_lst = datetime.date.fromisoformat(asos_temp.lst_date(ic, now))
        mid = (datetime.datetime.combine(d_lst, datetime.time(0, 0))
               - datetime.timedelta(hours=off)).replace(tzinfo=UTC)
        hrs = max(hrs, (now - mid).total_seconds() / 3600)
    return min(25, int(hrs) + 1)


def refresh_madis(hours_back=MADIS_HOURS):
    """The data source.  The steady poll uses the short MADIS_HOURS window (cheap,
    drives the < 30 s freshness); a larger ``hours_back`` is used once at startup to
    backfill the morning so the 5-min line spans the whole LST day, not just the
    last couple of hours."""
    try:
        mad = fetch_madis.fetch_ticks(STATIONS, hours_back=hours_back)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("madis")] \
                              + [f"madis: {e}"]
        return False
    if not mad:
        return False
    _ingest(mad)
    with LOCK:
        STATE["last_madis"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("madis")]
    persist()
    return True


def refresh_metar():
    """Official hourly METAR — overlaid as hollow dots; polled every few minutes."""
    try:
        obs = fetch_metar.fetch_hourly(STATIONS, hours=METAR_HOURS)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("metar")] \
                              + [f"metar: {e}"]
        return False
    if not obs:
        return False
    now = datetime.datetime.now(UTC)
    with LOCK:
        for ic in STATIONS:
            today = asos_temp.lst_date(ic, now)
            for ep, f in obs.get(ic, []):
                if asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC)) == today:
                    STATE["metar"][ic][ep] = f
        STATE["last_metar"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("metar")]
    # present-weather (rain/snow/TS) for the per-chart precipitation indicator
    try:
        wx = fetch_metar.fetch_wx(STATIONS)
        with LOCK:
            STATE["wx"] = wx
        backup_wx(wx)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("wx")] \
                              + [f"wx: {e}"]
    backup_metar(obs)
    return True


def backup_metar(obs):
    """Append the hourly METAR temperature observations received in one poll."""
    try:
        now = datetime.datetime.now(UTC)
        path = os.path.join(METAR_BACKUP_DIR, f"metar_{now:%Y-%m-%d}.jsonl")
        rows = []
        for ic, points in (obs or {}).items():
            for ep, temp_f in points:
                rows.append({"ts_utc": _iso(ep), "icao": ic,
                             "temp_f": round(float(temp_f), 2),
                             "fetched_at_utc": now.isoformat()})
        if not rows:
            return
        os.makedirs(METAR_BACKUP_DIR, exist_ok=True)
        with open(path, "a") as fh:
            for row in rows:
                fh.write(json.dumps(row, default=str) + "\n")
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("metar backup")] \
                              + [f"metar backup: {e}"]


def persist_sixmax():
    """Append-rewrite the per-LST-date 6-hour-max CSV (one row per obs that carried
    a 1xxxx group).  data/sixmax_<date>.csv  (ts_utc,icao,six_c,six_f)."""
    by_date = {}
    with LOCK:
        snap = {ic: dict(slots) for ic, slots in STATE["sixmax"].items()}
    for ic, slots in snap.items():
        for ep, c in slots.items():
            d = asos_temp.lst_date(ic, datetime.datetime.fromtimestamp(ep, UTC))
            by_date.setdefault(d, []).append(
                {"ts_utc": _iso(ep), "icao": ic, "six_c": round(c, 1),
                 "six_f": fetch_metar.c2f(c)})
    for d, rows in by_date.items():
        _write(os.path.join(DATADIR, f"sixmax_{d}.csv"),
               ["ts_utc", "icao", "six_c", "six_f"], rows)


# A 1xxxx group reports the max over the 6 hours PRECEDING its issuance epoch, so it must
# be dated by the window it covers, not by when it was issued.  The early-morning synoptic
# report (06Z ≈ 2am EDT) covers the prior EVENING — dating it by issuance leaked yesterday's
# high into today's floor, flagging today's real settlement bin "impossible" and firing a
# losing guaranteed-win NO buy (Boston 26JUL04: floor 94 at 8:38am, settled 91-92; PHIL
# 26JUL05: floor 97 at 8:32am).  Count a report toward today's floor only if its whole 6h
# window lies within today (window start = ep − 6h is still today's LST date).
SIXMAX_WINDOW_SEC = 6 * 3600

def _sixmax_lst_date(ic, ep):
    """LST date of a 6h-max report's coverage-window START (ep − 6h), for the today-filter."""
    return asos_temp.lst_date(
        ic, datetime.datetime.fromtimestamp(ep - SIXMAX_WINDOW_SEC, UTC))


def refresh_sixmax():
    """Fetch the METAR 6-hour-max (1xxxx) groups and keep the current-LST-day set
    per station.  These are settlement-grade continuous maxima (0.1°C) reported at
    the synoptic hours; the highest one today is a hard floor on the daily high."""
    try:
        obs = fetch_metar.fetch_6h_max(STATIONS, hours=METAR_HOURS)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("sixmax")] \
                              + [f"sixmax: {e}"]
        return False
    if not obs:
        return False
    now = datetime.datetime.now(UTC)
    with LOCK:
        for ic in STATIONS:
            today = asos_temp.lst_date(ic, now)
            for ep, c in obs.get(ic, []):
                if _sixmax_lst_date(ic, ep) == today:
                    STATE["sixmax"][ic][ep] = c
        STATE["last_sixmax"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("sixmax")]
    persist_sixmax()
    return True


def reload_sixmax_today():
    """On startup, repopulate today's 6h-max from sixmax_<date>.csv."""
    now = datetime.datetime.now(UTC)
    for d in {asos_temp.lst_date(ic, now) for ic in STATIONS}:
        path = os.path.join(DATADIR, f"sixmax_{d}.csv")
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for r in csv.DictReader(f):
                ic = r.get("icao")
                if ic not in STATE["sixmax"]:
                    continue
                try:
                    ep = datetime.datetime.fromisoformat(r["ts_utc"]).timestamp()
                    c = float(r["six_c"])
                except (ValueError, KeyError, TypeError):
                    continue
                if _sixmax_lst_date(ic, ep) == asos_temp.lst_date(ic, now):
                    STATE["sixmax"][ic][ep] = c


def _dc(val, mult=100):
    """Kalshi dollar field -> cents number (matches collector's price schema)."""
    try:
        return round(float(val) * mult, 2)
    except (TypeError, ValueError):
        return ""


def _event_date(ticker):
    code = ticker.split("-")[1]                       # e.g. "26JUN27"
    return datetime.date(2000 + int(code[:2]), _MONTHS[code[2:5]], int(code[5:]))


def _current_event_dates(now):
    """Return event dates that are today for at least one configured station."""
    return {datetime.date.fromisoformat(asos_temp.lst_date(ic, now)) for ic in STATIONS}


def _market_settlement_rule(market):
    """Extract only explicit source and climate ID from Kalshi's event rule text."""
    rule = market.get("rules_primary") or ""
    source = ("The Weather Company" if "weather company" in rule.lower()
              else "NWS" if "national weather service" in rule.lower() else "unverified")
    match = re.search(r"\bCLI[A-Z0-9]{3,4}\b", rule)
    return source, (match.group(0) if match else None)


def _price_rows_for(series, is_low, ts_str):
    """Fetch one series' open markets and map them to snapshot-shaped price rows.  Isolated
    and self-retrying: a single series' timeout/error returns [] instead of propagating, so
    one slow series can't blank the whole price refresh (which would wipe every model sweep)."""
    resp = None
    for attempt in (1, 2):
        try:
            resp = _KALSHI.req("GET", "/markets",
                               params={"series_ticker": series, "status": "open", "limit": 40},
                               timeout=12)
            break
        except Exception:
            if attempt == 2:
                return []
            time.sleep(0.3)
    rows = []
    for m in resp.get("markets", []):
        ticker = m.get("ticker")
        if not ticker:
            continue
        try:
            ev = str(_event_date(ticker))
        except Exception:
            ev = ""
        cap, fl = m.get("cap_strike"), m.get("floor_strike")
        source, climate_id = _market_settlement_rule(m)
        rows.append({
            "ts_utc": ts_str, "ticker": ticker, "series": series,
            "event_date": ev,
            "event_ticker": m.get("event_ticker") or ticker.rsplit("-", 1)[0],
            "settlement_source": source, "climate_id": climate_id,
            "subtitle": m.get("yes_sub_title") or m.get("subtitle") or "",
            "cap_strike": cap if cap is not None else "",
            "floor_strike": fl if fl is not None else "",
            "is_low": int(is_low),
            "yes_bid_c": _dc(m.get("yes_bid_dollars")), "yes_ask_c": _dc(m.get("yes_ask_dollars")),
            "no_bid_c": _dc(m.get("no_bid_dollars")),   "no_ask_c": _dc(m.get("no_ask_dollars")),
            "last_price_c": _dc(m.get("last_price_dollars")),
            "volume_fp": m.get("volume") if m.get("volume") is not None else "",
            "open_interest_fp": m.get("open_interest") if m.get("open_interest") is not None else "",
            "status": m.get("status", ""), "result": m.get("result", ""),
        })
    return rows


def refresh_prices():
    """Live Kalshi quotes for all displayed series — replaces the stale snapshot."""
    global _KALSHI
    try:
        if _KALSHI is None:
            _KALSHI = kalshi_auth.Kalshi()
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("prices")] \
                              + [f"prices: auth {e}"]
        return False
    ts_str = datetime.datetime.now(UTC).isoformat()
    rows = []
    n_ok = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        for part in ex.map(lambda sl: _price_rows_for(sl[0], sl[1], ts_str), _PRICE_SERIES):
            if part:
                n_ok += 1
                rows.extend(part)
    if not rows:                                  # total failure -> keep last good prices
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("prices")] \
                              + ["prices: all series timed out; keeping last quotes"]
        return False
    n_fail = len(_PRICE_SERIES) - n_ok
    with LOCK:
        if n_fail:
            # MERGE: retain last-good rows for the series that failed this round (their tickers
            # aren't in `rows`), so a flapping series doesn't blink out of the sweeps.
            fresh_series = {r["series"] for r in rows}
            kept = [r for r in STATE["prices"] if r.get("series") not in fresh_series]
            STATE["prices"] = kept + rows
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("prices")] \
                              + [f"prices: {n_fail}/{len(_PRICE_SERIES)} series timed out (using last quotes for those)"]
        else:
            STATE["prices"] = rows
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("prices")]
        STATE["last_prices"] = time.time()
    backup_kalshi_quotes(rows, ts_str)
    return True


def backup_kalshi_quotes(rows, captured_at_utc):
    """Append the complete live quote surface used by the dashboard and replayer."""
    try:
        if not rows:
            return
        dt = datetime.datetime.fromisoformat(captured_at_utc.replace("Z", "+00:00"))
        path = os.path.join(KALSHI_QUOTES_BACKUP_DIR, f"quotes_{dt:%Y-%m-%d}.jsonl")
        os.makedirs(KALSHI_QUOTES_BACKUP_DIR, exist_ok=True)
        with open(path, "a") as fh:
            fh.write(json.dumps({"captured_at_utc": captured_at_utc,
                                 "quotes": rows}, default=str) + "\n")
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("quotes backup")] \
                              + [f"quotes backup: {e}"]


def refresh_nws_cli():
    """Fetch recent NWS CLI highs for climate IDs named in current Kalshi rules.

    These reports are a comparison source, never an automatic-trading lock or a
    substitute for the Weather Company's final published value.
    """
    with LOCK:
        codes = sorted({p.get("climate_id") for p in STATE["prices"]
                        if p.get("settlement_source") == "The Weather Company"
                        and p.get("climate_id")})
    if not codes:
        return False
    fresh, failures = {}, []
    fetched_at = time.time()
    for code in codes:
        try:
            fresh[code] = {date: {**row, "fetched_at": fetched_at}
                           for date, row in fetch_nws_cli.fetch_recent(
                               code, max_products=6).items()}
        except Exception as e:
            failures.append(f"{code}: {e}")
    with LOCK:
        cutoff = (datetime.datetime.now(UTC).date() - datetime.timedelta(days=7)).isoformat()
        for code, reports in fresh.items():
            merged = {**STATE["nws_cli"].get(code, {}), **reports}
            STATE["nws_cli"][code] = {date: row for date, row in merged.items()
                                      if date >= cutoff}
        if fresh:
            STATE["last_nws_cli"] = fetched_at
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("nws_cli")]
        if failures:
            STATE["errors"].append(f"nws_cli: {len(failures)}/{len(codes)} locations failed")
    backup_nws_cli(fresh)
    return bool(fresh)


def backup_nws_cli(reports):
    """Append newly fetched NWS CLI reports for later settlement comparison."""
    try:
        if not reports:
            return
        now = datetime.datetime.now(UTC)
        path = os.path.join(NWS_CLI_BACKUP_DIR, f"nws_cli_{now:%Y-%m-%d}.jsonl")
        os.makedirs(NWS_CLI_BACKUP_DIR, exist_ok=True)
        with open(path, "a") as fh:
            fh.write(json.dumps({"fetched_at_utc": now.isoformat(),
                                 "reports": reports}, default=str) + "\n")
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("nws_cli backup")] \
                              + [f"nws_cli backup: {e}"]


def refresh_positions():
    """Live Kalshi portfolio positions (your actual open contracts).  Keeps only non-zero
    market positions; each row carries the signed contract count (``position_fp``), the
    current cost basis (``market_exposure_dollars``), the cumulative traded value and the
    realized P/L.  Enrichment (city, bin, market value, payout) happens in build_payload
    where the model-vs-market tables are available."""
    global _KALSHI
    try:
        if _KALSHI is None:
            _KALSHI = kalshi_auth.Kalshi()
        res = _KALSHI.req("GET", "/portfolio/positions", params={"limit": 500})
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("positions")] \
                              + [f"positions: {e}"]
        return False
    rows = []
    for p in res.get("market_positions", []):
        try:
            fp = float(p.get("position_fp") or 0)
        except (TypeError, ValueError):
            fp = 0.0
        if fp == 0:
            continue
        rows.append({
            "ticker": p.get("ticker", ""),
            "fp": fp,
            "exposure": float(p.get("market_exposure_dollars") or 0),
            "traded": float(p.get("total_traded_dollars") or 0),
            "realized_pnl": float(p.get("realized_pnl_dollars") or 0),
            "fees": float(p.get("fees_paid_dollars") or 0),
        })
    try:                                          # cash balance for the portfolio snapshot
        balance = _KALSHI.req("GET", "/portfolio/balance")
    except Exception:
        balance = None
    with LOCK:
        STATE["positions"] = rows
        STATE["balance"] = balance
        STATE["last_positions"] = time.time()
        STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("positions")]
    backup_portfolio(rows, balance)
    return True


# Append-only archive of the Kalshi portfolio: a new line whenever the positions change
# AND at least hourly otherwise.  Daily JSONL files under data/portfolio_history/.
PORTFOLIO_BACKUP_DIR = os.path.join(DATADIR, "portfolio_history")
PORTFOLIO_BACKUP_SEC = 3600          # force a snapshot at least this often even with no change
_last_portfolio_sig = None
_last_portfolio_archive = 0.0


def backup_portfolio(rows, balance):
    """Append a portfolio snapshot (positions + cash balance) when the positions changed
    since the last archived line, or when at least PORTFOLIO_BACKUP_SEC has elapsed."""
    global _last_portfolio_sig, _last_portfolio_archive
    try:
        sig = json.dumps([[r["ticker"], r["fp"], round(r["exposure"], 4),
                           round(r["realized_pnl"], 4)]
                          for r in sorted(rows, key=lambda x: x["ticker"])], default=str)
        nowt = time.time()
        changed = sig != _last_portfolio_sig
        due = (nowt - _last_portfolio_archive) >= PORTFOLIO_BACKUP_SEC
        if not (changed or due):
            return
        os.makedirs(PORTFOLIO_BACKUP_DIR, exist_ok=True)
        dt = datetime.datetime.now(UTC)
        path = os.path.join(PORTFOLIO_BACKUP_DIR, f"portfolio_{dt:%Y-%m-%d}.jsonl")
        with open(path, "a") as fh:
            fh.write(json.dumps({"ts_utc": dt.isoformat(),
                                 "reason": "change" if changed else "hourly",
                                 "balance": balance, "positions": rows}, default=str) + "\n")
        _last_portfolio_sig = sig
        _last_portfolio_archive = nowt
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("portfolio backup")] \
                              + [f"portfolio backup: {e}"]


# ── Automatic position exit engine ──────────────────────────────────────────────────
def _auto_exit_log(rec):
    """Append one auto-exit event to the JSONL log and keep a short tail in STATE."""
    rec = dict(rec)
    rec.setdefault("ts_utc", datetime.datetime.now(UTC).isoformat())
    rec["armed"] = AUTO_EXIT_ARMED
    try:
        with open(AUTO_EXIT_LOG, "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        pass
    with LOCK:
        STATE["auto_exit_recent"] = (STATE["auto_exit_recent"] + [rec])[-30:]


_AUTO_TRADE_LEDGER_LOCK = threading.Lock()


def _auto_trade_log(rec):
    """Append a complete auto-trade decision or order event to the local ledger."""
    rec = dict(rec)
    rec.setdefault("ts_utc", datetime.datetime.now(UTC).isoformat())
    rec.setdefault("rule", "surface-v3")
    rec.setdefault("min_robust_gap_cents", AUTO_TRADE_MIN_ROBUST_GAP_CENTS)
    rec.setdefault("min_profit_cents", AUTO_TRADE_MIN_PROFIT_CENTS)
    rec.setdefault("min_side_price_cents", AUTO_TRADE_MIN_SIDE_PRICE_CENTS)
    try:
        with _AUTO_TRADE_LEDGER_LOCK:
            with open(AUTO_TRADE_LEDGER, "a") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
        return True
    except Exception:
        return False


def _auto_trade_candidate_log(rec):
    """Append one otherwise-qualified candidate snapshot for threshold research."""
    rec = dict(rec)
    rec.setdefault("ts_utc", datetime.datetime.now(UTC).isoformat())
    rec.setdefault("rule", "surface-v3")
    rec.setdefault("candidate_ledger_version", 1)
    try:
        with _AUTO_TRADE_LEDGER_LOCK:
            with open(AUTO_TRADE_CANDIDATE_LEDGER, "a") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
        return True
    except Exception:
        return False


def _auto_trade_replay_log(rec):
    """Append one complete, immutable input snapshot for a live auto-trade attempt."""
    rec = dict(rec)
    rec.setdefault("ts_utc", datetime.datetime.now(UTC).isoformat())
    rec.setdefault("event", "auto_trade_replay_snapshot")
    rec.setdefault("replay_schema_version", 2)
    try:
        with _AUTO_TRADE_LEDGER_LOCK:
            with open(AUTO_TRADE_REPLAY_LEDGER, "a") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
        return True
    except Exception:
        return False


def _replay_points(slots, value_key):
    """Convert an epoch -> value map into stable, JSON-friendly replay points."""
    return [{"ts_utc": _iso(ts), "epoch": ts, value_key: value}
            for ts, value in sorted((slots or {}).items())]


def _auto_trade_replay_snapshot(payload, candidate, replay_id, captured_at=None):
    """Build the as-of input set needed to replay an auto-trade decision.

    This intentionally copies all bins in the station's event, not only the bin
    selected by the strategy.  It also captures the raw station-day observation
    streams and the unabridged ensemble object, whose curve/member fields are not
    exposed in the compact dashboard payload.
    """
    captured_at = captured_at or datetime.datetime.now(UTC)
    captured_ts = captured_at.timestamp()
    icao = candidate.get("icao")
    event_date = candidate.get("event_date")
    series = dash.ICAO_TO_SERIES.get(icao)
    with LOCK:
        raw = dict(STATE["raw"].get(icao) or {})
        metar = dict(STATE["metar"].get(icao) or {})
        sixmax = dict(STATE["sixmax"].get(icao) or {})
        wx = STATE["wx"].get(icao)
        ensemble_raw = STATE["ensemble"].get(icao)
        prices = [dict(p) for p in STATE["prices"]
                  if p.get("series") == series and p.get("event_date") == event_date]
        source_times = {
            "last_madis": STATE.get("last_madis"),
            "last_metar": STATE.get("last_metar"),
            "last_sixmax": STATE.get("last_sixmax"),
            "last_ensemble": STATE.get("last_ensemble"),
            "last_prices": STATE.get("last_prices"),
        }

    def age(ts):
        return round(captured_ts - ts, 3) if isinstance(ts, (int, float)) else None

    quote_surface = []
    for price in sorted(prices, key=lambda p: p.get("ticker", "")):
        quote_ts = price.get("ts_utc")
        quote = {k: v for k, v in price.items() if k not in ("ts_utc",)}
        quote["quote_ts_utc"] = quote_ts
        try:
            quote["quote_age_sec"] = round(
                captured_ts - datetime.datetime.fromisoformat(
                    str(quote_ts).replace("Z", "+00:00")).timestamp(), 3)
        except (TypeError, ValueError):
            quote["quote_age_sec"] = None
        quote_surface.append(quote)

    model_markets = [g for g in payload.get("model_markets", [])
                     if g.get("icao") == icao]
    surfaced = [b for b in payload.get("surfaced_sweep", [])
                if b.get("icao") == icao]
    forecasts = [f for f in payload.get("forecasts", [])
                 if f.get("icao") == icao]
    ensemble_summary = [e for e in payload.get("ensemble", [])
                        if e.get("icao") == icao]
    weather = (payload.get("weather") or {}).get(icao)
    settlement = [s for s in payload.get("settlement_sources", [])
                  if s.get("icao") == icao]

    return {
        "event": "auto_trade_replay_snapshot",
        "replay_schema_version": 2,
        "replay_id": replay_id,
        "captured_at_utc": captured_at.isoformat(),
        "decision_as_of": {
            "ticker": candidate.get("ticker"), "side": candidate.get("side"),
            "event_date": event_date, "icao": icao,
            "local_date": event_date, "series": series,
            "forecast_cutoff_epoch": candidate.get("forecast_cutoff_epoch"),
            "forecast_cutoff_utc": candidate.get("forecast_cutoff_utc"),
            "forecast_input_age_sec": candidate.get("forecast_input_age_sec"),
            "forecast_input_fresh": candidate.get("forecast_input_fresh"),
            "candidate": candidate,
            "source_refresh_epochs": source_times,
            "source_ages_sec": {k: age(v) for k, v in source_times.items()},
        },
        "observations": {
            "madis_5min_f": _replay_points(raw, "temp_f"),
            "metar_hourly_f": _replay_points(metar, "temp_f"),
            "six_hour_max_c": _replay_points(sixmax, "six_c"),
            "present_weather": wx,
        },
        "model": {
            "surf_grid": payload.get("surf_grid", []),
            "forecast_summary": forecasts,
            "forecast_at_trade": (payload.get("forecast_detail") or {}).get(icao),
            "stored_harmonic_at_trade": (payload.get("forecast_raw_detail") or {}).get(icao),
            "model_markets_all_bins": model_markets,
            "surfaced_sweep_all_bins": surfaced,
            "ensemble_summary": ensemble_summary,
            "ensemble_raw": ensemble_raw,
            "ensemble_uncertainty_band": (ensemble_raw or {}).get("band"),
            "weather_snapshot": weather,
            "settlement_source": settlement,
        },
        "market": {
            "quote_surface_all_bins": quote_surface,
            "quote_count": len(quote_surface),
            "quote_archive_file": os.path.join(
                KALSHI_QUOTES_BACKUP_DIR,
                f"quotes_{captured_at:%Y-%m-%d}.jsonl"),
            "quote_archive_captured_at_utc": source_times.get("last_prices"),
            "selected_ticker": candidate.get("ticker"),
        },
    }


def _auto_trade_claims():
    """Return tickers with an unresolved or filled live auto-trade attempt.

    A pre-request claim protects an uncertain exchange request across a restart.  A
    completed response that explicitly reports zero fills, however, is not an exposure
    and must not suppress a later, still-qualified opportunity.
    """
    claims = set()
    filled = set()
    try:
        with _AUTO_TRADE_LEDGER_LOCK:
            with open(AUTO_TRADE_LEDGER) as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    ticker = rec.get("ticker")
                    if not ticker:
                        continue
                    if rec.get("event") == "auto_trade_claim":
                        claims.add(ticker)
                    elif rec.get("event") == "auto_trade_result":
                        result = rec.get("result")
                        if not isinstance(result, dict):
                            continue  # exception/unknown result remains blocked
                        spent = result.get("spent_dollars") or 0
                        fills = result.get("fills") or []
                        if spent > 0 or fills:
                            filled.add(ticker)
                            claims.add(ticker)
                        elif result.get("ok") is True and ticker not in filled:
                            # An explicit, successful no-fill response is safe to retry.
                            claims.discard(ticker)
    except FileNotFoundError:
        pass
    except OSError:
        pass
    return claims


def _auto_trade_claimed_location_events():
    """Return locations with an unresolved or filled live auto-trade attempt."""
    active_tickers = _auto_trade_claims()
    claims = set()
    try:
        with _AUTO_TRADE_LEDGER_LOCK:
            with open(AUTO_TRADE_LEDGER) as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if (rec.get("event") == "auto_trade_claim"
                            and rec.get("ticker") in active_tickers and rec.get("icao")
                            and rec.get("event_date")):
                        claims.add((rec["icao"], rec["event_date"]))
    except (FileNotFoundError, OSError):
        pass
    return claims


def _exit_sweep_window(ens_entry):
    """Per-station default peak-sweep window (wall minutes), mirroring the dashboard's
    swDefault: ensemble peak ± its own peak-time sd (floored 30 / capped 120 min), clamped
    to the server sweep grid [SURF_GRID_LO_MIN, SURF_GRID_HI_MIN].  1–5pm before ensemble."""
    p = (ens_entry or {}).get("peak_wall_min")
    if p is None:
        return (780, 1020)
    sd = (ens_entry or {}).get("peak_sd_min")
    hw = 60 if sd is None else max(30, min(120, round(sd)))
    lo = max(SURF_GRID_LO_MIN, min(SURF_GRID_HI_MIN, p - hw))
    hi = max(SURF_GRID_LO_MIN, min(SURF_GRID_HI_MIN, p + hw))
    return (min(lo, hi), max(lo, hi))


def _ens_day_high(ens_entry, icao, now_ts=None):
    """Ensemble-mean daily high for the station's CURRENT local calendar day: max of the
    ensemble mean curve over local hours 06–23.  This is the exact statistic the
    2026-07-07 ensemble-in-bin gate was backtested on (max-of-mean-curve, NOT
    peak_temp_mean which is the mean of member maxima and runs ~1°F hotter).
    Returns None when the entry/curve is missing — callers treat that as gate-pass."""
    curve = (ens_entry or {}).get("curve")
    if not curve:
        return None
    if now_ts is None:
        now_ts = time.time()
    off_s = asos_temp.ICAO_TO_LST_OFFSET.get(icao, 0) * 3600
    today = datetime.datetime.fromtimestamp(now_ts + off_s, UTC).strftime("%Y-%m-%d")
    vals = []
    for t, v in curve:
        lt = datetime.datetime.fromtimestamp(t + off_s, UTC)
        if lt.strftime("%Y-%m-%d") == today and 6 <= lt.hour <= 23:
            vals.append(v)
    return max(vals) if vals else None


def _bin_bounds(floor, cap):
    """Continuous raw-temp membership edges (lo, hi) for a Kalshi HIGH bin, accounting for
    round-half-up settlement and the open-bin cap-1/floor+1 semantics (matches dash.yes_prob):
      * both strikes -> [floor-0.5, cap+0.5)      * cap only ("≤cap-1") -> (-inf, cap-0.5)
      * floor only ("≥floor+1") -> [floor+0.5, +inf)."""
    lo, hi = float("-inf"), float("inf")
    if floor is not None and cap is not None:
        lo, hi = floor - 0.5, cap + 0.5
    elif cap is not None:
        hi = cap - 0.5
    elif floor is not None:
        lo = floor + 0.5
    return lo, hi


def _synth_high(pred, obs_max):
    """Highest plausible true daily high: max(model prediction, observed MADIS max + its ±band).
    The official high can exceed our hourly/5-min-sampled data by ~1°F; MADIS_HW_F covers the
    5-min measurement band.  Returns None if neither input is available."""
    cands = []
    if isinstance(pred, (int, float)):
        cands.append(float(pred))
    if isinstance(obs_max, (int, float)):
        cands.append(float(obs_max) + MADIS_HW_F)
    return max(cands) if cands else None


def _obs_high_floor(madis_max, metar_max, six_f):
    """Hard LOWER bound (whole °F) on the settled daily high that the raw observations
    already GUARANTEE — the day has demonstrably reached these temperatures, so the high
    cannot settle below them.  This is the mirror of _synth_high (its highest-plausible
    upper bound): here we want the highest floor we can be certain of, to rule bins out.

    Kalshi settles round-half-up on the NWS continuous high.  A confirmed reading of m from
    a source with half-width band hw guarantees the true continuous temperature reached at
    least m − hw, hence the settled high ≥ round-half-up(m − hw) = floor(m − hw + 0.5):
      • MADIS 5-min is whole-°C (±MADIS_HW_F ≈ 0.5°C) and reads ~1 bin LOW — de-rate by the
        band before flooring so a 30°C≈86°F reading (true 85.1-86.9°F) floors to 85, not 86.
      • hourly METAR is genuinely whole-°F (±METAR_HW_F) — round to the reported whole °F,
        which is itself the guaranteed floor (true ≥ m−0.5 ⇒ settled ≥ round-half-up(m)).
      • the 6h synoptic max is the official confirmed max — used directly (existing behaviour).
    Returns the strongest (max) floor across whichever sources reported, or None.  NB: a
    single spurious high MADIS reading would set a too-high floor; the band de-rate is the
    only cushion, so the guaranteed-buy path leans on the freshness gate in auto_buy_check."""
    cands = []
    if isinstance(madis_max, (int, float)):
        cands.append(math.floor(madis_max - MADIS_HW_F + 0.5))
    if isinstance(metar_max, (int, float)):
        cands.append(round(metar_max))
    if isinstance(six_f, (int, float)):
        cands.append(six_f)
    return max(cands) if cands else None


def evaluate_position_exits(payload):
    """Return [{position, reasons[]}] for every held position that meets an exit rule.

    2026-07-07 redesign: the model may only ARM; observations and price FIRE.
    (Grading the old direct model exits: 6 of 11 threw away settled winners.)

    DIRECT exits (fire on their own):
      X1. 6h-max invalidates the bin (observation truth — the settled high can't
          land in it),
      X2. take-profit: current price ≥ AUTO_EXIT_TAKE_PROFIT (unconditional).
    ARM (record the current held-side exit value as the mark, then fire only when
    the exit value drops through mark − stop):
      WEAK arm  — +1°F-shifted band ≥ AUTO_EXIT_ARM_WEAK_C, or the observed day-max
                  within AUTO_EXIT_ARM_OBS_GAP_F of the bin bottom.
                  Stop: mark − AUTO_EXIT_STOP_WEAK.  This is the only model arm (the
                  old strong band-c arm was removed 2026-07-07 as redundant — it never
                  led the weak arm on a 38-position replay).
      Marks are per-ticker (_EXIT_ARMS), reset when the
      position is gone.  A stop fire is IMMEDIATE (no debounce — the price move IS
      the confirmation).
    X5. risk-cap trim (IMMEDIATE): any arm active and the auto-bought cost basis
        (= max loss for a NO) > AUTO_EXIT_MAX_RISK_DOLLARS — partially liquidate the
        auto-attributed excess back under the cap (trim_keep = contracts to keep).
        Manually-added dollars are never trimmed.
    A physically-locked position (post-peak, declining, bin unreachably above the day
    max) suppresses ARMING; direct price/obs rules still apply.
    YES positions (the 2026-07-07 lotto-tail leg) are hold-to-settlement: all arms are
    NO-scoped, so only the direct rules (take-profit; 6h-max, which for a YES can only
    fire after the bin is already objectively dead) ever touch them.
    Prices are compared on the held side; entry = cost basis / qty (weighted-avg buy)."""
    sweep = payload.get("surfaced_sweep", [])
    grid = payload.get("surf_grid", [])
    ens_by = {e["icao"]: e for e in payload.get("ensemble", [])}
    sweep_by = {(b["icao"], b["floor"], b["cap"]): b for b in sweep}
    impossible_by_ticker = {}
    for g in payload.get("model_markets", []):
        for row in g.get("rows", []):
            if row.get("ticker"):
                impossible_by_ticker[row["ticker"]] = bool(row.get("impossible"))
    out = []
    for p in payload.get("positions", []):
        reasons = []
        side = p.get("side")
        qty = p.get("qty") or 0
        cost = p.get("cost") or 0
        entry = (cost / qty) if qty else None          # held-side entry price (0..1)
        cur = p.get("side_price")                      # current held-side price (0..1)
        # 1) model-sweep band breach over the default window.  REQUIRES an ensemble entry
        # for the station so the window matches what the dashboard shows — without it the
        # window falls back to a wider default that can catch a high-model_p peak-time tail
        # and wrongly fire (the model_p of an out-of-the-money bin swings 0%→90% across
        # extreme peak pins).  No ensemble for the station -> skip this rule, not exit.
        b = sweep_by.get((p.get("icao"), p.get("floor"), p.get("cap")))
        ens_entry = ens_by.get(p.get("icao"))
        lo_edge, hi_edge = _bin_bounds(p.get("floor"), p.get("cap"))
        past_peak = (ens_entry is not None and b is not None
                     and b.get("local_min") is not None
                     and ens_entry.get("peak_wall_min") is not None
                     and b["local_min"] > ens_entry["peak_wall_min"])
        # Physical lock: post-peak + confirmed decline + bin bottom unreachably above the
        # observed day-max -> the model band is noise here; suppress model-based exits.
        obs_max = p.get("obs_max")
        declining = _station_declining(p.get("icao")) if side == "NO" else False
        phys_locked = (side == "NO" and past_peak and declining
                       and isinstance(obs_max, (int, float))
                       and lo_edge != float("-inf")
                       and lo_edge - (float(obs_max) + MADIS_HW_F) >= AUTO_EXIT_PHYS_LOCK_F)
        mp_hi = mp_up_hi = None                         # held-side bands over the sweep window
                                                        # (mp_hi kept for the ctx diagnostic log)
        if b is not None and grid and ens_entry is not None:
            lo, hi = _exit_sweep_window(ens_entry)
            idx = [i for i, pm in enumerate(grid) if lo <= pm <= hi]
            if idx:
                mp_hi = max(b["model_ps"][i] for i in idx)
                if b.get("model_ps_up"):                # +1°F magnitude-shifted band (weak arm)
                    mp_up_hi = max(b["model_ps_up"][i] for i in idx)
        ph = p.get("pred_hi")
        tk = p.get("ticker")
        arms = _EXIT_ARMS.setdefault(tk, {})
        # ── ARMS.  The model/obs signals record a mark (current exit value) instead of
        # firing: the 11-day event study showed the median armed scare resolves in the
        # position's favor (−7.6¢ drift) while the ones that price-confirm keep going
        # (+9.6¢ avg) — the information is in the post-signal price action, not the signal.
        if not phys_locked and cur is not None:
            # WEAK arm (NO only — auto-bought YES lotto-tail positions, 2026-07-07 leg,
            # are hold-to-settlement: no arm, no stop, only take-profit applies): the
            # +1°F-shifted band
            # ≥ AUTO_EXIT_ARM_WEAK_C (the shift-up models under-prediction, the NO loss
            # mode), or the observed day-max climbing to within AUTO_EXIT_ARM_OBS_GAP_F of
            # the bin bottom (observation form).  This is the ONLY model arm: the old
            # strong arm (unshifted band ≥ 0.20) was removed 2026-07-07 — a 38-position
            # replay showed it never once fired before the weak arm (structural: the +1°F
            # band ≥ the unshifted band against a lower bar, so the weak arm always leads),
            # and identical P&L with it gone.
            weak = (side == "NO" and mp_up_hi is not None
                    and mp_up_hi >= AUTO_EXIT_ARM_WEAK_C) or \
                   (side == "NO" and isinstance(obs_max, (int, float))
                    and lo_edge != float("-inf")
                    and float(obs_max) >= lo_edge - AUTO_EXIT_ARM_OBS_GAP_F)
            if weak and "weak" not in arms:
                arms["weak"] = cur
        # Stop fires: exit value dropped through mark − stop.  IMMEDIATE (the price move
        # is the confirmation; debouncing it is how a 37¢ exit becomes a 23¢ one — LAX
        # 2026-07-06).
        if cur is not None and "weak" in arms and cur <= arms["weak"] - AUTO_EXIT_STOP_WEAK:
            reasons.append(f"stop: {int(AUTO_EXIT_STOP_WEAK*100)}¢ below weak-arm mark "
                           f"{arms['weak']:.2f}")
        # X1) 6-hour-max invalidates the bin (observation truth — direct)
        if impossible_by_ticker.get(tk):
            reasons.append("6h-max invalidates bin")
        # X2) take-profit: lock the near-certain gain unconditionally (no entry needed)
        if cur is not None and cur >= AUTO_EXIT_TAKE_PROFIT:
            reasons.append(f"take-profit price≥{int(AUTO_EXIT_TAKE_PROFIT*100)}%")
        # X5) risk-cap trim: any arm active and the AUTO-BOUGHT cost basis over the cap ->
        # shrink the auto-attributed excess back under it.  IMMEDIATE (only reduces size).
        # Manual top-ups (cost beyond what the auto-buy engine spent) are never trimmed.
        trim_keep = None
        auto_cost = _AUTO_BOUGHT_COST.get(tk, 0.0)
        if not reasons and arms and qty and cost and \
                min(cost, auto_cost) > AUTO_EXIT_MAX_RISK_DOLLARS:
            trim_cost = min(cost, auto_cost) - AUTO_EXIT_MAX_RISK_DOLLARS
            trim_keep = round(qty * (cost - trim_cost) / cost, 2)
            reasons.append(f"risk-cap trim auto cost>${AUTO_EXIT_MAX_RISK_DOLLARS:g}")
        if reasons:
            out.append({"position": p, "reasons": reasons, "trim_keep": trim_keep,
                        # counterfactual context: logged with the trigger so exit quality
                        # can be reconciled against settlement after the fact
                        "ctx": {"mp_hi": mp_hi, "mp_up_hi": mp_up_hi,
                                "arms": {k: round(v, 4) for k, v in arms.items()},
                                "lo_edge": (lo_edge if lo_edge != float("-inf") else None),
                                "obs_max": obs_max, "pred_hi": ph,
                                "cur": cur, "entry": (round(entry, 4) if entry else None),
                                "cost": cost, "auto_cost": round(auto_cost, 2),
                                "phys_locked": phys_locked,
                                "past_peak": past_peak, "declining": declining}})
    # forget arms for tickers no longer held (position exited/settled) so a re-entry
    # tomorrow starts clean
    held = {p.get("ticker") for p in payload.get("positions", [])}
    for tk in list(_EXIT_ARMS):
        if tk not in held:
            del _EXIT_ARMS[tk]
    return out


def evaluate_observation_invalidations(payload):
    """Return positions whose held side is invalidated by the observed running high.

    This is deliberately the only live auto-exit predicate. A YES position is
    invalidated when the observation floor puts the contract's entire YES range
    below the already observed high. NO positions are never returned here:
    intraday observations cannot prove that a NO contract will settle outside
    its YES range. Model bands, price moves, take-profit, and data-availability
    fallbacks do not trigger this path.
    """
    out = []
    for p in payload.get("positions", []):
        obs_max = p.get("obs_max")
        if not isinstance(obs_max, (int, float)):
            continue
        floor, cap = p.get("floor"), p.get("cap")
        lo, hi = _bin_bounds(floor, cap)
        side = p.get("side")
        reason = None
        if side == "YES" and hi != float("inf"):
            # A sampled high just below the boundary is not proof, so retain the
            # same conservative measurement allowance used by observation floors.
            if float(obs_max) - MADIS_HW_F >= hi:
                reason = "observation invalidates YES range"
        if reason:
            out.append({"position": p, "reasons": [reason], "trim_keep": None,
                        "ctx": {"obs_max": obs_max, "floor": floor, "cap": cap,
                                "side": side}})
    return out


def _station_declining(icao):
    """True when the station's afternoon rise is confirmed over: the last
    AUTO_EXIT_DECLINE_N MADIS readings are non-rising, the latest reading is fresh
    (≤ AUTO_EXIT_DECLINE_FRESH_S old), and it sits ≥1°F below the day's max (so a
    flat whole-°C plateau AT the peak doesn't count as a decline).  Any doubt —
    too few points, stale feed — returns False (conservative: normal exit bar)."""
    with LOCK:
        slots = dict(STATE["raw"].get(icao) or {})
    if len(slots) < AUTO_EXIT_DECLINE_N + 1:
        return False
    eps = sorted(slots)
    if time.time() - eps[-1] > AUTO_EXIT_DECLINE_FRESH_S:
        return False
    temps = [slots[e] for e in eps]
    last = temps[-(AUTO_EXIT_DECLINE_N + 1):]
    if any(last[i + 1] > last[i] for i in range(len(last) - 1)):
        return False
    return temps[-1] <= max(temps) - 1.0


def evaluate_data_issue_exits(payload):
    """Fallback exit rules for when the model data is NOT trustworthy (ensemble missing,
    observations stale, etc.) so the model-based rules in evaluate_position_exits cannot be
    evaluated.  Only price-based rules — which don't depend on the weather model — apply:
      - take-profit: current price ≥ AUTO_EXIT_TAKE_PROFIT (lock the near-certain gain), and
      - catastrophic stop: current price < AUTO_EXIT_PRICE_FLOOR × entry (same hard stop as
        normal mode).  NOT "price < entry": model-blind ≠ position wrong, and a NO bought at
        ~55-65¢ routinely wobbles a tick under entry on spread bounce alone — during a routine
        MADIS gap that rule force-sold good positions on the least information (seen live on
        the 2026-07-01 Minneapolis position).
    Prices are on the held side; entry = cost basis / qty (weighted-avg buy)."""
    out = []
    for p in payload.get("positions", []):
        reasons = []
        qty = p.get("qty") or 0
        cost = p.get("cost") or 0
        entry = (cost / qty) if qty else None
        cur = p.get("side_price")
        if cur is not None and cur >= AUTO_EXIT_TAKE_PROFIT:
            reasons.append(f"take-profit price≥{int(AUTO_EXIT_TAKE_PROFIT*100)}%")
        # Catastrophic stop: NO positions only.  A lotto-tail YES (2026-07-07 leg) is
        # hold-to-settlement BY DESIGN — its stake is the accepted max loss and cheap
        # tails routinely trade near zero before paying $1; force-selling one during a
        # data blackout salvages pennies and forfeits the payoff that funds the leg.
        if p.get("side") == "NO" and entry and cur is not None \
                and cur < AUTO_EXIT_PRICE_FLOOR * entry:
            reasons.append(f"data unavailable & price<{int(AUTO_EXIT_PRICE_FLOOR*100)}% entry")
        if reasons:
            out.append({"position": p, "reasons": reasons})
    return out


def _exec_exit_price(ticker, held_side):
    """Best executable held-side exit price ($/contract we'd actually receive) from the live
    order book — the price liquidate_position's first order would hit.  For a NO position we
    take NO bids (best no_dollars level); for YES, YES bids.  None on empty book / error."""
    book_key = "no_dollars" if held_side == "NO" else "yes_dollars"
    try:
        ob = _KALSHI.req("GET", f"/markets/{ticker}/orderbook").get("orderbook_fp", {})
        prices = [float(p) for p, s in ob.get(book_key, []) if float(s) > 0]
        return max(prices) if prices else None
    except Exception:
        return None


def _remaining_position(ticker):
    """Current signed contract count for one ticker (0.0 if flat), from Kalshi.
    None on API error — callers must NOT treat an error as flat (2026-07-02: a
    SEA liquidation read error-as-0.0 and logged liquidate_done with no order)."""
    try:
        res = _KALSHI.req("GET", "/portfolio/positions", params={"ticker": ticker})
        for q in res.get("market_positions", []):
            if q.get("ticker") == ticker:
                return float(q.get("position_fp") or 0)
        return 0.0
    except Exception:
        return None


def liquidate_position(ticker, held_side, keep=0.0):
    """Flatten a position (or, with ``keep`` > 0, trim it down to ``keep`` contracts — the
    risk-cap rule) by WALKING the order book — the SAME mechanism buy_contract uses —
    placing one fill-or-kill order per price level sized to that level's resting volume, so a
    large position fills across many levels instead of a single all-or-nothing FOK for the whole
    size that gets killed when the top level is too thin (the failure that left a 38-contract
    Houston position stuck, spamming ``fill_or_kill_insufficient_resting_volume`` until capped).
    Closing a long NO buys YES (into the NO bids); closing a long YES sells YES (into the YES
    bids).  Re-polls the book each pass until flat or the pass cap is hit.  No live orders unless
    AUTO_EXIT_ARMED; otherwise it logs the intended walk once and places nothing."""
    if held_side == "NO":                       # buy YES to flatten -> take NO bids, buy at 1−no
        book_key, order_side = "no_dollars", "bid"
        yes_price_of = lambda lvl_p: 1.0 - lvl_p
    else:                                        # sell YES to flatten -> take YES bids, sell at yes
        book_key, order_side = "yes_dollars", "ask"
        yes_price_of = lambda lvl_p: lvl_p

    def _book_levels():
        ob = _KALSHI.req("GET", f"/markets/{ticker}/orderbook").get("orderbook_fp", {})
        return sorted(ob.get(book_key, []), key=lambda x: -float(x[0]))   # best (highest bid) first

    if not AUTO_EXIT_ARMED:
        try:
            levels = _book_levels()
        except Exception as e:
            levels = []
            _auto_exit_log({"event": "liquidate_market_error", "ticker": ticker, "error": str(e)})
        _auto_exit_log({"event": "liquidate_dryrun", "ticker": ticker, "held_side": held_side,
                        "n_levels": len(levels)})
        return False                                       # dry-run: log intent, place nothing

    for pass_i in range(1, AUTO_EXIT_MAX_FAK + 1):         # outer passes (re-poll between passes)
        rp = _remaining_position(ticker)
        if rp is None:                                     # API error ≠ flat: retry, never "done"
            _auto_exit_log({"event": "liquidate_position_error", "ticker": ticker,
                            "attempt": pass_i})
            time.sleep(AUTO_EXIT_FAK_GAP_S)
            continue
        remaining = abs(rp) - keep                         # contracts still to unload
        if remaining <= 0.01:
            # Flat before any order was placed is anomalous (the exit trigger thought we
            # held qty>0) — log it distinctly so it can be audited, not as a normal done.
            _auto_exit_log({"event": "liquidate_done" if pass_i > 1 else "liquidate_already_flat",
                            "ticker": ticker, "attempts": pass_i - 1,
                            **({"kept": keep} if keep else {})})
            return True
        try:
            levels = _book_levels()
        except Exception as e:
            _auto_exit_log({"event": "liquidate_market_error", "ticker": ticker, "error": str(e)})
            time.sleep(AUTO_EXIT_FAK_GAP_S)
            continue
        if not levels:
            _auto_exit_log({"event": "liquidate_no_liquidity", "ticker": ticker, "attempt": pass_i})
            time.sleep(AUTO_EXIT_FAK_GAP_S)
            continue
        for lvl_p, lvl_s in levels:                        # walk best price first
            if remaining <= 0.01:
                break
            lvl_p, lvl_s = float(lvl_p), float(lvl_s)
            if lvl_s <= 0:
                continue
            cnt = round(min(lvl_s, remaining), 2)          # size the FOK to this level's volume
            if cnt < 0.01:
                continue
            yp = yes_price_of(lvl_p)
            body = {"ticker": ticker, "client_order_id": uuid.uuid4().hex, "side": order_side,
                    "count": f"{cnt:.2f}", "price": f"{yp:.4f}",
                    "time_in_force": "fill_or_kill", "self_trade_prevention_type": "taker_at_cross"}
            try:
                resp = _KALSHI.req("POST", "/portfolio/events/orders", json=body)
                filled = float(resp.get("fill_count") or 0)
                _auto_exit_log({"event": "liquidate_order", "ticker": ticker, "attempt": pass_i,
                                "price_c": round(yp * 100), "count": cnt, "fill_count": filled})
                if filled > 0:
                    remaining -= filled                    # a taken level (race) fills 0 -> roll on
            except Exception as e:
                _auto_exit_log({"event": "liquidate_order_error", "ticker": ticker,
                                "attempt": pass_i, "error": str(e)[:120]})
            time.sleep(0.3)
        time.sleep(AUTO_EXIT_FAK_GAP_S)
    _auto_exit_log({"event": "liquidate_capped", "ticker": ticker, "max": AUTO_EXIT_MAX_FAK})
    return False


def recent_exit_log(limit=50):
    """Today's actionable auto-exit events (newest last), normalized for the UI.  Skips the
    routine per-sweep 'check'/'check_skip' heartbeats to keep the panel signal-only."""
    actionable = {"force_exit_request", "exit_trigger", "exit_pending", "exit_abort_quote",
                  "liquidate_order",
                  "liquidate_done", "liquidate_capped", "liquidate_no_liquidity",
                  "liquidate_dryrun", "liquidate_market_error", "liquidate_order_error",
                  "liquidate_exception", "liquidate_position_error", "liquidate_already_flat",
                  # auto-buy (placed positions) events
                  "buy_signal", "buy_order", "buy_result", "buy_order_error", "buy_exception"}
    today = datetime.datetime.now(UTC).strftime("%Y-%m-%d")
    out = []
    try:
        with open(AUTO_EXIT_LOG) as fh:
            lines = fh.readlines()[-800:]
    except FileNotFoundError:
        return []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not str(r.get("ts_utc", "")).startswith(today) or r.get("event") not in actionable:
            continue
        ev = r["event"]
        if ev == "liquidate_order":
            detail = f"{r.get('count')} @ {r.get('price_c')}¢ (fill {r.get('fill_count')})"
        elif ev == "liquidate_done":
            detail = f"flat in {r.get('attempts')} FAK"
        elif ev in ("exit_trigger", "exit_pending"):
            detail = ", ".join(r.get("reasons", []))
        elif ev == "force_exit_request":
            detail = f"{r.get('side')} {r.get('fp')}"
        elif ev == "liquidate_dryrun":
            wo = r.get("would_order", {})
            detail = f"dry-run {wo.get('side')} @ {wo.get('price')}"
        elif ev in ("liquidate_order_error", "liquidate_market_error", "liquidate_exception"):
            detail = str(r.get("error", ""))[:80]
        elif ev == "buy_signal":
            detail = (f"{r.get('side')} ~${r.get('dollars')} · edge {r.get('edge')} "
                      f"(model {r.get('model_p')} vs mkt {r.get('kalshi_p')})")
        elif ev == "buy_order":
            detail = f"{r.get('count')} @ {r.get('cost_c')}¢ (fill {r.get('fill_count')})"
        elif ev == "buy_result":
            res = r.get("result") or {}
            detail = (f"{res.get('side')} {res.get('contracts')} contracts "
                      f"${res.get('spent_dollars')}" + ("" if res.get("armed") else " (dry-run)"))
        elif ev in ("buy_order_error", "buy_exception"):
            detail = str(r.get("error", ""))[:80]
        else:
            detail = ""
        # buy_order/buy_result come from buy_contract, which doesn't carry city; keep the ticker
        out.append({"z": str(r.get("ts_utc", ""))[11:19], "event": ev,
                    "ticker": r.get("ticker", ""), "city": r.get("city", ""),
                    "armed": r.get("armed"), "detail": detail})
    return out[-limit:]


_last_exit_tickers = set()        # tickers that triggered on the PREVIOUS sweep (debounce)
_EXIT_ARMS = {}                   # ticker -> {"weak": mark}: held-side exit
                                  # value recorded when each signal first armed (2026-07-07
                                  # signal-armed stops).  In-memory: a restart re-arms at the
                                  # then-current price — conservative (never a stale mark).
_AUTO_BOUGHT_COST = {}            # ticker -> $ the auto-buy engine itself spent (risk-cap trim
                                  # only ever trims this portion, never manual top-ups)


def _book_for(ticker):
    """Live yes/no bid/ask (cents) for one ticker from the series LIST endpoint (the single
    /markets/{ticker} summary returns nulls).  Returns a dict of cents or None."""
    series = ticker.split("-")[0]
    resp = _KALSHI.req("GET", "/markets",
                       params={"series_ticker": series, "status": "open", "limit": 80})
    m = next((x for x in resp.get("markets", []) if x.get("ticker") == ticker), None)
    if not m:
        return None
    f = lambda k: (round(float(m[k]) * 100) if m.get(k) not in (None, "") else None)
    return {"yes_bid": f("yes_bid_dollars"), "yes_ask": f("yes_ask_dollars"),
            "no_bid": f("no_bid_dollars"), "no_ask": f("no_ask_dollars")}


def buy_contract(ticker, side, dollars, max_cost=None, clamp_to_balance=False):
    """Buy ~``dollars`` worth of ``side`` ('NO'|'YES') at market by WALKING the order book with
    fill-or-kill orders sized to each price level's resting volume (a single FAK for the whole
    size is killed when one level lacks the full volume — ``fill_or_kill_insufficient_resting
    _volume``).  Buying NO = selling YES into the YES bids (best=highest yes price first), each
    level costing (1−yes_price) per NO; buying YES = the symmetric walk down the NO bids.  One
    order per level, newest price first, until ~``dollars`` is spent or the book is exhausted.
    Reusable building block for a future buy feature.  Live only when AUTO_EXIT_ARMED.
    ``max_cost`` (optional, $ per contract of the side being bought) is a hard price
    ceiling: the walk stops at the first level costing more, instead of spending the
    whole ``dollars`` into a thin book at prices the entry gate never validated.
    Returns a summary dict with the fills."""
    try:
        ob = _KALSHI.req("GET", f"/markets/{ticker}/orderbook").get("orderbook_fp", {})
    except Exception as e:
        return {"ok": False, "error": f"orderbook: {e}"}
    orderbook_captured_at = datetime.datetime.now(UTC).isoformat()
    # Available-balance guard: never try to spend more cash than the account holds.  Buying
    # contracts debits cash = count × price (+ Kalshi fees), so require the cash balance to
    # cover the target with a small fee buffer; otherwise refuse and report what's available.
    try:
        bal = _KALSHI.req("GET", "/portfolio/balance")
        available = float(bal.get("balance_dollars") or 0)
    except Exception:
        available = None
    if available is not None and dollars > available * 0.95:   # ~5% headroom for fees
        # clamp_to_balance (guaranteed-win path): a locked-in win is worth taking at
        # whatever cash is left, so size down instead of refusing.  $1 floor: below
        # that fees eat the edge.
        if clamp_to_balance and available * 0.95 >= 1.0:
            dollars = round(available * 0.95, 2)
        else:
            return {"ok": False, "error": "insufficient_balance",
                    "available_dollars": round(available, 2), "requested_dollars": dollars,
                    "max_spendable_dollars": round(available * 0.95, 2)}
    if side == "NO":                                   # take YES bids; sell YES at that price
        levels = sorted(ob.get("yes_dollars", []), key=lambda x: -float(x[0]))
        order_side = "ask"
        yes_price_of = lambda lvl_p: lvl_p             # we sell YES at the bid price
    else:                                              # take NO bids; buy YES at (1 − no price)
        levels = sorted(ob.get("no_dollars", []), key=lambda x: -float(x[0]))
        order_side = "bid"
        yes_price_of = lambda lvl_p: 1.0 - lvl_p
    _auto_exit_log({"event": "buy_request", "ticker": ticker, "side": side, "dollars": dollars,
                    "max_cost": max_cost, "armed": AUTO_EXIT_ARMED, "n_levels": len(levels)})
    remaining = float(dollars)
    fills, spent, got = [], 0.0, 0.0
    for lvl_p, lvl_s in levels:
        if remaining <= 0.05:
            break
        lvl_p, lvl_s = float(lvl_p), float(lvl_s)
        cost = 1.0 - lvl_p                             # $ per contract of the side we're buying
        if max_cost is not None and cost > max_cost + 1e-9:
            # levels are best-first, so every deeper level only costs more — stop here
            break
        if cost <= 0 or lvl_s <= 0:
            continue
        cnt = round(min(lvl_s, remaining / cost), 2)
        if cnt < 0.01:
            continue
        yp = yes_price_of(lvl_p)
        body = {"ticker": ticker, "client_order_id": uuid.uuid4().hex, "side": order_side,
                "count": f"{cnt:.2f}", "price": f"{yp:.4f}",
                "time_in_force": "fill_or_kill", "self_trade_prevention_type": "taker_at_cross"}
        cost_c = round(cost * 100)
        if not AUTO_EXIT_ARMED:
            fills.append({"price_c": round(yp * 100), "count": cnt, "cost_c": cost_c, "status": "DRY"})
            spent += cnt * cost; got += cnt; remaining -= cnt * cost
            continue
        try:
            resp = _KALSHI.req("POST", "/portfolio/events/orders", json=body)
            filled = float(resp.get("fill_count") or 0)
            fills.append({"price_c": round(yp * 100), "cost_c": cost_c, "count": cnt,
                          "filled": filled})
            spent += filled * cost; got += filled; remaining -= filled * cost
            _auto_exit_log({"event": "buy_order", "ticker": ticker, "price_c": round(yp * 100),
                            "cost_c": cost_c, "count": cnt, "fill_count": filled})
        except Exception as e:
            fills.append({"price_c": round(yp * 100), "count": cnt, "error": str(e)[:80]})
            _auto_exit_log({"event": "buy_order_error", "ticker": ticker, "error": str(e)[:120]})
        time.sleep(0.5)
    if AUTO_EXIT_ARMED:
        try:
            refresh_positions()
        except Exception:
            pass
    return {"ok": True, "armed": AUTO_EXIT_ARMED, "side": side, "target_dollars": dollars,
            "contracts": round(got, 2), "spent_dollars": round(spent, 2), "fills": fills,
            # Preserve the exact depth snapshot used by the fill walker.  This is
            # separate from the all-bin top-of-book surface in the replay record.
            "orderbook_captured_at_utc": orderbook_captured_at,
            "entry_orderbook_fp": ob}


def auto_exit_check():
    """One exit-criteria sweep over all live positions; liquidate any that trigger.

    Only an observation invalidation can trigger this sweep. The observation itself is
    the confirmation; model signals, price moves, take-profit, risk caps, and data-issue
    fallbacks are intentionally ignored.
    """
    global _last_exit_tickers
    if not AUTO_EXIT_ENABLED:                 # 2026-07-10 manual-trading pause: evaluate
        with LOCK:                            # nothing, liquidate nothing, keep UI health
            STATE["last_position_check"] = time.time()
        return
    try:
        payload = build_payload()
    except Exception as e:
        with LOCK:
            STATE["last_position_check"] = time.time()
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("auto_exit")] \
                              + [f"auto_exit: {e}"]
        return
    with LOCK:
        STATE["last_position_check"] = time.time()
    exits = evaluate_observation_invalidations(payload)
    triggered = {e["position"].get("ticker"): e for e in exits}
    _auto_exit_log({"event": "check", "n_positions": len(payload.get("positions", [])),
                    "n_exits": len(exits),
                    "exits": [{"ticker": t, "side": e["position"].get("side"),
                               "reasons": e["reasons"]} for t, e in triggered.items()]})
    for tk, e in triggered.items():
        p = e["position"]
        keep = e.get("trim_keep") or 0.0
        _auto_exit_log({"event": "exit_trigger", "ticker": tk, "city": p.get("city"),
                        "side": p.get("side"), "qty": p.get("qty"), "reasons": e["reasons"],
                        "confirm": "observation",
                        **({"trim_keep": keep} if keep else {}),
                        "ctx": e.get("ctx")})
        try:
            liquidate_position(tk, p.get("side"), keep=keep)
        except Exception as ex:
            _auto_exit_log({"event": "liquidate_exception", "ticker": tk, "error": str(ex)})
    _last_exit_tickers = set(triggered)
    # positions changed after liquidation -> refresh the cache
    if triggered and AUTO_EXIT_ARMED:
        try:
            refresh_positions()
        except Exception:
            pass


# ── Automatic entry (auto-buy) ────────────────────────────────────────────────────────
_auto_bought_tickers = set()      # tickers already auto-bought this process (dedup guard)


def _kalshi_fee(price):
    """Kalshi trading fee in $ per contract at a $ ``price`` (0.07·p·(1−p))."""
    return 0.07 * price * (1.0 - price)


def _station_is_dry(icao):
    """True only when the station has a FRESH present-weather reading classified 'dry'.
    Fog/mist, precip, and thunderstorms all fail; a missing or stale (> WX_MAX_AGE_S)
    reading also fails, so the auto-buy engine stays out whenever it can't confirm dry
    conditions."""
    with LOCK:
        w = STATE["wx"].get(icao)
    if not w or time.time() - w.get("ts", 0) > WX_MAX_AGE_S:
        return False
    t_f, td_f = w.get("temp"), w.get("dewp")
    spread = (t_f - td_f) if isinstance(t_f, (int, float)) and isinstance(td_f, (int, float)) else None
    st = fetch_metar.classify_wx(w.get("wx"), w.get("precip_in"), w.get("visib"), spread=spread)
    return st.get("label") == "dry"


def _weather_snapshot(w, now_ts=None):
    """Return the weather state captured alongside an auto-trade decision.

    Weather remains an input to the forecast rather than a hard auto-entry veto: wet
    conditions widen/cap the forecast in ``build_payload``.  Recording the fresh/stale
    classification here makes that context auditable for every candidate and order.
    """
    now_ts = time.time() if now_ts is None else now_ts
    if not w:
        return {"status": "missing", "label": "unknown", "raw": None,
                "english": "unknown", "age_sec": None, "is_precip": None}
    ts = w.get("ts")
    age = round(now_ts - ts) if ts else None
    t_f, td_f = w.get("temp"), w.get("dewp")
    spread = (t_f - td_f) if isinstance(t_f, (int, float)) \
        and isinstance(td_f, (int, float)) else None
    state = fetch_metar.classify_wx(w.get("wx"), w.get("precip_in"), w.get("visib"),
                                    spread=spread)
    fresh = age is not None and age <= WX_MAX_AGE_S
    return {
        "status": "fresh" if fresh else "stale",
        "label": state.get("label", "unknown"),
        "raw": w.get("wx"),
        "english": dash.decode_wx(w.get("wx") or "") or "dry/clear",
        "is_precip": dash.wx_has_precip(w.get("wx") or ""),
        "precip_in": w.get("precip_in"), "visibility_mi": w.get("visib"),
        "temp_f": t_f, "dewpoint_f": td_f,
        "age_sec": age,
    }


def evaluate_buy_candidates(payload):
    """Return [{ticker, side:'YES', ...}] for every station-bin that meets the lotto-tail
    entry rule (2026-07-07 redesign — replaces the deleted model-edge NO leg, see the
    constants block for the backtest history).

    YES-only: buy cheap convex YES whose model probability survives every robustness
    stress.  Over the per-station peak-sweep window (ensemble peak ± sd, the same window
    evaluate_position_exits uses), ALL must hold:
      - robust prob   worst-case P(YES) ≥ AUTO_BUY_TAIL_PMIN, where worst-case = MIN over
                      the peak-time sweep of min(model_ps, model_ps_up, model_ps_down) —
                      the confidence must survive both the peak landing anywhere in the
                      window AND the high running ±AUTO_BUY_MAG_SWEEP_F °F off the model.
                      Missing shifted probs fail closed.
      - price         YES ask quoted and ≤ AUTO_BUY_TAIL_MAX_PRICE (the convexity gate:
                      the leg's P&L is carried by rare large payoffs, so only lottery-
                      priced entries qualify)
      - min edge      worst-case P(YES) − ask ≥ AUTO_BUY_TAIL_MIN_EDGE
      - ensemble bin  the ensemble-mean daily high (_ens_day_high) sits inside the bin
                      by ≥ AUTO_BUY_TAIL_ENS_MARGIN_F °F — never bet against ensemble
                      consensus (2026-07-07: every backtest loser was the model calling
                      the peak while the ensemble said more rise was coming).  Entry
                      with no curve passes; ensemble-less stations were already skipped.
      - time window   station-local minutes in [AUTO_BUY_TAIL_LOCAL_MIN) — 10:00-17:59
                      local: the late-morning rise fills eventual winners cheaper, and a
                      per-station gate treats coasts consistently (2026-07-07 sweep)
    No dry-weather / synth / peak-lead gate: those guarded the NO leg's loss mode (model
    under-reading the high).  Here under-reading HELPS a cheap above-bin YES, and the
    wx-aware forecast already caps the predicted rise on wet days, which flows into the
    worst-case P(YES) directly."""
    grid = payload.get("surf_grid", [])
    ens_by = {e["icao"]: e for e in payload.get("ensemble", [])}
    out = []
    for b in payload.get("surfaced_sweep", []):
        ticker = b.get("ticker")
        if not ticker:
            continue
        # Station-local entry window (minutes since local midnight); no local clock -> skip
        lmin = b.get("local_min")
        if lmin is None or not (AUTO_BUY_TAIL_LOCAL_MIN[0] <= lmin < AUTO_BUY_TAIL_LOCAL_MIN[1]):
            continue
        ens_entry = ens_by.get(b.get("icao"))
        if ens_entry is None:                              # need the ensemble for the sweep window
            continue
        lo, hi = _exit_sweep_window(ens_entry)             # per-station peak-sweep window (wall min)
        idx = [i for i, pm in enumerate(grid) if lo <= pm <= hi]
        if not idx:
            continue
        # Worst-case P(YES): min across the peak-time sweep AND the ±1°F magnitude shifts.
        # Fail closed when a shifted series is missing — robustness is the whole entry case.
        mps_up, mps_down = b.get("model_ps_up"), b.get("model_ps_down")
        if not mps_up or not mps_down:
            continue
        p_worst = min(min(b["model_ps"][i], mps_up[i], mps_down[i]) for i in idx)
        if p_worst < AUTO_BUY_TAIL_PMIN:
            continue
        # Execution gate: a YES buy fills at the YES ask.  Require a quoted ask, the
        # lottery price ceiling, and the worst-case edge over the executable price.
        ya = b.get("yes_ask")                              # CENTS
        if ya is None or ya <= 0:
            continue
        yes_cost = ya / 100.0
        # Follow the market: only buy YES when YES is already the market's
        # favored side.  A large model edge is not enough when the market is
        # pricing the opposite side as more likely.
        if b.get("kalshi_p") is None or b["kalshi_p"] < 0.5:
            continue
        if yes_cost > AUTO_BUY_TAIL_MAX_PRICE:
            continue
        if p_worst - yes_cost < AUTO_BUY_TAIL_MIN_EDGE:
            continue
        # Ensemble-in-bin gate (2026-07-07): never bet against ensemble consensus.  The
        # ensemble-mean daily high must sit inside the bin by AUTO_BUY_TAIL_ENS_MARGIN_F.
        # Every backtest loser was the model calling the peak early while the ensemble
        # said more rise was coming (settlement landed on the ensemble each time); the
        # winners are bins the ensemble itself supported.  No curve -> gate passes (the
        # ens_entry-is-None case above already blocked truly ensemble-less stations).
        # ens_day_high is computed in build_payload from the raw curve (the curve
        # itself is not shipped in the payload — reading it here silently no-ops).
        eh = ens_entry.get("ens_day_high")
        if eh is not None:
            cap, flo = b.get("cap"), b.get("floor")
            if cap is not None and eh > float(cap) - AUTO_BUY_TAIL_ENS_MARGIN_F:
                continue
            if flo is not None and eh < float(flo) + AUTO_BUY_TAIL_ENS_MARGIN_F:
                continue
        out.append({"ticker": ticker, "side": "YES", "icao": b.get("icao"),
                    "city": b.get("city", b.get("icao")), "bin": b.get("subtitle", ""),
                    "kalshi_p": b.get("kalshi_p"), "p_worst": round(p_worst, 4),
                    "edge": round(p_worst - yes_cost, 4), "yes_cost": round(yes_cost, 4),
                    "local_min": b.get("local_min"),
                    # audit trail: gate inputs at entry (None = gate passed on missing)
                    "ens_day_high": eh, "bin_floor": b.get("floor"), "bin_cap": b.get("cap"),
                    # The order-book walk may fill beyond the displayed best ask.
                    # Preserve the required gross edge at every filled level, not
                    # merely at the quote that triggered this candidate.
                    "max_cost": min(AUTO_BUY_TAIL_MAX_PRICE,
                                    math.floor((p_worst - AUTO_BUY_TAIL_MIN_EDGE) * 100) / 100)})
    return out


def evaluate_guaranteed_buys(payload):
    """Return [{ticker, side:'NO', ...}] for every bin the OBSERVATIONS have already ruled
    out — the day's confirmed high has climbed above the bin's entire range, so the settled
    high can't land in it and the NO is a locked-in win.  Reads the impossible flag on the
    model-vs-market rows (driven by the intraday observation floor, see _obs_high_floor); no
    edge/peak/dry/synth gate applies because there is no model uncertainty to guard against.
    Only surfaces a bin while the NO still fills below AUTO_BUY_GUARANTEED_MAX_COST (above
    that the locked-in profit is too thin) and a YES bid exists to sell into."""
    out = []
    for g in payload.get("model_markets", []):
        for row in g.get("rows", []):
            if not row.get("impossible"):
                continue
            ticker = row.get("ticker")
            yb = row.get("yes_bid")                     # CENTS; NO fills at 1 − yes_bid/100
            if not ticker or yb is None:
                continue
            # The observation may make NO a certainty, but the entry still
            # follows the market only when NO is its favored side and the
            # market disagreement clears the dashboard threshold.
            if yb > 50 or yb < MARKET_FOLLOW_MIN_EDGE * 100:
                continue
            no_cost = 1.0 - yb / 100.0
            if no_cost >= AUTO_BUY_GUARANTEED_MAX_COST:
                continue
            out.append({"ticker": ticker, "side": "NO", "icao": g.get("icao"),
                        "city": g.get("city", g.get("icao")),
                        "bin": row.get("subtitle", ""), "guaranteed": True,
                        "six_floor_f": g.get("six_floor_f"),
                        "no_cost": round(no_cost, 4),
                        "max_cost": AUTO_BUY_GUARANTEED_MAX_COST})
    return out


def _forecast_input_freshness(payload, icao, max_age_sec=AUTO_TRADE_MAX_OBSERVATION_AGE_SEC):
    """Return the age of the exact selected-forecast cutoff used for ``icao``.

    ``now_ts`` is frozen by :func:`build_payload` before it fits any station, so
    this compares like with like even when a dashboard build takes several
    seconds.  Missing/malformed cutoff data deliberately fails closed for live
    entries; it remains visible in the candidate ledger for diagnosis.
    """
    detail = (payload.get("forecast_detail") or {}).get(icao) or {}
    line = detail.get("line") or []
    cutoff = line[0][0] if line and isinstance(line[0], (list, tuple)) else None
    if not isinstance(cutoff, (int, float)) or isinstance(cutoff, bool):
        return {
            "forecast_cutoff_epoch": None,
            "forecast_cutoff_utc": None,
            "forecast_input_age_sec": None,
            "forecast_input_fresh": False,
            "max_forecast_input_age_sec": max_age_sec,
        }
    now_ts = payload.get("now_ts")
    if not isinstance(now_ts, (int, float)) or isinstance(now_ts, bool):
        now_ts = datetime.datetime.now(UTC).timestamp()
    age = round(float(now_ts) - float(cutoff), 3)
    return {
        "forecast_cutoff_epoch": float(cutoff),
        "forecast_cutoff_utc": _iso(float(cutoff)),
        "forecast_input_age_sec": age,
        "forecast_input_fresh": 0 <= age <= max_age_sec,
        "max_forecast_input_age_sec": max_age_sec,
    }


def evaluate_surface_auto_trades(payload, min_profit_cents=None,
                                  min_robust_gap_cents=None,
                                  max_ensemble_distance_f=None):
    """Evaluate the fixed auto-trade version of the newest opportunity surface rule."""
    if min_profit_cents is None:
        min_profit_cents = AUTO_TRADE_MIN_PROFIT_CENTS
    if min_robust_gap_cents is None:
        min_robust_gap_cents = AUTO_TRADE_MIN_ROBUST_GAP_CENTS
    grid = payload.get("surf_grid", [])
    ens_by = {e.get("icao"): e for e in payload.get("ensemble", [])}
    out = []
    for b in payload.get("surfaced_sweep", []):
        ticker, ic, lmin = b.get("ticker"), b.get("icao"), b.get("local_min")
        if not ticker or ic is None or lmin is None or not (AUTO_TRADE_LOCAL_MIN[0] <= lmin < AUTO_TRADE_LOCAL_MIN[1]):
            continue
        ens = ens_by.get(ic) or {}
        peak = ens.get("peak_wall_min")
        if peak is None or max(0, (peak - lmin) / 60.0) >= 2.5:
            continue
        if b.get("kalshi_p") is None:
            continue
        side = "YES" if float(b["kalshi_p"]) >= 0.5 else "NO"
        quote_cents = b.get("yes_ask") if side == "YES" else (
            None if b.get("yes_bid") is None else 100 - float(b["yes_bid"]))
        if quote_cents is None or not 0 < float(quote_cents) < 100:
            continue
        lo, hi = _exit_sweep_window(ens)
        idx = [i for i, pm in enumerate(grid) if lo <= pm <= hi]
        base, up, down = b.get("model_ps"), b.get("model_ps_up"), b.get("model_ps_down")
        if not idx or not base or not up or not down:
            continue
        if any(i >= len(base) or i >= len(up) or i >= len(down) for i in idx):
            continue
        base_window = [float(base[i]) for i in idx]
        all_window = base_window + [float(up[i]) for i in idx] + [float(down[i]) for i in idx]
        robust_lo, robust_hi = min(all_window), max(all_window)
        cost = float(quote_cents) / 100.0
        fee = _kalshi_fee(cost)
        worst_win = robust_lo if side == "YES" else 1.0 - robust_hi
        robust_gap = worst_win - cost - fee
        max_profit = 1.0 - cost - fee
        ens_temp, ens_sd, pred_hi = ens.get("peak_temp_mean"), ens.get("peak_temp_sd"), b.get("pred_hi")
        if ens_temp is None or ens_sd is None or pred_hi is None:
            continue
        floor, cap = b.get("floor"), b.get("cap")
        in_bin = ((floor is None or float(ens_temp) >= float(floor) - 0.5)
                  and (cap is None or float(ens_temp) < float(cap) + 0.5))
        if (in_bin if side == "YES" else not in_bin) is False:
            continue
        ens_diff = abs(float(pred_hi) - float(ens_temp))
        ens_tol = max(2.0, 1.5 * float(ens_sd))  # displayed/logged diagnostic only
        if (max_ensemble_distance_f is not None
                and ens_diff > max_ensemble_distance_f):
            continue
        if cost < AUTO_TRADE_MIN_SIDE_PRICE_CENTS / 100.0:
            continue
        if robust_gap < min_robust_gap_cents / 100.0:
            continue
        if max_profit < min_profit_cents / 100.0:
            continue
        try:
            event_date = str(_event_date(ticker))
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        freshness = _forecast_input_freshness(payload, ic)
        out.append({
            "ticker": ticker, "event_date": event_date, "icao": ic,
            "city": b.get("city", ic), "bin": b.get("subtitle", ""),
            "floor": floor, "cap": cap, "side": side, "local_min": lmin,
            "peak_wall_min": peak, "pred_hi": pred_hi, "obs_max": b.get("obs_max"),
            "kalshi_p": b.get("kalshi_p"), "quote_cents": round(float(quote_cents), 4),
            "cost": round(cost, 6), "fee": round(fee, 6),
            "robust_probability_low": round(robust_lo, 6),
            "robust_probability_high": round(robust_hi, 6),
            "worst_win_probability": round(worst_win, 6),
            "robust_gap_cents": round(robust_gap * 100, 4),
            "max_profit_cents": round(max_profit * 100, 4),
            "ensemble_peak_temp_mean": ens_temp, "ensemble_peak_temp_sd": ens_sd,
            "ensemble_distance_f": round(ens_diff, 4), "ensemble_tolerance_f": round(ens_tol, 4),
            "max_ensemble_distance_f": max_ensemble_distance_f,
            "sweep_grid": [grid[i] for i in idx],
            "model_ps": [base[i] for i in idx], "model_ps_up": [up[i] for i in idx],
            "model_ps_down": [down[i] for i in idx],
            "min_robust_gap_cents": min_robust_gap_cents,
            "min_profit_cents": min_profit_cents,
            "min_side_price_cents": AUTO_TRADE_MIN_SIDE_PRICE_CENTS,
            "dollars": AUTO_TRADE_DOLLARS,
            "weather": (payload.get("weather") or {}).get(ic, {
                "status": "missing", "label": "unknown", "raw": None,
                "english": "unknown", "age_sec": None, "is_precip": None}),
            **freshness,
        })
    return out


def auto_buy_check():
    """Place at most one fixed-$1 order for each newly surfaced opportunity."""
    if not AUTO_TRADE_ENABLED:
        return
    try:
        payload = build_payload()
    except Exception as e:
        with LOCK:
            STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("auto_buy")] \
                              + [f"auto_buy: {e}"]
        return
    held = {p.get("ticker") for p in payload.get("positions", []) if p.get("ticker")}
    claims = _auto_trade_claims()
    claimed_location_events = _auto_trade_claimed_location_events()
    research_candidates = evaluate_surface_auto_trades(
        payload, min_profit_cents=0,
        min_robust_gap_cents=AUTO_TRADE_RESEARCH_MIN_ROBUST_GAP_CENTS)
    for c in research_candidates:
        passes = {str(t): c["max_profit_cents"] >= t
                  for t in AUTO_TRADE_RESEARCH_PROFIT_THRESHOLDS_CENTS}
        _auto_trade_candidate_log({**c, "event": "auto_trade_candidate_snapshot",
                                   "profit_threshold_pass": passes,
                                   "frozen_profit_thresholds_cents":
                                       list(AUTO_TRADE_RESEARCH_PROFIT_THRESHOLDS_CENTS),
                                   "active_min_profit_cents": AUTO_TRADE_MIN_PROFIT_CENTS,
                                   "active_min_robust_gap_cents":
                                       AUTO_TRADE_MIN_ROBUST_GAP_CENTS,
                                   "active_max_ensemble_distance_f":
                                       AUTO_TRADE_MAX_ENSEMBLE_DISTANCE_F,
                                   "active_max_forecast_input_age_sec":
                                       AUTO_TRADE_MAX_OBSERVATION_AGE_SEC,
                                   "active_trade_eligible":
                                       (c["max_profit_cents"] >= AUTO_TRADE_MIN_PROFIT_CENTS
                                        and c["robust_gap_cents"] >= AUTO_TRADE_MIN_ROBUST_GAP_CENTS
                                        and (c.get("ensemble_distance_f") is None
                                             or c["ensemble_distance_f"] <=
                                             AUTO_TRADE_MAX_ENSEMBLE_DISTANCE_F)
                                        and c.get("forecast_input_fresh") is True)})
    candidates = [c for c in research_candidates
                  if (c["max_profit_cents"] >= AUTO_TRADE_MIN_PROFIT_CENTS
                      and c["robust_gap_cents"] >= AUTO_TRADE_MIN_ROBUST_GAP_CENTS
                      and (c.get("ensemble_distance_f") is None
                           or c["ensemble_distance_f"] <= AUTO_TRADE_MAX_ENSEMBLE_DISTANCE_F)
                      and c.get("forecast_input_fresh") is True)]
    candidates = sorted(candidates,
                        key=lambda c: c.get("max_profit_cents", 0), reverse=True)
    _auto_trade_log({"event": "auto_trade_sweep", "n_candidates": len(candidates),
                     "n_stale_forecast_input_candidates": sum(
                         not c.get("forecast_input_fresh") for c in research_candidates),
                     "held_tickers": sorted(held), "claimed_tickers": sorted(claims)})
    for c in candidates:
        tk = c["ticker"]
        location_event = (c.get("icao"), c.get("event_date"))
        if tk in held:
            _auto_trade_log({**c, "event": "auto_trade_decision", "action": "skip",
                             "reason": "already holding contract"})
            continue
        if tk in claims:
            _auto_trade_log({**c, "event": "auto_trade_decision", "action": "skip",
                             "reason": "permanent prior auto-trade claim"})
            continue
        if (AUTO_TRADE_MAX_PER_LOCATION_EVENT <= 1
                and location_event in claimed_location_events):
            _auto_trade_log({**c, "event": "auto_trade_decision", "action": "skip",
                             "reason": "location/event auto-trade limit reached"})
            continue
        if not AUTO_EXIT_ARMED:
            _auto_trade_log({**c, "event": "auto_trade_decision", "action": "dry_run",
                             "reason": "live order arm is off"})
            continue
        # Freeze every input before reserving/submitting the order.  If this write
        # fails, do not place an order that cannot later be replayed.
        replay_id = uuid.uuid4().hex
        replay = _auto_trade_replay_snapshot(
            payload, c, replay_id, captured_at=datetime.datetime.now(UTC))
        if not _auto_trade_replay_log(replay):
            _auto_exit_log({"event": "auto_trade_blocked", "ticker": tk,
                            "reason": "could not persist replay snapshot",
                            "replay_id": replay_id})
            continue
        trade_context = {**c, "replay_id": replay_id}
        # Reserve before the exchange request. A timeout after reaching the exchange must
        # not cause a restart to submit the same ticker a second time.
        claim_written = _auto_trade_log({**trade_context, "event": "auto_trade_claim", "action": "reserved",
                                         "reason": "at-most-once order guard"})
        if not claim_written:
            _auto_exit_log({"event": "auto_trade_blocked", "ticker": tk,
                            "reason": "could not persist permanent claim"})
            continue
        claims.add(tk)
        claimed_location_events.add(location_event)
        order_started = datetime.datetime.now(UTC).isoformat()
        try:
            res = buy_contract(tk, c["side"], AUTO_TRADE_DOLLARS, max_cost=c["cost"])
            _auto_trade_log({**trade_context, "event": "auto_trade_result", "action": "order_result",
                             "order_started_at": order_started,
                             "order_completed_at": datetime.datetime.now(UTC).isoformat(),
                             "result": res})
            if isinstance(res, dict) and res.get("spent_dollars"):
                _AUTO_BOUGHT_COST[tk] = _AUTO_BOUGHT_COST.get(tk, 0.0) + res["spent_dollars"]
        except Exception as ex:
            _auto_trade_log({**trade_context, "event": "auto_trade_result", "action": "exception",
                             "order_started_at": order_started,
                             "order_completed_at": datetime.datetime.now(UTC).isoformat(),
                             "error": str(ex)})


# Append-only archive of every distinct ensemble prediction set we receive (the NWP
# runs update only a few times a day, so we de-dupe identical pulls and store one line
# per genuinely new set).  Daily JSONL keeps each file small enough for the 2GB box.
ENS_BACKUP_DIR = os.path.join(DATADIR, "ensemble_history")
_last_ens_sig = None

# Same append-only-when-changed archive for present weather, so the replayer can
# re-apply the rain/fog forecast levers (wx wasn't persisted before 2026-07-02, which
# left every replay running the dry-day fit regardless of actual conditions).
WX_BACKUP_DIR = os.path.join(DATADIR, "wx_history")
_last_wx_sig = None


def backup_wx(wx):
    """Append the present-weather set to data/wx_history/wx_<UTCdate>.jsonl when its
    content differs from the last archived set (obs only change every 5–60 min)."""
    global _last_wx_sig
    try:
        sig = json.dumps(wx, sort_keys=True, default=str)
        if sig == _last_wx_sig:
            return
        os.makedirs(WX_BACKUP_DIR, exist_ok=True)
        now = datetime.datetime.now(UTC)
        path = os.path.join(WX_BACKUP_DIR, f"wx_{now:%Y-%m-%d}.jsonl")
        with open(path, "a") as fh:
            fh.write(json.dumps({"ts_utc": now.isoformat(), "wx": wx},
                                default=str) + "\n")
        _last_wx_sig = sig
    except Exception as e:
        with LOCK:
            STATE["errors"] = [f"wx backup: {e}"]


def backup_ensemble(res):
    """Append the ensemble set to data/ensemble_history/ensemble_<UTCdate>.jsonl, but
    only when its content differs from the last set we archived (Open-Meteo serves the
    same NWP run for hours, so most refreshes are identical)."""
    global _last_ens_sig
    try:
        sig = json.dumps(res, sort_keys=True, default=str)
        if sig == _last_ens_sig:
            return
        os.makedirs(ENS_BACKUP_DIR, exist_ok=True)
        now = datetime.datetime.now(UTC)
        path = os.path.join(ENS_BACKUP_DIR, f"ensemble_{now:%Y-%m-%d}.jsonl")
        with open(path, "a") as fh:
            fh.write(json.dumps({"ts_utc": now.isoformat(), "ensemble": res},
                                default=str) + "\n")
        _last_ens_sig = sig
    except Exception as e:
        with LOCK:
            STATE["errors"] = [f"ensemble backup: {e}"]


def refresh_ensemble():
    """Pull the multi-model ensemble overlay for every station and cache it.
    Slow (19 sequential Open-Meteo calls) and only changes a few times a day, so
    it runs on its own long cadence.  Returns True on a successful refresh."""
    try:
        res = fetch_ensemble.fetch_all(STATIONS, ICAO_TO_TZ)
    except Exception as e:
        with LOCK:
            STATE["errors"] = [f"ensemble: {e}"]
        return False
    if not res:
        with LOCK:
            STATE["errors"] = ["ensemble: all stations failed (likely Open-Meteo 429 "
                               "daily-quota); keeping last cached set"]
        return False
    missing = [ic for ic in STATIONS if ic not in res]
    if missing:
        with LOCK:
            STATE["errors"] = [f"ensemble: {len(missing)} station(s) missing "
                               f"({','.join(missing)}) — partial fetch / quota; "
                               "kept last cached values for those"]
    with LOCK:
        # MERGE, don't replace: a partial fetch (e.g. the tail 429'd) must not blank the
        # stations it skipped — keep their last-known values.
        merged = {**STATE["ensemble"], **res}
        STATE["ensemble"] = merged
        STATE["last_ensemble"] = time.time()
    backup_ensemble(merged)
    return True


def seed_ensemble_from_backup():
    """Load the most recent archived ensemble set (data/ensemble_history/*.jsonl) into
    STATE on startup and return its epoch, or None.  This prevents every dashboard restart
    from immediately firing a fresh 19-call Open-Meteo refresh (the restart storms that, on
    top of the steady poll, exhausted the free daily quota) — and means the ensemble is
    never empty right after a restart."""
    try:
        files = sorted(f for f in os.listdir(ENS_BACKUP_DIR) if f.endswith(".jsonl"))
        if not files:
            return None
        path = os.path.join(ENS_BACKUP_DIR, files[-1])
        with open(path) as fh:
            last = None
            for line in fh:
                if line.strip():
                    last = line
        if not last:
            return None
        rec = json.loads(last)
        ens = rec.get("ensemble") or {}
        if not ens:
            return None
        ts = datetime.datetime.fromisoformat(rec["ts_utc"]).timestamp()
        with LOCK:
            STATE["ensemble"] = ens
            STATE["last_ensemble"] = ts
        global _last_ens_sig                      # don't re-archive an identical set
        _last_ens_sig = json.dumps(ens, sort_keys=True, default=str)
        return ts
    except Exception:
        return None


def refresher_loop():
    # Seed the ensemble from the last archived set FIRST (independent of MADIS, and the
    # deep backfill below can take minutes): a restart re-uses it instead of re-hitting the
    # API, and the overlay is populated immediately.  The next live refresh then fires only
    # once the normal cadence has elapsed since that set (a fresh-enough backup => no
    # immediate re-fetch).
    seeded = seed_ensemble_from_backup()
    last_metar = last_prices = last_positions = 0
    last_ensemble = seeded or 0
    # One deep MADIS backfill to the start of the LST day, so the 5-min line is
    # complete for stations that were not being collected earlier today; after
    # that the cheap MADIS_HOURS window keeps it fresh.
    try:
        refresh_madis(hours_back=_backfill_hours())
    except Exception as e:
        with LOCK:
            STATE["errors"] = [f"backfill: {e}"]
    while True:
        try:
            refresh_madis()
            if time.time() - last_metar >= METAR_REFRESH_SEC:
                if refresh_metar():
                    last_metar = time.time()
                refresh_sixmax()        # 6-hour-max groups update on the METAR cadence
            if time.time() - last_prices >= PRICES_REFRESH_SEC:
                if refresh_prices():
                    last_prices = time.time()
            if time.time() - last_positions >= POSITIONS_REFRESH_SEC:
                if refresh_positions():
                    last_positions = time.time()
            if time.time() - last_ensemble >= ENSEMBLE_REFRESH_SEC:
                if refresh_ensemble():
                    last_ensemble = time.time()
        except Exception as e:
            with LOCK:
                STATE["errors"] = [f"loop: {e}"]
        time.sleep(REFRESH_SEC)


# ── snapshot (Kalshi contracts / cutoffs) ────────────────────────────────────
def load_snapshot():
    try:
        with open(SNAPSHOT) as f:
            return json.load(f)
    except Exception:
        return {"prices": [], "signals": [], "cutoffs": {}}


# ── assemble the API payload ─────────────────────────────────────────────────
def build_payload(windows=None, peaks=None, only=None, now=None):
    """``windows`` maps icao -> (from_hour, to_hour) in LOCAL time (each 0-23 or None),
    restricting which observations that station's fit / Monte-Carlo / predicted high
    use — letting the user drop the stale flat overnight plateau that drags the diurnal
    fit (and can make it read 'already peaked').  It does NOT change the plotted 5-min
    line, the running max, or signals' settlement data — only what the forecast fits.
    ``peaks`` maps icao -> peak wall-clock minutes-after-midnight (e.g. 960 = 4pm local);
    overrides where the diurnal peak is pinned for that station (the 11am-7pm slider)."""
    archive_live_snapshots = now is None and not windows and not peaks and only is None
    windows = windows or {}
    peaks = peaks or {}
    # ``only`` (optional) restricts the expensive per-station work (fit, Monte-Carlo
    # peak sweep, SVG chart) to a subset of icaos — used when a single station's
    # fit-window / peak slider changes so we recompute just that one station instead
    # of all of them.  The returned charts/forecasts/model_markets/surfaced_sweep then
    # cover only ``only``; the client merges them into its cached payload by icao.
    only = set(only) if only else None
    now = now or datetime.datetime.now(UTC)   # replay can inject a past 'now' (no look-ahead)
    now_ts = now.timestamp()
    with LOCK:
        _prune_stale(now)                    # renew the day: drop pre-today points
        raw = {ic: dict(slots) for ic, slots in STATE["raw"].items()}
        metar_raw = {ic: dict(slots) for ic, slots in STATE["metar"].items()}
        six_raw = {ic: dict(slots) for ic, slots in STATE["sixmax"].items()}
        nws_cli_raw = {code: dict(reports) for code, reports in STATE["nws_cli"].items()}
        wx_raw = dict(STATE["wx"])
        ens_raw = dict(STATE["ensemble"])
        last_ensemble = STATE["last_ensemble"]
        live_prices = list(STATE["prices"])
        last_madis = STATE["last_madis"]
        last_sixmax = STATE["last_sixmax"]
        last_prices = STATE["last_prices"]
        errors = list(STATE["errors"])
    refresh_age = round(now_ts - last_madis) if last_madis else None
    prices_age = round(now_ts - last_prices) if last_prices else None

    # 6-hour-max summary: newest group per station + today's high (a hard floor on
    # the daily high, in whole °F).  six_floor_by_series feeds bin elimination; below it
    # is strengthened with the fresher intraday observation floor (5-min + hourly METAR).
    sixmax_table, six_floor_by_series = [], {}
    for ic in STATIONS:
        items = sorted(six_raw.get(ic, {}).items())
        if not items:
            continue
        newest_ep, _ = items[-1]
        day_six_c = max(c for _, c in items)
        six_f = fetch_metar.c2f(day_six_c)
        ser = dash.ICAO_TO_SERIES.get(ic)
        if ser:
            six_floor_by_series[ser] = six_f
        sixmax_table.append({
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "six_f": six_f, "six_c": round(day_six_c, 1),
            "obs_z": datetime.datetime.fromtimestamp(newest_ep, UTC).strftime("%H:%M"),
            "age_sec": round(now_ts - newest_ep),
        })
    sixmax_table.sort(key=lambda x: x["icao"])
    six_age = round(now_ts - last_sixmax) if last_sixmax else None

    # Strengthen each series' bin-elimination floor with the INTRADAY observation floor:
    # the highest whole-°F daily high the raw obs already guarantee (max of the MADIS 5-min
    # and hourly-METAR running maxima, each band-de-rated — see _obs_high_floor).  The 6h
    # synoptic group updates only hourly on the METAR cadence, so on a fast-climbing day the
    # 5-min max clears a bin's whole range well before the synoptic floor catches up; taking
    # the max keeps the strongest floor.  This drives the impossible flag (UI strikeout +
    # auto-exit rule 3 + the guaranteed-win auto-buy) off the freshest observation available.
    for ic in STATIONS:
        madis_max = max(raw[ic].values()) if raw.get(ic) else None
        metar_vals = metar_raw.get(ic) or {}
        metar_max = max(metar_vals.values()) if metar_vals else None
        ser = dash.ICAO_TO_SERIES.get(ic)
        if not ser:
            continue
        obs_floor = _obs_high_floor(madis_max, metar_max, None)  # 6h already merged above
        if obs_floor is None:
            continue
        cur = six_floor_by_series.get(ser)
        six_floor_by_series[ser] = obs_floor if cur is None else max(cur, obs_floor)

    # per-station 5-min series (sorted by time)
    merged = {}
    for ic in STATIONS:
        m = sorted(raw[ic].items())
        if m:
            merged[ic] = m

    # Kalshi quotes come live from the API; fall back to the synced snapshot's
    # prices only if the live fetch hasn't succeeded yet.
    snap = load_snapshot()
    if live_prices:
        snap = {**snap, "prices": live_prices}
    date_for_cuts = now.strftime("%Y-%m-%d")
    high_map, low_map = dash.integer_cutoffs(snap, date_for_cuts)

    # Kalshi's rules identify the settlement source per event.  NWS/ASOS values
    # remain useful intraday proxies but cannot prove a TWC-settled bin impossible.
    # Suppress the old hard-floor conditioning and zero-probability strikeouts
    # after the source change.  Keep the observations visible in a separate panel.
    model_floors = (six_floor_by_series if now.date() <= AUTO_BUY_LAST_VALIDATED_DATE
                    else {})
    settlement_sources = []
    for ic in STATIONS:
        if only is not None and ic not in only:
            continue
        local_date = now.astimezone(ZoneInfo(ICAO_TO_TZ.get(ic, "UTC"))).date()
        event_date = local_date.isoformat()
        series = dash.ICAO_TO_SERIES.get(ic)
        rules = [p for p in snap.get("prices", [])
                 if p.get("series") == series and p.get("event_date") == event_date]
        source = rules[0].get("settlement_source", "unverified") if rules else "unverified"
        climate_id = rules[0].get("climate_id") if rules else None
        if any(p.get("climate_id") != climate_id or
               p.get("settlement_source") != source for p in rules):
            source, climate_id = "conflicting rules", None
        try:
            rule_age = round(now_ts - datetime.datetime.fromisoformat(
                rules[0]["ts_utc"].replace("Z", "+00:00")).timestamp()) if rules else None
        except (KeyError, TypeError, ValueError):
            rule_age = None
        report_today = (nws_cli_raw.get(climate_id) or {}).get(event_date) if climate_id else None
        prior_date = (local_date - datetime.timedelta(days=1)).isoformat()
        report_prior = (nws_cli_raw.get(climate_id) or {}).get(prior_date) if climate_id else None
        # A sampled ASOS/METAR maximum is a proxy, not a settlement floor for TWC.
        madis_high = max(raw.get(ic, {}).values(), default=None)
        six_high = (fetch_metar.c2f(max(six_raw[ic].values()))
                    if six_raw.get(ic) else None)
        proxy_values = [v for v in (madis_high, six_high) if v is not None]
        ticker = rules[0].get("ticker") if rules else None
        settlement_sources.append({
            "icao": ic, "city": dash.CITY.get(ic, ic), "series": series,
            "event_date": event_date, "source": source, "climate_id": climate_id,
            "rule_age_sec": rule_age,
            "rule_url": ("https://api.elections.kalshi.com/trade-api/v2/markets/" + ticker
                         if ticker else None),
            "twc_url": "https://weather.com/kalshi",
            "asos_proxy_high_f": round(max(proxy_values), 1) if proxy_values else None,
            "asos_proxy_obs_age_sec": (round(now_ts - max(raw[ic])) if raw.get(ic) else None),
            "nws_cli_today": (report_today if report_today and
                              report_today.get("fetched_at", 0) <= now_ts else None),
            "nws_cli_previous": (report_prior if report_prior and
                                 report_prior.get("fetched_at", 0) <= now_ts else None),
        })

    # shared x-range across charts
    first = [m[0][0] for m in merged.values()]
    last = [m[-1][0] for m in merged.values()]
    gx0 = min(first) if first else None
    gx1 = (max(last) + dash.HORIZON_SEC) if last else None

    charts, metar_table, fc_map, raw_fc_map, forecasts = [], [], {}, {}, []
    forecast_snapshots = []
    tzoff_s = {}
    fit_default_lo = {}                  # per-station default left edge (8am local, epoch)
    sweep_dists = {}                     # icao -> {peak_wall_min: high_dist} (surfaced sweep)
    local_min_by = {}                    # icao -> current local minutes-after-midnight
    for ic in sorted(merged):
        if only is not None and ic not in only:
            continue                          # single-station update: skip the rest
        pts = [(datetime.datetime.fromtimestamp(ts, UTC), v) for ts, v in merged[ic]]
        obs = [(ts, v) for ts, v in merged[ic]]
        dmax = max(v for _, v in obs); dmin = min(v for _, v in obs)
        hser = dash.ICAO_TO_SERIES.get(ic); lser = dash.ICAO_TO_LOW_SERIES.get(ic)
        high_cuts = sorted(high_map.get(hser, set())) if hser else []
        low_cuts = sorted(low_map.get(lser, set())) if lser else []

        # forecast fit to the 5-min series, bounded by LST midnight so the
        # running-max Monte-Carlo (daily-high distribution) stops at the
        # contract's settlement day-end.
        fc = None
        off = asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0)
        d_lst = datetime.date.fromisoformat(asos_temp.lst_date(ic, now))
        day_end_epoch = (datetime.datetime.combine(
            d_lst + datetime.timedelta(days=1), datetime.time(0, 0))
            - datetime.timedelta(hours=off)).replace(tzinfo=UTC).timestamp()
        # The diurnal daily-high fit only makes sense once the morning ramp has
        # begun: between local midnight and dawn it sees only the overnight minimum
        # and extrapolates a garbage high.  Hold off until 6am LST so no stale /
        # noisy forecast (and no signal built from it) appears overnight.  Use the
        # DST-aware wall clock (the ramp follows the sun), not the LST offset.
        local_now = now.astimezone(ZoneInfo(ICAO_TO_TZ.get(ic, "UTC")))
        tzoff_s[ic] = local_now.utcoffset().total_seconds()   # DST-aware, for bar labels
        awake = local_now.hour >= FORECAST_START_HOUR
        # Cap the daily-high peak search at 6pm local (the high is essentially always
        # in by then) so the predicted high is found at the real afternoon turnover,
        # not at the still-climbing display-horizon edge.
        peak_end_epoch = local_now.replace(
            hour=PEAK_SEARCH_END_HOUR, minute=0, second=0, microsecond=0).timestamp()
        # Fit to BOTH series: the MADIS 5-min cloud (±0.9°F) plus the precise 0.1°C
        # hourly METAR points (±0.09°F).  The precise points anchor the curve and,
        # when one is at/above the running max, give the daily-high peak a tight band.
        fit_pts = [(ts, v) for ts, v in obs]
        fit_hw = [MADIS_HW_F] * len(fit_pts)
        for ep, v in sorted(metar_raw.get(ic, {}).items()):
            fit_pts.append((ep, v)); fit_hw.append(METAR_HW_F)
        full_day_pts = list(fit_pts)
        full_day_hw = list(fit_hw)
        # Fit window (absolute epochs).  Default left edge = 8am local (the stable zone);
        # the user can override per station by dragging the bar.  Right edge open = now.
        # Trims the flat overnight plateau / dawn-edge that destabilise the fit.
        default_lo = local_now.replace(hour=DEFAULT_FIT_START_HOUR, minute=0,
                                       second=0, microsecond=0).timestamp()
        fit_default_lo[ic] = default_lo
        win_lo, win_hi = windows[ic] if ic in windows else (default_lo, None)
        if win_lo is not None or win_hi is not None:
            lo = win_lo if win_lo is not None else float("-inf")
            hi = win_hi if win_hi is not None else float("inf")
            kept = [(pt, hw) for pt, hw in zip(fit_pts, fit_hw) if lo <= pt[0] <= hi]
            fit_pts = [pt for pt, _ in kept]
            fit_hw = [hw for _, hw in kept]
        # Weather-aware forecast (Levers 1 & 2): cap the remaining afternoon rise and
        # widen the band when it is actively raining/foggy.  Only apply a FRESH wx
        # reading (within WX_MAX_AGE_S) — stale rain that has since stopped must not
        # keep suppressing a clearing afternoon.
        wx_now = wx_raw.get(ic)
        wx_state = None
        if wx_now and now_ts - wx_now.get("ts", 0) <= WX_MAX_AGE_S:
            t_f, td_f = wx_now.get("temp"), wx_now.get("dewp")
            spread = (t_f - td_f) if isinstance(t_f, (int, float)) \
                and isinstance(td_f, (int, float)) else None
            wx_state = fetch_metar.classify_wx(
                wx_now.get("wx"), wx_now.get("precip_in"), wx_now.get("visib"),
                spread=spread)
        # Peak time (wall-clock minutes after local midnight) -> seconds since LST
        # midnight, which is what the fit's pinned basis expects.  A user drag overrides;
        # otherwise we use the per-station prior (PEAK_PRIOR_LST_H), converted to the
        # DST-aware wall clock and clamped to the slider's range so the default always
        # sits on a draggable thumb.  Default and override share one conversion path so
        # the model pin and the slider's default thumb agree exactly.
        local_mid = day_end_epoch - 86400.0
        if ic in peaks:
            ph = peaks[ic]                               # user drag wins
        else:
            # Default the pin to the ENSEMBLE peak time when we have it (an independent
            # multi-model forecast of when the high lands); fall back to the static
            # per-station prior until the first ensemble fetch completes (~75s).
            ens_pk = ens_raw.get(ic, {}).get("peak_hr_mean")
            ph = (max(PEAK_SLIDER_LO_MIN, min(PEAK_SLIDER_HI_MIN, round(ens_pk * 60)))
                  if ens_pk is not None else default_peak_wall(ic, tzoff_s[ic]))
        peak_sec = (local_now.replace(hour=ph // 60, minute=ph % 60, second=0,
                                      microsecond=0).timestamp() - local_mid)
        raw_r = (forecast.fit_and_predict(fit_pts, day_end_epoch=day_end_epoch,
                                          halfwidths=fit_hw, peak_end_epoch=peak_end_epoch,
                                          wx_state=wx_state, peak_sec=peak_sec,
                                          rng=random.Random(f"{ic}:main"),
                                          running_max_temps=full_day_pts,
                                          running_max_halfwidths=full_day_hw)
                 if awake and len(fit_pts) >= 6 else None)
        # Completed local-station paths are a live-safe shape prior.  Build this
        # only after the raw fit exists so its as-of time is the exact first
        # forecast point, not wall-clock ``now`` (which could be ahead of a
        # briefly delayed MADIS observation).
        analog_path = None
        if raw_r:
            prior_days = temperature_shape.load_prior_days(
                DATADIR, ic, d_lst, day_end_epoch,
                max_days=ANALOG_MAX_PRIOR_DAYS)
            analog_path = temperature_shape.build_analog_path(
                full_day_pts, prior_days, day_end_epoch,
                asof_epoch=raw_r["line"][0][0], min_days=ANALOG_MIN_PRIOR_DAYS)
        if archive_live_snapshots and raw_r:
            forecast_snapshots.append(make_forecast_snapshot(
                ic, d_lst.isoformat(), now, raw_r, dmax, len(fit_pts)))
        if raw_r:
            raw_fc_map[ic] = {
                "series": hser or "", "event_date": d_lst.isoformat(),
                "line": raw_r.get("line"), "band": raw_r.get("band"),
                "peak_time_epoch": raw_r.get("peak_time_epoch"),
                "predicted_high_f": raw_r.get("predicted_high"),
                "high_ci95_f": raw_r.get("high_ci95"),
                "model": raw_r.get("model"), "high_dist": raw_r.get("high_dist"),
                "fit_inputs": [{"epoch": ep, "temp_f": value, "half_width_f": hw}
                               for (ep, value), hw in zip(fit_pts, fit_hw)],
                "day_max_f": round(dmax, 1),
            }
        r = (apply_selected_forecast_model(raw_r, ic, now, dmax,
                                           analog_path=analog_path,
                                           peak_end_epoch=peak_end_epoch)
             if raw_r else None)
        if r:
            pk = datetime.datetime.fromtimestamp(r["peak_time_epoch"], UTC)
            fc = {"series": hser or "", "line": r["line"], "band": r["band"],
                  "peak_time_epoch": r["peak_time_epoch"],
                  "predicted_high_f": r["predicted_high"],
                  "wx_adj": r.get("wx_adj"),
                  # Exact model inputs are retained for the trade-time replay record;
                  # the live UI continues to consume the compact forecast table below.
                  "fit_inputs": [{"epoch": ep, "temp_f": value, "half_width_f": hw}
                                 for (ep, value), hw in zip(fit_pts, fit_hw)],
                  "fit_window": {"from_epoch": lo, "to_epoch": hi,
                                 "peak_wall_min": ph, "local_time": local_now.strftime("%H:%M"),
                                 "n_obs": len(fit_pts)},
                  "kalman_bias": r.get("kalman_bias"),
                  "analog_prior": r.get("analog_prior")}
            fc_map[ic] = {**fc, "day_max_f": round(dmax, 1),
                          "high_ci95_f": r["high_ci95"],
                          "peak_time_utc": pk.isoformat(),
                          "peak_reached": int(r["peak_reached"]),
                          "n_obs": r["n"], "model": r["model"],
                          "high_dist": r.get("high_dist"),
                          "wx_adj": r.get("wx_adj"),
                          "event_date": d_lst.isoformat()}

        # Surfaced-opportunities peak sweep: re-pin the diurnal peak across SURF_GRID
        # (reusing this station's fit window / weather state — only peak_sec varies, like
        # dragging the peak slider) and keep each setting's daily-high distribution.  Only
        # for awake stations with a usable fit, gated to the tradeable part of the day to
        # bound cost.  The MC is seeded per (station, peak) so identical inputs give
        # identical distributions across polls — the surfaced table only moves on real
        # data updates, not Monte-Carlo noise.
        local_min_by[ic] = local_now.hour * 60 + local_now.minute
        if r and SURF_GATE_LO_MIN <= local_min_by[ic] <= SURF_GATE_HI_MIN:
            dists = {}
            for pm in SURF_GRID:
                ps = (local_now.replace(hour=pm // 60, minute=pm % 60, second=0,
                                        microsecond=0).timestamp() - local_mid)
                raw_rs = forecast.fit_and_predict(
                    fit_pts, day_end_epoch=day_end_epoch, halfwidths=fit_hw,
                    peak_end_epoch=peak_end_epoch, wx_state=wx_state,
                    peak_sec=ps, n_sims=SURF_N_SIMS,
                    rng=random.Random(sum(map(ord, ic)) * 10000 + pm),
                    running_max_temps=full_day_pts,
                    running_max_halfwidths=full_day_hw)
                rs = (apply_selected_forecast_model(raw_rs, ic, now, dmax,
                                                    analog_path=analog_path,
                                                    peak_end_epoch=peak_end_epoch)
                      if raw_rs else None)
                dists[pm] = (rs.get("high_dist") if rs else None) or {}
            sweep_dists[ic] = dists

        obs_age = round(now_ts - obs[-1][0])   # time since last MADIS observation
        hourly = sorted(metar_raw.get(ic, {}).items())   # official hourly METAR overlay
        charts.append({"icao": ic,
                       "svg": dash.build_chart(ic, pts, high_cuts, low_cuts, dmax, dmin,
                                               x_min=gx0, x_max=gx1, fc=fc,
                                               now_ts=now_ts, data_age_sec=obs_age,
                                               hourly_points=hourly,
                                               tz=ZoneInfo(ICAO_TO_TZ.get(ic, "UTC")),
                                               tz_label=ICAO_TO_TZLABEL.get(ic, "Z"),
                                               wx=wx_raw.get(ic), ens=ens_raw.get(ic))})
        last_dt = pts[-1][0]
        metar_table.append({
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "temp_f": round(pts[-1][1], 1),
            "day_max_f": round(dmax, 1), "day_min_f": round(dmin, 1),
            "obs": last_dt.strftime("%H:%M"), "obs_age_sec": obs_age,
            "n_obs": len(obs),
        })

    # Snapshot persistence is deliberately after all model work and only queues
    # immutable baseline results.  The bounded, asynchronous writer cannot delay
    # a trade evaluation or alter the payload used by it.
    if archive_live_snapshots:
        for snapshot in forecast_snapshots:
            queue_forecast_snapshot(snapshot)

    for ic, f in fc_map.items():
        pk = f.get("peak_time_utc", "") or ""
        forecasts.append({
            "icao": ic, "city": dash.CITY.get(ic, ic), "series": f.get("series", ""),
            "kalshi_url": dash.kalshi_url(f.get("series", "")),
            "day_max_f": f.get("day_max_f"),
            "predicted_high_f": f.get("predicted_high_f"),
            "high_ci95_f": f.get("high_ci95_f"),
            "peak_z": pk[11:16] if len(pk) >= 16 else "",
            "peak_reached": f.get("peak_reached", 0),
            "n_obs": f.get("n_obs"), "model": f.get("model", ""),
        })
    forecasts.sort(key=lambda x: x["icao"])

    # Multi-model ensemble peak summary (independent cross-check on our fit).
    # Listed below the model-vs-market table; the per-chart curve overlay is drawn
    # inside each SVG and toggled by the "ensemble" checkbox beside the chart.
    ensemble = []
    for ic in sorted(ens_raw):
        d = ens_raw[ic]
        mh = d.get("peak_hr_mean")
        peak_z = (f"{int(mh):02d}:{int(round((mh - int(mh)) * 60)):02d}"
                  if mh is not None else "")
        ensemble.append({
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "n": d.get("n"),
            "peak_temp_mean": d.get("peak_temp_mean"),
            "peak_temp_sd": d.get("peak_temp_sd"),
            "peak_temp_min": d.get("peak_temp_min"),
            "peak_temp_max": d.get("peak_temp_max"),
            "peak_z": peak_z,                       # local clock HH:MM
            "peak_sd_min": d.get("peak_hr_sd_min"),
            "peak_wall_min": (int(round(mh * 60)) if mh is not None else None),
            # 2026-07-10: the raw curve never reaches the payload, so the auto-buy
            # ensemble-in-bin gate must get its statistic computed HERE (the gate was
            # a silent no-op from 07-07 to 07-10 because _ens_day_high saw no "curve"
            # key and every entry took the missing-curve pass path).
            "ens_day_high": _ens_day_high(d, ic, now_ts=now_ts),
        })
    ens_age = round(now_ts - last_ensemble) if last_ensemble else None

    contracts = dash.build_contracts(snap)
    snap_fc = {ic: {"series": f["series"], "band": f["band"]} for ic, f in fc_map.items()}
    opportunities = dash.build_opportunities({"forecasts": snap_fc}, contracts, date_for_cuts)

    # Model-vs-market: each daily-high bin's model probability (running-max MC)
    # vs the Kalshi-implied probability, grouped by city.
    snap_fc_full = {ic: {"series": f.get("series", ""),
                         "event_date": f.get("event_date", ""),
                         "high_dist": f.get("high_dist"),
                         "predicted_high_f": f.get("predicted_high_f"),
                         "day_max_f": f.get("day_max_f")}
                    for ic, f in fc_map.items()}
    model_markets = dash.build_model_markets(
        {"forecasts": snap_fc_full, "prices": snap.get("prices", [])},
        floors=model_floors)

    # Surfaced-opportunities sweep table: for each tradeable bin (6h-max-possible,
    # priced on Kalshi), the model probability at every swept peak time (parallel to
    # SURF_GRID).  kalshi_p is peak-independent; the client computes edge = model_p −
    # kalshi_p, slices to the chosen sweep interval, and applies the surfacing rule.
    surfaced_sweep = []
    for g in model_markets:
        ic = g.get("icao")
        dists = sweep_dists.get(ic)
        if not dists:
            continue
        lmin = local_min_by.get(ic)
        # Condition each swept distribution on the 6h-max floor (same renormalization
        # build_model_markets applies), so the auto-buy/surfaced probabilities don't
        # keep dead below-floor mass that makes NO on the surviving bins look cheap.
        floor_ser = model_floors.get(g.get("series", ""))
        cond = {pm: dash.condition_dist_floor(dists[pm], floor_ser) for pm in SURF_GRID}
        for row in g.get("rows", []):
            if row.get("impossible") or row.get("kalshi_p") is None:
                continue
            floor, cap = row.get("floor"), row.get("cap")
            model_ps = [round(dash.yes_prob(cond[pm], floor, cap) or 0.0, 4)
                        for pm in SURF_GRID]
            # Magnitude sweep: the same bin evaluated as if the true high runs
            # AUTO_BUY_MAG_SWEEP_F °F above the model (shift the bin down ≡ shift the
            # distribution up).  Auto-buy requires its c-band to hold here too.
            mf = None if floor is None else floor - AUTO_BUY_MAG_SWEEP_F
            mc = None if cap is None else cap - AUTO_BUY_MAG_SWEEP_F
            model_ps_up = [round(dash.yes_prob(cond[pm], mf, mc) or 0.0, 4)
                           for pm in SURF_GRID]
            # Down-shift twin (true high AUTO_BUY_MAG_SWEEP_F °F BELOW the model ≡ shift
            # the bin up).  Auto-buy requires the c-band to hold here too for BELOW bins,
            # whose loss mode is the model over-predicting so the high stalls in the bin.
            df = None if floor is None else floor + AUTO_BUY_MAG_SWEEP_F
            dc = None if cap is None else cap + AUTO_BUY_MAG_SWEEP_F
            model_ps_down = [round(dash.yes_prob(cond[pm], df, dc) or 0.0, 4)
                             for pm in SURF_GRID]
            surfaced_sweep.append({
                "icao": ic, "city": g.get("city", ic), "series": g.get("series", ""),
                "subtitle": row.get("subtitle", ""), "floor": floor, "cap": cap,
                "ticker": row.get("ticker"),
                "kalshi_p": row.get("kalshi_p"), "model_ps": model_ps,
                "model_ps_up": model_ps_up, "model_ps_down": model_ps_down,
                "local_min": lmin,
                "pred_hi": g.get("pred_hi"), "obs_max": g.get("obs_max"),
                # executable quotes (cents) — the auto-buy fee/spread gate prices the
                # actual NO fill (1 − yes_bid), not the mid kalshi_p is built from
                "yes_bid": row.get("yes_bid"), "yes_ask": row.get("yes_ask"),
            })

    # ── Your live Kalshi positions, enriched against the model/market tables ──────────
    # Match each held contract (by ticker) to its model-market bin so the client gets the
    # city, bin, predicted-high distance, and the surfaced-sweep band for the exit-criteria
    # flag — plus quantity, cost, market value and payout in dollars.
    row_by_ticker = {}
    for g in model_markets:
        for row in g.get("rows", []):
            tk = row.get("ticker")
            if tk:
                row_by_ticker[tk] = (g, row)
    positions = []
    ens_by_ic = {e["icao"]: e for e in ensemble}
    current_event_dates = _current_event_dates(now)
    with LOCK:
        raw_positions = list(STATE["positions"])
    for p in raw_positions:
        try:
            if _event_date(p.get("ticker", "")) not in current_event_dates:
                continue
        except (IndexError, KeyError, TypeError, ValueError):
            # A malformed or non-weather portfolio ticker is not a current weather
            # contract and must not appear as an un-enriched row in this table.
            continue
        fp = p["fp"]
        qty = abs(fp)
        side = "YES" if fp > 0 else "NO"
        g = row = None
        match = row_by_ticker.get(p["ticker"])
        if match:
            g, row = match
        kp = row.get("kalshi_p") if row else None         # market-implied YES mid (0..1)
        # current price of the side we hold; NO = 1 − yes.  Falls back to Kalshi's own mark
        # (exposure / qty) when the book is too thin to quote.
        side_price = (kp if side == "YES" else (1 - kp)) if kp is not None else None
        market_value = (qty * side_price) if side_price is not None else p["exposure"]
        # Peak-aware synth-exit status (mirrors evaluate_position_exits rule 2): which
        # regime the station is in, and the exit bar this position's synth rule uses now.
        ic = g.get("icao") if g else None
        peak = (ens_by_ic.get(ic) or {}).get("peak_wall_min")
        lmin = local_min_by.get(ic)
        past_peak = peak is not None and lmin is not None and lmin > peak
        declining = past_peak and _station_declining(ic)
        peak_state = ("post-peak-decline" if declining else
                      "past-peak" if past_peak else
                      "pre-peak" if (peak is not None and lmin is not None) else None)
        positions.append({
            "ticker": p["ticker"],
            "icao": g.get("icao") if g else None,
            "city": g.get("city") if g else None,
            "kalshi_url": g.get("kalshi_url") if g else None,
            "floor": row.get("floor") if row else None,
            "cap": row.get("cap") if row else None,
            "subtitle": row.get("subtitle") if row else "",
            "pred_hi": g.get("pred_hi") if g else None,
            "obs_max": g.get("obs_max") if g else None,
            "side": side,
            "qty": round(qty, 2),
            "cost": round(p["exposure"], 2),               # cost basis of the open position
            "market_value": round(market_value, 2),
            "payout": round(qty * 1.0, 2),                 # gross if the held side settles in-the-money
            "side_price": round(side_price, 4) if side_price is not None else None,
            "peak_state": peak_state,
            # signal-armed stop state (2026-07-07): marks recorded when a model/obs
            # signal armed; the position exits when side_price drops through
            # mark − AUTO_EXIT_STOP_{WEAK,STRONG}
            "arms": {k: round(v, 4)
                     for k, v in _EXIT_ARMS.get(p["ticker"], {}).items()},
        })
    positions.sort(key=lambda x: (x["city"] or "zz", x["floor"] if x["floor"] is not None else 0))

    obs_ages = [now_ts - m[-1][0] for m in merged.values()]
    weather = {ic: _weather_snapshot(wx_raw.get(ic), now_ts=now_ts)
               for ic in merged}
    return {
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "positions": positions,
        "positions_age_sec": (round(now_ts - STATE["last_positions"])
                              if STATE["last_positions"] else None),
        "position_check_age_sec": (round(now_ts - STATE["last_position_check"])
                                   if STATE["last_position_check"] else None),
        "auto_exit_armed": AUTO_EXIT_ARMED,
        "auto_trade_max_forecast_input_age_sec": AUTO_TRADE_MAX_OBSERVATION_AGE_SEC,
        "exit_log": recent_exit_log(),
        "obs_age_sec": round(min(obs_ages)) if obs_ages else None,   # freshest obs
        "refresh_age_sec": refresh_age,                              # poll health
        "refresh_sec": REFRESH_SEC,
        "prices_age_sec": prices_age,                                # Kalshi quote age
        "n_stations": len(merged),
        "tz": {ic: asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0) for ic in merged},  # LST offset, for grouping
        "tzoff_s": tzoff_s,                  # DST-aware UTC offset (s) per station, for fit-bar labels
        "gx0": gx0, "gx1": gx1, "now_ts": now_ts,   # shared chart x-range + now, for fit-bar alignment
        "fit_default_lo": fit_default_lo,            # default bar left edge (8am local) per station
        "errors": errors,
        "charts": charts, "metar": metar_table, "forecasts": forecasts,
        # Replay-only detail; existing display code ignores this additive field.
        "forecast_detail": fc_map,
        "forecast_raw_detail": raw_fc_map,
        "weather": weather,
        "ensemble": ensemble, "ensemble_age_sec": ens_age,
        "contracts": contracts, "opportunities": opportunities,
        "model_markets": model_markets,
        "settlement_sources": settlement_sources,
        "peak_range": PEAK_RANGE_WALL,         # likely daily-high settle window (wall min)
        "peak_prior_lst": PEAK_PRIOR_LST_H,    # per-station default peak (LST hours)
        "default_peak_lst": DEFAULT_PEAK_LST_H,
        "peak_slider_min": PEAK_SLIDER_LO_MIN, "peak_slider_max": PEAK_SLIDER_HI_MIN,
        "surf_grid": SURF_GRID,                # peak wall-minutes swept (surfaced opps)
        "surfaced_sweep": surfaced_sweep,      # per-bin model_p across the sweep
        "sixmax": sixmax_table, "six_age_sec": six_age,
        "n_contracts": len(contracts),
        # When set, this payload covers only these icaos; the client merges it into
        # its cached full payload by icao instead of replacing it wholesale.
        "partial": sorted(only) if only is not None else None,
    }


@app.route("/api/refresh_positions", methods=["POST", "GET"])
def api_refresh_positions():
    """Force an immediate Kalshi positions + quote refresh (the 'refresh' button), so the
    held contracts and their cost/market-value/payout update on demand rather than waiting
    for the poll cadence."""
    pos_ok = refresh_positions()
    px_ok = refresh_prices()
    with LOCK:
        n = len(STATE["positions"])
        age = (round(time.time() - STATE["last_positions"])
               if STATE["last_positions"] else None)
    return jsonify({"ok": pos_ok, "prices_ok": px_ok, "n_positions": n,
                    "positions_age_sec": age})


@app.route("/api/force_exit", methods=["POST"])
def api_force_exit():
    """Liquidate one held contract NOW (bypasses the 10-min sweep + debounce), used to act
    on an explicit operator instruction.  Respects the arm marker: dry-run unless armed."""
    ticker = request.args.get("ticker", "").strip()
    if not ticker:
        return jsonify({"ok": False, "error": "ticker required"}), 400
    with LOCK:
        pos = next((p for p in STATE["positions"] if p.get("ticker") == ticker), None)
    if not pos:
        return jsonify({"ok": False, "error": "no open position for ticker"}), 404
    side = "YES" if pos["fp"] > 0 else "NO"
    _auto_exit_log({"event": "force_exit_request", "ticker": ticker, "side": side, "fp": pos["fp"]})
    done = liquidate_position(ticker, side)
    if AUTO_EXIT_ARMED:
        try:
            refresh_positions()
        except Exception:
            pass
    with LOCK:
        remaining = next((p["fp"] for p in STATE["positions"] if p.get("ticker") == ticker), 0.0)
    return jsonify({"ok": True, "armed": AUTO_EXIT_ARMED, "flat": done, "remaining_fp": remaining})


@app.route("/api/buy", methods=["POST"])
def api_buy():
    """Buy ~$dollars of a contract at market (?ticker=&side=NO|YES&dollars=10).  Dry-run unless
    armed.  A reusable building block toward a full buy feature."""
    ticker = request.args.get("ticker", "").strip()
    side = request.args.get("side", "NO").strip().upper()
    try:
        dollars = float(request.args.get("dollars", "0"))
    except (TypeError, ValueError):
        dollars = 0.0
    if not ticker or side not in ("NO", "YES") or dollars <= 0:
        return jsonify({"ok": False, "error": "need ticker, side=NO|YES, dollars>0"}), 400
    return jsonify(buy_contract(ticker, side, dollars))


@app.route("/api/data")
def api_data():
    # ?win=KDCA:<from_ep>-<to_ep>,...  per-station fit window in absolute unix epochs
    # (blank bound = open).  Epochs are positive so the single '-' separator is safe.
    def _ep(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    windows = {}
    for part in request.args.get("win", "").split(","):
        if ":" not in part:
            continue
        ic, rng = part.split(":", 1)
        a, _, b = rng.partition("-")
        windows[ic] = (_ep(a), _ep(b))
    # ?peak=KSAT:960,...  per-station peak time as wall-clock minutes-after-midnight
    peaks = {}
    for part in request.args.get("peak", "").split(","):
        if ":" not in part:
            continue
        ic, mn = part.split(":", 1)
        try:
            peaks[ic] = max(0, min(1439, int(float(mn))))
        except (TypeError, ValueError):
            continue
    # ?only=KDCA,KSAT  recompute just these stations (single-slider what-if); the
    # client patches the result into its cached payload by icao.
    only = [s for s in request.args.get("only", "").split(",") if s] or None
    # Forecast curves/bands are captured internally for the pre-order replay
    # snapshot, but are not part of the live display payload.  Keeping this
    # archival detail out of the polling response preserves the existing browser
    # payload contract and size while auto-trade_check() still receives it from
    # its direct build_payload() call.
    display_payload = build_payload(windows=windows, peaks=peaks, only=only)
    display_payload.pop("forecast_detail", None)
    display_payload.pop("forecast_raw_detail", None)
    resp = jsonify(display_payload)
    # 2026-07-10: gzip large payloads for faster first load on the dashboard's
    # async /api/data fetch; only worth the CPU above ~50KB, and only if the
    # client advertises gzip support.
    body = resp.get_data()
    if len(body) > 50_000 and "gzip" in request.headers.get("Accept-Encoding", ""):
        gz = gzip.compress(body, compresslevel=6)
        resp = Response(gz, mimetype="application/json")
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(gz))
    return resp


# ════════════════════════════════════════════════════════════════════════════
# Structured JSON APIs — the entire dashboard is reconstructable from these two.
#   GET /api/observations  — the measured data layer: every source, point,
#                            uncertainty, and the present weather.
#   GET /api/forecast      — the model layer.  The dashboard's human tweaks (the
#                            fit-window bar and the peak-time slider) are inputs here,
#                            so any what-if the sliders express is an API call.
# See API.md for full documentation.
# ════════════════════════════════════════════════════════════════════════════
MADIS_DESC = "MADIS HF-ASOS, rolling 5-minute average temperature"
METAR_DESC = "Official routine hourly METAR (whole-°F native; the 0.1°C is re-expressed)"
SIXMAX_DESC = "NWS ASOS 6-hour maximum from the METAR 1xxxx remark; TWC settlement proxy (0.1°C)"
SIXMAX_HW_F = 0.09          # 0.1°C resolution -> ±0.05°C ≈ ±0.09°F


def _req_stations(arg):
    """?station=KDEN,KSAT  → list (default: all currently-collected stations, sorted)."""
    have = [ic for ic in STATIONS if STATE["raw"].get(ic)]
    if not arg:
        return sorted(have)
    want = [s.strip().upper() for s in arg.split(",") if s.strip()]
    return [s for s in want if s in have]


def _hhmm(s):
    """'16' / '16:00' / '16:30' → (h, m).  None for blank / 'now' / 'start' / bad."""
    s = (s or "").strip().lower()
    if not s or s in ("now", "start", "open", "all"):
        return None
    try:
        h, m = (s.split(":", 1) + ["0"])[:2] if ":" in s else (s, "0")
        return (int(h), int(m))
    except ValueError:
        return None


def _per_station_arg(raw, stations):
    """Resolve a value that is EITHER global ('16:00', applies to all requested
    stations) OR a per-station map ('KDEN=19:00,KSAT=15:30') → {icao: rawstr}."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    if "=" in raw:
        out = {}
        for part in raw.split(","):
            if "=" in part:
                ic, v = part.split("=", 1)
                if ic.strip().upper() in stations:
                    out[ic.strip().upper()] = v.strip()
        return out
    return {ic: raw for ic in stations}


def _wall_epoch(local_now, hm):
    """(h, m) wall-clock today in the station's tz → unix epoch."""
    return local_now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).timestamp()


def _lst_context(ic, now):
    """Return (local_now, lst_date, lst_midnight_epoch, lst_offset_h)."""
    off = asos_temp.ICAO_TO_LST_OFFSET.get(ic, 0)
    local_now = now.astimezone(ZoneInfo(ICAO_TO_TZ.get(ic, "UTC")))
    d_lst = datetime.date.fromisoformat(asos_temp.lst_date(ic, now))
    lst_mid = (datetime.datetime.combine(d_lst, datetime.time(0, 0))
               - datetime.timedelta(hours=off)).replace(tzinfo=UTC).timestamp()
    return local_now, d_lst, lst_mid, off


@app.route("/api/observations")
def api_observations():
    """All measured data, per station, with sources + uncertainties + present weather."""
    now = datetime.datetime.now(UTC); now_ts = now.timestamp()
    stations = _req_stations(request.args.get("station"))
    with LOCK:
        _prune_stale()
        raw = {ic: dict(STATE["raw"].get(ic, {})) for ic in stations}
        metar = {ic: dict(STATE["metar"].get(ic, {})) for ic in stations}
        six = {ic: dict(STATE["sixmax"].get(ic, {})) for ic in stations}
        wx = {ic: STATE["wx"].get(ic) for ic in stations}
        last_madis, last_metar, last_six = STATE["last_madis"], STATE["last_metar"], STATE["last_sixmax"]
    firsts = [min(raw[ic]) for ic in stations if raw[ic]]
    lasts = [max(raw[ic]) for ic in stations if raw[ic]]
    gx0 = min(firsts) if firsts else None
    gx1 = (max(lasts) + dash.HORIZON_SEC) if lasts else None

    def series(items, hw):
        return [{"ts_utc": _iso(ep), "epoch": round(ep), "temp_f": round(v, 1)} for ep, v in items]

    out = {}
    for ic in stations:
        m5 = sorted(raw[ic].items()); mh = sorted(metar[ic].items()); sx = sorted(six[ic].items())
        local_now, d_lst, _, off = _lst_context(ic, now)
        dmax = max((v for _, v in m5), default=None)
        dmin = min((v for _, v in m5), default=None)
        w = wx.get(ic); wxblock = None
        if w is not None:
            code = w.get("wx") or ""
            t_f, td_f = w.get("temp"), w.get("dewp")
            spread = (t_f - td_f) if isinstance(t_f, (int, float)) and isinstance(td_f, (int, float)) else None
            wxblock = {
                "raw": w.get("wx"), "english": dash.decode_wx(code) or "dry/clear",
                "is_precip": dash.wx_has_precip(code),
                "precip_in_per_hr": w.get("precip_in"), "visibility_mi": w.get("visib"),
                "temp_f": t_f, "dewpoint_f": td_f, "dewpoint_depression_f": spread,
                "ts_utc": _iso(w["ts"]) if w.get("ts") else None,
                "age_sec": round(now_ts - w["ts"]) if w.get("ts") else None,
            }
        six_c = [c for _, c in sx]
        out[ic] = {
            "icao": ic, "city": dash.CITY.get(ic, ic),
            "timezone": {"lst_offset_h": off, "utc_offset_s": local_now.utcoffset().total_seconds(),
                         "label": ICAO_TO_TZLABEL.get(ic, "Z"), "local_time": local_now.strftime("%H:%M"),
                         "event_date_lst": d_lst.isoformat()},
            "current": ({"temp_f": round(m5[-1][1], 1), "ts_utc": _iso(m5[-1][0]),
                         "age_sec": round(now_ts - m5[-1][0])} if m5 else None),
            "day_max_f": round(dmax, 1) if dmax is not None else None,
            "day_min_f": round(dmin, 1) if dmin is not None else None,
            "sources": {
                "madis_5min": {"description": MADIS_DESC, "uncertainty_half_width_f": MADIS_HW_F,
                               "n": len(m5), "points": series(m5, MADIS_HW_F)},
                "metar_hourly": {"description": METAR_DESC, "uncertainty_half_width_f": METAR_HW_F,
                                 "n": len(mh), "points": series(mh, METAR_HW_F)},
                "sixmax": {"description": SIXMAX_DESC, "uncertainty_half_width_f": SIXMAX_HW_F,
                           "day_six_max_f": fetch_metar.c2f(max(six_c)) if six_c else None,
                           "n": len(sx),
                           "points": [{"ts_utc": _iso(ep), "epoch": round(ep),
                                       "six_c": round(c, 1), "six_f": fetch_metar.c2f(c)} for ep, c in sx]},
            },
            "present_weather": wxblock,
        }
    return jsonify({
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"), "now_ts": now_ts,
        "axis": {"gx0": gx0, "gx1": gx1, "now_ts": now_ts,
                 "note": "gx0..gx1 is the shared chart x-range (earliest obs .. last obs + 5h horizon)"},
        "freshness": {"madis_age_sec": round(now_ts - last_madis) if last_madis else None,
                      "metar_age_sec": round(now_ts - last_metar) if last_metar else None,
                      "sixmax_age_sec": round(now_ts - last_six) if last_six else None},
        "n_stations": len(out), "stations": out,
    })


@app.route("/api/forecast")
def api_forecast():
    """Model predictions + uncertainty per station.  Inputs (all optional) mirror the
    dashboard's human controls:
      station   = KDEN,KSAT            (default: all)
      peak      = 16:00  | KDEN=19:00,KSAT=15:30   (peak time, wall-clock local)
      fit_from  = 08:00 | start | KDEN=06:00       (fit-window start; default 08:00 local)
      fit_to    = now | 17:00 | KDEN=18:00         (fit-window end;   default now)
      n_sims    = 2500                 (Monte-Carlo paths for the high distribution)
    """
    now = datetime.datetime.now(UTC); now_ts = now.timestamp()
    stations = _req_stations(request.args.get("station"))
    peak_arg = _per_station_arg(request.args.get("peak"), stations)
    from_arg = _per_station_arg(request.args.get("fit_from"), stations)
    to_arg = _per_station_arg(request.args.get("fit_to"), stations)
    try:
        n_sims = max(200, min(5000, int(request.args.get("n_sims", "2500"))))
    except (TypeError, ValueError):
        n_sims = 2500
    with LOCK:
        _prune_stale()
        raw = {ic: dict(STATE["raw"].get(ic, {})) for ic in stations}
        metar = {ic: dict(STATE["metar"].get(ic, {})) for ic in stations}
        wx = {ic: STATE["wx"].get(ic) for ic in stations}
        six_all = {ic: dict(STATE["sixmax"].get(ic, {})) for ic in STATIONS}
        live_prices = list(STATE["prices"])
    snap = load_snapshot()
    if live_prices:
        snap = {**snap, "prices": live_prices}
    six_floor_by_series = {}
    for ic, items in six_all.items():
        ser = dash.ICAO_TO_SERIES.get(ic)
        if ser and items:
            six_floor_by_series[ser] = fetch_metar.c2f(max(items.values()))

    fc_full, result = {}, {}
    for ic in stations:
        obs = sorted(raw[ic].items())
        local_now, d_lst, lst_mid, off = _lst_context(ic, now)
        ser = dash.ICAO_TO_SERIES.get(ic, "")
        dmax = max((v for _, v in obs), default=None)
        day_end = lst_mid + 86400.0
        peak_end = local_now.replace(hour=PEAK_SEARCH_END_HOUR, minute=0, second=0, microsecond=0).timestamp()
        # fit points (MADIS 5-min + hourly METAR, each with its measurement half-width)
        fit_pts = [(ep, v) for ep, v in obs]
        fit_hw = [MADIS_HW_F] * len(fit_pts)
        for ep, v in sorted(metar[ic].items()):
            fit_pts.append((ep, v)); fit_hw.append(METAR_HW_F)
        full_day_pts = list(fit_pts)
        full_day_hw = list(fit_hw)
        # fit window — defaults match the dashboard (start 08:00 local, end = now)
        if ic in from_arg:
            fhm = _hhmm(from_arg[ic]); lo = _wall_epoch(local_now, fhm) if fhm else None
        else:
            lo = local_now.replace(hour=DEFAULT_FIT_START_HOUR, minute=0, second=0, microsecond=0).timestamp()
        thm = _hhmm(to_arg[ic]) if ic in to_arg else None
        hi = _wall_epoch(local_now, thm) if thm else None
        lo_e = lo if lo is not None else float("-inf")
        hi_e = hi if hi is not None else float("inf")
        kept = [(p, h) for p, h in zip(fit_pts, fit_hw) if lo_e <= p[0] <= hi_e]
        fit_pts = [p for p, _ in kept]; fit_hw = [h for _, h in kept]
        # peak time (default 15:00 LST = forecast.PEAK_SEC)
        phm = _hhmm(peak_arg.get(ic)) if ic in peak_arg else None
        peak_sec = (_wall_epoch(local_now, phm) - lst_mid) if phm else forecast.PEAK_SEC
        # weather-aware levers (only a FRESH reading)
        w = wx.get(ic); wx_state = None
        if w and now_ts - w.get("ts", 0) <= WX_MAX_AGE_S:
            t_f, td_f = w.get("temp"), w.get("dewp")
            spread = (t_f - td_f) if isinstance(t_f, (int, float)) and isinstance(td_f, (int, float)) else None
            wx_state = fetch_metar.classify_wx(w.get("wx"), w.get("precip_in"), w.get("visib"), spread=spread)
        awake = local_now.hour >= FORECAST_START_HOUR
        inputs = {
            "peak_local": (f"{phm[0]:02d}:{phm[1]:02d}" if phm else "15:00 LST (default)"),
            "fit_from_local": (datetime.datetime.fromtimestamp(lo, ZoneInfo(ICAO_TO_TZ.get(ic, "UTC"))).strftime("%H:%M")
                               if lo else "start"),
            "fit_to_local": (datetime.datetime.fromtimestamp(hi, ZoneInfo(ICAO_TO_TZ.get(ic, "UTC"))).strftime("%H:%M")
                             if hi else "now"),
            "fit_from_ts": round(lo) if lo else None, "fit_to_ts": round(hi) if hi else None,
            "peak_lst_sec": round(peak_sec), "n_obs_in_window": len(fit_pts),
            "wx_lever_active": wx_state is not None,
        }
        base = {"icao": ic, "city": dash.CITY.get(ic, ic), "series": ser,
                "kalshi_url": dash.kalshi_url(ser), "event_date": d_lst.isoformat(),
                "timezone": {"lst_offset_h": off, "utc_offset_s": local_now.utcoffset().total_seconds(),
                             "local_time": local_now.strftime("%H:%M")},
                "obs_max_f": round(dmax, 1) if dmax is not None else None,
                "inputs": inputs}
        if not awake:
            result[ic] = {**base, "status": "no_forecast",
                          "reason": f"before {FORECAST_START_HOUR}am local (overnight fit is unstable)"}
            continue
        if len(fit_pts) < 6:
            result[ic] = {**base, "status": "no_forecast",
                          "reason": f"fewer than 6 observations in the fit window ({len(fit_pts)})"}
            continue
        raw_r = forecast.fit_and_predict(fit_pts, day_end_epoch=day_end, halfwidths=fit_hw,
                                         peak_end_epoch=peak_end, wx_state=wx_state,
                                         peak_sec=peak_sec, n_sims=n_sims,
                                         rng=random.Random(f"{ic}:main"),
                                         running_max_temps=full_day_pts,
                                         running_max_halfwidths=full_day_hw)
        r = apply_selected_forecast_model(raw_r, ic, now, dmax) if raw_r else None
        if r is None:
            result[ic] = {**base, "status": "no_forecast", "reason": "fit failed (singular/insufficient)"}
            continue
        hd = r.get("high_dist") or {}
        hd_i = {int(k): v for k, v in hd.items()}
        stats = None
        if hd_i:
            mean = sum(k * v for k, v in hd_i.items())
            var = sum(v * (k - mean) ** 2 for k, v in hd_i.items())
            p10 = forecast.distribution_quantile(hd_i, 0.10)
            p90 = forecast.distribution_quantile(hd_i, 0.90)
            stats = {"mean_f": round(mean, 2), "std_f": round(var ** 0.5, 2), "p10_f": p10, "p90_f": p90}
        pk = datetime.datetime.fromtimestamp(r["peak_time_epoch"], UTC)
        result[ic] = {
            **base, "status": "ok",
            "prediction": {
                "predicted_high_f": r["predicted_high"], "high_ci95_f": r["high_ci95"],
                "peak_time": {"ts_utc": pk.isoformat(),
                              "local": pk.astimezone(ZoneInfo(ICAO_TO_TZ.get(ic, "UTC"))).strftime("%H:%M"),
                              "reached": bool(r["peak_reached"])},
                "model": r["model"], "sigma_f": r["sigma"], "rho1": r["rho1"],
                "kalman_bias": r.get("kalman_bias"),
                "wx_adjustment": r.get("wx_adj"),
            },
            "curve": [{"ts_utc": _iso(t), "temp_f": v} for t, v in r["line"]],
            "band_95": [{"ts_utc": _iso(t), "lo_f": lo_, "hi_f": hi_} for t, lo_, hi_ in r["band"]],
            "high_distribution": {str(k): v for k, v in sorted(hd_i.items())},
            "high_distribution_stats": stats,
        }
        fc_full[ic] = {"series": ser, "event_date": d_lst.isoformat(), "high_dist": hd,
                       "predicted_high_f": r["predicted_high"], "day_max_f": round(dmax, 1) if dmax is not None else None}

    # attach the model-vs-market bins (model prob vs live Kalshi prob + edge), per station
    mm = dash.build_model_markets({"forecasts": fc_full, "prices": snap.get("prices", [])},
                                  floors=(six_floor_by_series
                                          if now.date() <= AUTO_BUY_LAST_VALIDATED_DATE else {}))
    mm_by_ic = {g["icao"]: g for g in mm}
    for ic, res in result.items():
        g = mm_by_ic.get(ic)
        if not g:
            res["market"] = None
            continue
        res["market"] = {
            "series": g["series"], "kalshi_url": g["kalshi_url"],
            "six_floor_f": g.get("six_floor_f"),
            "bins": [{"label": r_["subtitle"], "floor": r_["floor"], "cap": r_["cap"],
                      "model_p": r_["model_p"], "kalshi_p": r_["kalshi_p"], "edge": r_["misprice"],
                      "impossible": r_["impossible"], "kalshi_yes_bid_c": r_["yes_bid"],
                      "kalshi_yes_ask_c": r_["yes_ask"], "ticker": r_["ticker"], "volume": r_["volume"]}
                     for r_ in g["rows"]],
        }
    return jsonify({
        "now": now.strftime("%Y-%m-%d %H:%M:%S UTC"), "now_ts": now_ts, "n_sims": n_sims,
        "inputs_help": "peak / fit_from / fit_to are wall-clock LOCAL HH:MM; pass one value for "
                       "all stations or a per-station map like KDEN=19:00,KSAT=15:30.",
        "n_stations": len(result), "stations": result,
    })


HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Weather Live (5-min)</title>
<style>
  *{box-sizing:border-box}
  body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;
    background:#0d1117;color:#c9d1d9;margin:0;padding:8px 10px;font-size:12px;line-height:1.35}
  .sec{color:#6e7681;margin:14px 0 3px;font-size:10px;font-weight:600;letter-spacing:0.6px;
    text-transform:uppercase}
  .header{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
  .dim{color:#8b949e}.yes{color:#3fb950}.no{color:#f85149}.warn{color:#d29922}
  .legend{color:#6e7681;font-size:11px;margin:3px 0}.legend b{font-weight:600}
  .chart-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(440px,1fr));gap:12px}
  .chart-grid svg{width:100%;height:auto}
  table{border-collapse:collapse;width:100%;font-size:11px;margin-top:3px}
  th{background:transparent;color:#6e7681;padding:2px 6px;text-align:right;border-bottom:1px solid #21262d;
    white-space:nowrap;font-weight:500}
  th.txt,td.txt{text-align:left} td{padding:2px 6px;border-bottom:1px solid #161b22;text-align:right;white-space:nowrap}
  tr:hover td{background:#12161c}
  details summary{cursor:pointer}
  details summary::-webkit-details-marker{color:#6e7681}
  .fresh{color:#3fb950;font-weight:bold}.stale{color:#f85149;font-weight:bold}
  .ens-tog{display:block;font-size:0.72em;color:#f778ba;margin-top:2px;cursor:pointer;user-select:none}
  .ens-tog input{vertical-align:middle;margin-right:3px;accent-color:#f778ba}
  .ens-tog.dim{color:#6e7681;cursor:default}
  #ftable td a{color:#fff;text-decoration:none}
  .mm-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:8px}
  .mm-card{padding:4px 0;background:transparent}
  .mm-h{display:flex;justify-content:space-between;align-items:baseline;gap:4px;min-width:0;margin-bottom:2px}
  .mm-h b,.mm-h .dim{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .mm-h a{color:#fff;text-decoration:none}.mm-h a:hover{text-decoration:underline}
  table.mm-t{width:100%;table-layout:fixed;margin-top:2px;font-size:11px}
  table.mm-t th{padding:2px 3px;overflow-wrap:anywhere}
  table.mm-t td{padding:2px 3px;overflow:hidden;text-overflow:ellipsis}
  table.mm-t th:first-child,table.mm-t td:first-child{width:29%;text-align:left}
  table.mm-t th:not(:first-child),table.mm-t td:not(:first-child){width:17.75%}
  table.mm-t tr.mm-buy td{background:#10301c;color:#3fb950;font-weight:bold}
  table.mm-t tr.mm-sell td{background:#3a1418;color:#f85149;font-weight:bold}
  #surfaced tr.mm-buy td{background:#10301c;color:#3fb950;font-weight:bold}
  #surfaced tr.mm-sell td{background:#3a1418;color:#f85149;font-weight:bold}
  #surfaced tr.mm-buy:hover td{background:#15431f;box-shadow:inset 0 0 0 9999px rgba(63,185,80,0.08)}
  #surfaced tr.mm-sell:hover td{background:#511a20;box-shadow:inset 0 0 0 9999px rgba(248,81,73,0.08)}
  #surfaced tbody tr:hover td{background:#161b22}      /* grey (non-surfaced) row hover */
  #surfaced td a{color:inherit;text-decoration:underline;cursor:pointer}
  /* sort toggle above the surfaced table */
  .surf-sort{font-size:0.8em;color:#8b949e;margin:0 0 4px}
  .surf-sort a{color:#58a6ff;text-decoration:none;cursor:pointer;padding:1px 6px;border-radius:4px}
  .surf-sort a.on{background:#1f6feb;color:#fff}
  .loc-flash{outline:2px solid #58a6ff;outline-offset:3px;border-radius:4px}
  /* current-positions tracker (above the surfaced table) */
  .pos-add{display:flex;gap:6px;align-items:center;margin:0 0 6px;font-size:11px;flex-wrap:wrap}
  .pos-add select,.pos-add input{background:#0d1117;color:#c9d1d9;border:1px solid #30363d;
    border-radius:4px;padding:2px 5px;font-size:1em}
  .pos-add button{background:#1f6feb;color:#fff;border:0;border-radius:4px;padding:3px 10px;
    cursor:pointer;font-size:1em}
  .pos-add button:hover{background:#388bfd}
  #positions td a{color:#58a6ff;text-decoration:underline;cursor:pointer}
  #positions tr.pos-warn td{background:#3a3411;color:#e3b341}   /* exit-criteria not met */
  #positions tr.pos-warn td a{color:#f0c674}
  #positions tbody tr:hover td{background:#161b22}
  #positions tr.pos-warn:hover td{background:#46400f}
  /* auto-exit log panel under the positions table */
  #exitlog-wrap{margin:6px 0 4px}
  .exitlog-sum{cursor:pointer;color:#c9d1d9;font-size:0.9em;font-weight:bold}
  #exitlog{font-size:0.8em;margin-top:4px}
  #exitlog th,#exitlog td{padding:2px 8px}
  #exitlog td{font-family:monospace;color:#8b949e}
  #exitlog tr.ex-fill td{color:#3fb950}            /* filled order / flat */
  #exitlog tr.ex-trig td{color:#e3b341}            /* trigger / request */
  #exitlog tr.ex-warn td{color:#f85149}            /* errors / capped / no-liquidity */
  #exitlog tr.ex-dry td{color:#6e7681}             /* dry-run */
  #exitlog tr.ex-buy td{color:#58a6ff}             /* auto-buy placed / order */
  #pos-refresh{background:#21262d;color:#c9d1d9;border:0;border-radius:3px;padding:3px 8px;
    cursor:pointer;font-size:11px;align-self:center}
  #pos-refresh:hover{background:#30363d}
  #pos-refresh:disabled{background:#161b22;color:#6e7681;cursor:default}
  /* locations grouped by time zone; two per row, each = chart + bins table */
  .tz-head{color:#6e7681;font-size:10px;font-weight:600;letter-spacing:0.5px;text-transform:uppercase;
           margin:12px 0 3px;padding-bottom:2px}
  .loc-grid{display:flex;flex-wrap:wrap;gap:12px}
  .loc-cell{display:flex;gap:8px;flex:0 1 calc(50% - 6px);min-width:0;align-items:stretch;
            padding-bottom:6px;margin-bottom:4px}
  /* while the model is recomputing after a slider drag: dim the whole grid and
     block all pointer input so sliders can't be dragged mid-calculation */
  #loc-rows.recalc{opacity:.4;pointer-events:none;filter:grayscale(1);transition:opacity .1s}
  #loc-rows.recalc::after{content:"recalculating model…";position:sticky;top:4px;
    display:block;text-align:center;color:#bc8cff;font-family:monospace;font-size:11px;
    pointer-events:none}
  .loc-chart{display:flex;flex:0 1 52%;min-width:0;flex-direction:column}
  .loc-chart svg{width:100%;height:auto;flex:1 1 auto;min-height:0}
  .loc-mm{flex:1 1 48%;min-width:0;overflow:hidden}
  @media (max-width:1100px){
    .loc-cell{flex-basis:100%}
  }
  /* "likely daily-high settle window" caption under each chart */
  .peakrange{font-size:9px;color:#8b949e;font-family:monospace;margin:3px 0 0 38px;width:342px}
  .peakrange b{color:#d2a8ff}
  /* per-station ensemble peak summary, below each model-vs-market table */
  .enscap{font-size:9px;color:#8b949e;font-family:monospace;margin:6px 0 0;
    padding-top:5px;border-top:1px dashed #21262d}
  .enscap b{color:#f778ba}
  /* per-station fit-window range bar (dual thumb over local hours 0-24) */
  .fitbar{position:relative;height:26px;width:342px;margin:1px 0 0 38px}
  .fitbar .fb-track{position:absolute;left:0;right:0;top:8px;height:4px;background:#21262d;border-radius:2px}
  .fitbar .fb-fill{position:absolute;top:8px;height:4px;background:#1f6feb;border-radius:2px}
  .fitbar .fb-now{position:absolute;top:4px;height:12px;width:1px;background:#8b949e;opacity:0.8}
  /* width/left compensate for the browser thumb inset so thumb centres span [0,100%] */
  .fitbar input[type=range]{position:absolute;left:-5px;top:2px;width:calc(100% + 10px);
    height:16px;margin:0;-webkit-appearance:none;appearance:none;background:transparent;pointer-events:none}
  .fitbar input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;pointer-events:auto;
    width:10px;height:16px;border-radius:2px;background:#58a6ff;border:1px solid #0d1117;cursor:ew-resize}
  .fitbar input[type=range]::-moz-range-thumb{pointer-events:auto;width:10px;height:16px;
    border:1px solid #0d1117;border-radius:2px;background:#58a6ff;cursor:ew-resize}
  .fitbar .fb-lab{position:absolute;top:13px;left:0;width:100%;text-align:center;
    font-size:8px;color:#8b949e;font-family:monospace}
  /* per-station peak-time slider (11am-7pm local), under the bins table */
  .peakbar{display:flex;align-items:center;gap:6px;margin:8px 0 0;
    font-size:9px;color:#8b949e;font-family:monospace}
  .peakbar input[type=range]{flex:0 0 150px;height:14px;accent-color:#bc8cff}
  .peakbar .pk-lab{color:#bc8cff;font-weight:bold}
  /* Robust market-following opportunity sweep */
  .surf-controls{display:flex;flex-wrap:wrap;gap:12px 20px;align-items:flex-end;
    margin:4px 0 4px;padding:4px 0}
  .surf-controls .ctl{display:flex;flex-direction:column;gap:2px}
  .surf-controls .ctl > span{color:#6e7681;font-size:10px}
  .surf-controls .ctl b{color:#c9d1d9}
  /* two-ended (dual-thumb) range slider — same overlay trick as the fit-window bar:
     the <input> track is pointer-transparent so only the 10px thumbs grab. */
  .dual{position:relative;height:20px;width:220px;margin-top:2px}
  .dual .dl-track{position:absolute;left:0;right:0;top:8px;height:4px;background:#21262d;border-radius:2px}
  .dual .dl-fill{position:absolute;top:8px;height:4px;background:#1f6feb;border-radius:2px}
  .dual input[type=range]{position:absolute;left:-6px;top:2px;width:calc(100% + 12px);
    height:16px;margin:0;-webkit-appearance:none;appearance:none;background:transparent;pointer-events:none}
  .dual input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;pointer-events:auto;
    width:12px;height:16px;border-radius:2px;background:#58a6ff;border:1px solid #0d1117;cursor:ew-resize}
  .dual input[type=range]::-moz-range-thumb{pointer-events:auto;width:12px;height:16px;
    border:1px solid #0d1117;border-radius:2px;background:#58a6ff;cursor:ew-resize}
  /* tiny per-location peak-sweep slider, inside the surfaced table */
  .swmini{position:relative;height:24px;width:118px;margin:0 auto}
  .swmini .dl-track{position:absolute;left:0;right:0;top:6px;height:3px;background:#21262d;border-radius:2px}
  .swmini .dl-fill{position:absolute;top:6px;height:3px;background:#f778ba;border-radius:2px}
  .swmini input[type=range]{position:absolute;left:-5px;top:1px;width:calc(100% + 10px);height:13px;
    margin:0;-webkit-appearance:none;appearance:none;background:transparent;pointer-events:none}
  .swmini input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;pointer-events:auto;width:9px;
    height:13px;border-radius:2px;background:#f778ba;border:1px solid #0d1117;cursor:ew-resize}
  .swmini input[type=range]::-moz-range-thumb{pointer-events:auto;width:9px;height:13px;
    border:1px solid #0d1117;border-radius:2px;background:#f778ba;cursor:ew-resize}
  .swmini .sw-lab{position:absolute;top:12px;left:0;width:100%;text-align:center;font-size:8px;
    color:#8b949e;font-family:monospace}
  .surf-controls .knobs{display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap}
  .surf-controls .knobs label{color:#6e7681;font-size:10px;display:flex;flex-direction:column;gap:1px}
  .surf-controls .knobs input{width:56px;background:#0d1117;color:#c9d1d9;border:1px solid #30363d;
    border-radius:3px;padding:1px 3px;font-family:inherit}
  .surf-controls a.rst{color:#58a6ff;font-size:10px;text-decoration:underline;cursor:pointer}
  table.mm-t td.txt{white-space:normal}
  table.mm-t td.txt a{color:#fff;text-decoration:none}
  /* bins ruled out by the 6-hour-max floor: struck through + greyed, never flagged */
  table.mm-t tr.mm-imp td,#surfaced tr.mm-imp td{color:#484f58;text-decoration:line-through;
    background:#0b0f14;font-weight:normal}
  /* City selector — a crude US map: timezone sets the column (Pacific left → Eastern
     right), latitude the height (north higher).  Click a box to show/hide that
     station's chart below.  Selected = blue, deselected = grey. */
  .citymap-cols{display:flex;width:80vw;margin:4px auto 2px;color:#6e7681;font-size:10px;
    text-transform:uppercase;letter-spacing:0.4px}
  .citymap-cols span{flex:1;text-align:center;cursor:pointer;padding:2px 0;border-radius:3px}
  .citymap-cols span:hover{background:#161b22;color:#c9d1d9}   /* click a region to toggle its column */
  .citymap{position:relative;width:80vw;margin:0 auto 6px}     /* 80% of viewport, centered */
  /* boxes are content-height and floated to the top of each column (latitude only sets
     order within a column, not absolute height), so the map packs tightly. */
  .citybox{position:absolute;box-sizing:border-box;width:18%;padding:4px 8px;border-radius:4px;
    border:0;background:#12161c;cursor:pointer;font-size:11px;
    display:flex;flex-direction:column;justify-content:center;gap:2px;overflow:hidden;
    transition:background .12s}
  .citybox:hover{background:#1a222c}
  .citybox.off{background:transparent;color:#6e7681}
  .citybox.off:hover{background:#161b22}
  /* station name: compact sans, wraps on long names */
  .citybox .cb-city{font-weight:500;font-size:1.35em;
    line-height:1.1;white-space:normal;overflow-wrap:break-word;color:#c9d1d9}
  .citybox.off .cb-city{color:#8b949e}
  /* MADIS-max · pred · 6hr-max detail line inside each box */
  .citybox .cb-info{font-size:0.85em;line-height:1.3;color:#8b949e}
  .citybox .cb-info .mx{color:#f0883e}.citybox .cb-info .pr{color:#bc8cff}.citybox .cb-info .sx{color:#f0883e}
  .citybox.off .cb-info,.citybox.off .cb-info span{color:#6e7681}
  .statusbar{display:flex;gap:14px;align-items:center;flex-wrap:wrap;font-size:11px;color:#8b949e;
    padding:4px 0;border-bottom:1px solid #21262d;margin-bottom:2px}
  .statusbar .app{color:#c9d1d9;font-weight:600;font-size:12px}
  .source-alert{padding:7px 9px;margin:6px 0;border:1px solid #9e6a03;
    border-radius:4px;background:#332306;color:#f0d58a;font-size:11px}
  .source-alert a{color:#f0d58a}
  .badge{padding:1px 6px;border-radius:3px;font-size:10px;font-weight:600;text-transform:uppercase;
    letter-spacing:0.3px}
  .badge.armed{background:#3a1418;color:#f85149}
  .badge.dry{background:#161b22;color:#8b949e}
</style></head><body>
<div class="statusbar">
  <span class="app">weather-live</span>
  <span class="dim" id="status">loading…</span>
</div>
<div class="source-alert">Kalshi's current daily-temperature rules cite The Weather Company.
  The airport readings below are intraday proxies. They are not the final daily value,
  and current bins are no longer marked impossible from those readings.
  Automatic entry is enabled under the fixed controls below; this remains uncalibrated research.</div>
<div class="sec">Settlement source and proxy <span class="dim" id="source-meta"></span></div>
<p class="dim">Kalshi rule source is read from each event. The Weather Company's
  <a href="https://weather.com/kalshi" target="_blank" rel="noopener">Daily Climate page</a>
  is the publication to inspect for final values. NWS CLI is a public comparison source;
  ASOS is a live airport proxy. A published value can still be revised.</p>
<table id="source-table"><thead><tr>
  <th class="txt">City / event</th><th>Kalshi rule</th><th>ASOS high so far</th>
  <th>NWS CLI today</th><th>NWS CLI prior day</th><th>TWC daily</th>
</tr></thead><tbody></tbody></table>

<div class="sec">Cities <span class="dim" id="citymap-meta"></span>
  <a href="#" id="map-all" style="text-transform:none;font-weight:400">all</a> /
  <a href="#" id="map-none" style="text-transform:none;font-weight:400">none</a></div>
<div class="citymap-cols" id="citymap-cols" title="click a region to show/hide all its cities">
  <span data-col="0">Pacific</span><span data-col="1">Mountain</span><span data-col="2">Central W</span><span data-col="3">Central E</span><span data-col="4">Eastern</span></div>
<div class="citymap" id="citymap"></div>

<div class="sec">Positions <span class="dim" id="pos-meta"></span></div>
__CRITERIA__
<div class="surf-controls">
  <div class="ctl"><span>Exit band <b id="pe-c-lab"></b></span>
    <input type="range" id="pe-c" min="0" max="50" step="1" title="model band must stay one-sided below c% (NO) / above 100−c% (YES)"></div>
  <div class="ctl"><span>Min |bin dist| <b id="pe-d-lab"></b></span>
    <input type="range" id="pe-d" min="0" max="6" step="0.5" title="predicted high must stay this far (°F) from the bin"></div>
  <button id="pos-refresh" title="re-fetch your Kalshi positions & live prices now">⟳ refresh</button>
  <a class="rst" id="pe-reset">reset</a>
</div>
<table id="positions"><thead><tr>
  <th class="txt">Location</th><th>Bin</th><th>Side</th>
  <th title="current price ¢ / entry price ¢ + gain ¢ (current − entry); current & gain green when up, red when down">Price</th>
  <th title="contracts held">Qty</th>
  <th title="cost basis of the open position">Cost</th>
  <th title="current market value (qty × live price of the held side)">Mkt val</th>
  <th title="gross payout if the held side settles in-the-money (qty × $1)">Payout</th>
  <th title="model probability band over the peak sweep">Model (sweep)</th>
  <th title="distance from predicted high to the bin">Bin dist</th>
  <th title="peak-aware synth exit: pre-peak / past peak / post-peak with confirmed obs decline (relaxed exit bar)">Peak</th>
  <th title="exit criteria: c% band one-sided AND |bin dist|>threshold">Exit?</th>
</tr></thead><tbody></tbody></table>
<details id="exitlog-wrap"><summary class="exitlog-sum">Action log <span class="dim" id="exitlog-meta"></span></summary>
  <table id="exitlog"><thead><tr><th>Time</th><th>Event</th><th class="txt">Contract</th><th class="txt">Detail</th></tr></thead><tbody></tbody></table>
</details>

<div class="sec" title="Only opportunities that follow the market's favored side, survive the model sensitivity sweeps, and agree with the independent ensemble are shown. Green=buy YES, red=buy NO.">Robust market-following opportunities <span class="dim" id="surf-meta"></span></div>
<details class="legend" open><summary><b>Opportunity surface criteria</b></summary>
<p>A contract appears only when every rule below passes:</p>
<ul>
  <li><b>Decision window:</b> station-local time is 12:00–19:00 and time to the ensemble peak is under 2.5 hours.</li>
  <li><b>Follow the market:</b> YES is favored when the YES midpoint is at least 50%; otherwise NO is favored.</li>
  <li><b>Market confirmation:</b> the executable favored side costs at least {AUTO_TRADE_MIN_SIDE_PRICE_CENTS}¢.</li>
  <li><b>Robust net edge:</b> after the executable ask and estimated taker fee, the favored side keeps at least <span id="surf-gap-rule">{AUTO_TRADE_MIN_ROBUST_GAP_CENTS}</span> percentage points of model edge at every selected peak-time setting and under both +{AUTO_BUY_MAG_SWEEP_F}°F and −{AUTO_BUY_MAG_SWEEP_F}°F magnitude shifts.</li>
  <li><b>Minimum payoff:</b> the maximum profit after estimated fees is at least <span id="surf-profit-rule">{AUTO_TRADE_MIN_PROFIT_CENTS}¢</span> per contract.</li>
  <li><b>Independent agreement:</b> the ensemble-mean high selects the same side using half-degree rounding boundaries. Live auto-entry additionally requires the hybrid and ensemble projected highs to be within {AUTO_TRADE_MAX_ENSEMBLE_DISTANCE_F:.1f}°F.</li>
  <li><b>Fail closed:</b> missing executable quotes, market, ensemble, peak-sweep, or magnitude-sweep data rejects the opportunity.</li>
</ul>
<p><b>Research signal, not calibrated odds.</b> Fees are estimated with Kalshi's standard taker-fee formula and can differ because of rounding or fee changes. Check book depth, settlement source, and data freshness before considering a trade.</p>
</details>
<div class="surf-controls">
  <div class="ctl"><span>Minimum robust gap <b id="surf-gap-lab">{AUTO_TRADE_MIN_ROBUST_GAP_CENTS} points</b></span>
    <input type="range" id="surf-gap" min="-2" max="10" step="1" value="{AUTO_TRADE_MIN_ROBUST_GAP_CENTS}"
      title="minimum model win probability minus executable cost and estimated fee across every stress scenario, in percentage points"></div>
  <div class="ctl"><span>Minimum profit <b id="surf-profit-lab">{AUTO_TRADE_MIN_PROFIT_CENTS}¢</b></span>
    <input type="range" id="surf-profit" min="-2" max="10" step="1" value="{AUTO_TRADE_MIN_PROFIT_CENTS}"
      title="minimum maximum profit after estimated fees, in cents per contract"></div>
</div>
<div class="surf-sort">Sort: <a id="sort-edge" onclick="setSurfSort('edge')">edge</a>
  <a id="sort-tz" onclick="setSurfSort('tz')">tz</a></div>
<table id="surfaced"><thead><tr>
  <th class="txt">Location</th><th title="time zone">TZ</th>
  <th class="txt" title="per-location peak sweep window — defaults to ensemble peak ±1sd">Sweep</th>
  <th title="time to ensemble predicted peak (h), floored at 0">TTP</th>
  <th class="txt">Bin</th><th>Side</th><th title="executable ask for the selected side">Cost</th>
  <th title="model probability over the peak sweep">Model</th><th title="worst-case model win probability minus executable cost and estimated fee">Net edge</th>
</tr></thead><tbody></tbody></table>

<div class="sec" title="5-min temperature chart and Kalshi bins. A bin is highlighted only when it passes every opportunity surface criterion above.">By location <span class="dim" id="mm-meta"></span></div>
<div id="loc-rows"></div>

<div class="sec" title="Open-Meteo multi-model ensemble (GFS/ICON/ECMWF/GEM). Peak timing/shape check, not absolute level.">Ensemble peak <span class="dim" id="ens-meta"></span></div>
<table id="etable"><thead><tr>
  <th class="txt">City</th><th>Peak °F (μ±σ)</th><th>Range °F</th>
  <th>Peak (local)</th><th>±σ</th><th>N</th>
</tr></thead><tbody></tbody></table>

<div class="sec">Latest obs <span class="dim" id="metar-meta"></span></div>
<table id="mtable"><thead><tr>
  <th class="txt">City</th><th>Stn</th><th>Temp °F</th><th>MADIS max</th><th>Day min</th>
  <th>Obs (Z)</th><th>Age</th><th>n</th>
</tr></thead><tbody></tbody></table>

<div class="sec" title="± is 1.96 times the model's pointwise standard error at its selected peak, not a validated daily-high coverage interval; ✓ peaked = predicted peak time passed.">Predicted high <span class="dim" id="fcast-meta"></span></div>
<table id="ftable"><thead><tr>
  <th class="txt">City</th><th>Series</th><th title="settles">5min max °F</th><th>Pred °F</th>
  <th>±1.96 SE</th><th>Peak (Z)</th><th>Status</th><th>n</th><th class="txt">Model</th>
</tr></thead><tbody></tbody></table>

<script>
let DATA={};
const $=id=>document.getElementById(id);
// City-map selection controls (the map IS the selector now).
$('map-all').onclick=e=>{ e.preventDefault(); setAllSel(true); renderCityMap(); renderForecasts(); renderLocations(); };
$('map-none').onclick=e=>{ e.preventDefault(); setAllSel(false); renderCityMap(); renderForecasts(); renderLocations(); };
$('citymap').addEventListener('click',e=>{
  const box=e.target.closest('.citybox'); if(!box) return;
  const ic=box.dataset.ic; setSel(ic,!isSel(ic));
  renderCityMap(); renderForecasts(); renderLocations();
});
// Click a region header (Pacific/Mountain/Central W/Central E/Eastern) to toggle that
// whole column: if all its cities are shown, hide them all; otherwise show them all.
$('citymap-cols').addEventListener('click',e=>{
  const sp=e.target.closest('span'); if(!sp||sp.dataset.col==null) return;
  const col=+sp.dataset.col, colIcs=Object.keys(GEO).filter(ic=>VCOL[ic]===col);
  const allOn=colIcs.every(isSel);
  colIcs.forEach(ic=>setSel(ic,!allOn));
  renderCityMap(); renderForecasts(); renderLocations();
});
function fmtAge(s){ if(s==null) return '?'; return s<90?s+'s':Math.round(s/60)+'m'; }
function renderSettlementSources(){
  const rows=DATA.settlement_sources||[], tb=$('source-table').querySelector('tbody');
  const cli=r=>r&&r.high_f!=null
    ?`<a href="${r.url}" target="_blank" rel="noopener" title="NWS issued ${r.issued_at||'unknown'}">${r.high_f}°</a> <span class="dim">${r.coverage==='full_day'?'full day':'partial'} · ${r.date}</span>`
    :'<span class="dim">—</span>';
  tb.innerHTML=rows.map(r=>{
    const rules=r.rule_url?` <a href="${r.rule_url}" target="_blank" rel="noopener">rules</a>`:'';
    const rule=r.source==='The Weather Company'?'TWC':r.source;
    const proxy=r.asos_proxy_high_f==null?'—':`${r.asos_proxy_high_f}° <span class="dim">${r.asos_proxy_obs_age_sec==null?'':fmtAge(r.asos_proxy_obs_age_sec)+' obs age'}</span>`;
    const stale=r.rule_age_sec!=null&&r.rule_age_sec>900
      ?` <span class="stale" title="Kalshi rule row last refreshed ${fmtAge(r.rule_age_sec)} ago">stale</span>`:'';
    return `<tr><td class="txt">${r.city} <span class="dim">${r.event_date}</span>${rules}</td>`
      +`<td>${rule}${r.climate_id?' <span class="dim">'+r.climate_id+'</span>':''}${stale}</td>`
      +`<td>${proxy}</td><td>${cli(r.nws_cli_today)}</td><td>${cli(r.nws_cli_previous)}</td>`
      +`<td><a href="${r.twc_url}" target="_blank" rel="noopener">view report</a></td></tr>`;
  }).join('');
  $('source-meta').textContent=`— ${rows.filter(r=>r.source==='The Weather Company').length}/${rows.length} current rules identified`;
}
function renderStatus(){
  const o=DATA.obs_age_sec;            // time since newest MADIS observation
  const oCls=o==null?'dim':(o>900?'stale':(o<600?'fresh':'warn'));
  const ea=DATA.ensemble_age_sec;
  const eaCls=ea==null?'dim':(ea>2400?'stale':'dim');
  let e=DATA.errors&&DATA.errors.length?` <span class="no">[${DATA.errors.join('; ')}]</span>`:'';
  const pa=DATA.prices_age_sec;
  const paCls=pa==null?'no':(pa>120?'warn':'dim');
  const armed=DATA.auto_exit_armed
    ?'<span class="badge armed" title="live order placement armed on this host">ARMED</span>'
    :'<span class="badge dry" title="dry-run — no live orders on this host">dry-run</span>';
  $('status').innerHTML=`obs <span class="${oCls}" title="time since newest MADIS observation">${o==null?'?':fmtAge(o)}</span>`
    +` <span class="dim">·</span> ens <span class="${eaCls}" title="ensemble data age">${ea==null?'—':fmtAge(ea)}</span>`
    +` <span class="dim">·</span> quotes <span class="${paCls}" title="Kalshi price age">${pa==null?'—':fmtAge(pa)}</span>`
    +` <span class="dim">·</span> ${DATA.n_stations} stns <span class="dim">·</span> ${DATA.now}`
    +` ${armed}${e}`;
}
// Chart selection: persist the DESELECTED set, so stations default to selected
// (including any that appear later).
let deselected=new Set(JSON.parse(localStorage.getItem('deselectedIcaos')||'[]'));
function isSel(icao){ return !deselected.has(icao); }
function persistSel(){ localStorage.setItem('deselectedIcaos',JSON.stringify([...deselected])); }
function setSel(icao,on){ on?deselected.delete(icao):deselected.add(icao); persistSel(); }
function setAllSel(on){
  deselected.clear();
  if(!on) Object.keys(GEO).forEach(ic=>deselected.add(ic));
  persistSel();
}
// Station geography for the city-map selector.  [lat, lon, city, tzCol] where
// tzCol 0=Pacific, 1=Mountain, 2=Central, 3=Eastern (left→right columns).
const GEO={
  KSEA:[47.45,-122.3,'Seattle',0], KSFO:[37.62,-122.4,'San Francisco',0],
  KLAS:[36.08,-115.2,'Las Vegas',0], KLAX:[33.94,-118.4,'Los Angeles',0],
  KDEN:[39.86,-104.7,'Denver',1], KPHX:[33.43,-112.0,'Phoenix',1],
  KMSP:[44.88,-93.2,'Minneapolis',2], KMDW:[41.79,-87.8,'Chicago',2],
  KOKC:[35.39,-97.6,'Oklahoma City',2], KDFW:[32.90,-97.0,'Dallas',2],
  KAUS:[30.19,-97.7,'Austin',2], KSAT:[29.53,-98.5,'San Antonio',2],
  KHOU:[29.65,-95.3,'Houston',2], KMSY:[29.99,-90.3,'New Orleans',2],
  KBOS:[42.36,-71.0,'Boston',3], KPHL:[39.87,-75.2,'Philadelphia',3],
  KDCA:[38.85,-77.0,'Washington DC',3], KATL:[33.64,-84.4,'Atlanta',3],
  KMIA:[25.79,-80.3,'Miami',3],
};
// 5 columns: Pacific, Mountain, Central-West, Central-East, Eastern (left→right).
// Central is split in two by longitude so the crowded middle isn't jammed into one
// column.  VCOL (static — depends only on GEO) maps each station to its column 0..4.
const NCOL=5, COLW=100/NCOL;
const VCOL=(function(){
  const v={}, ics=Object.keys(GEO);
  ics.forEach(ic=>{ const tz=GEO[ic][3]; v[ic]= tz===0?0 : tz===1?1 : tz===3?4 : -1; });
  const central=ics.filter(ic=>GEO[ic][3]===2).sort((a,b)=>GEO[a][1]-GEO[b][1]); // west (lon asc) first
  const half=Math.ceil(central.length/2);
  central.forEach((ic,i)=>{ v[ic]= i<half?2:3; });
  return v;
})();
// Latitude only sets the ORDER within a column (north first); boxes are content-height
// and floated to the top of their column with a fixed gap, so the map packs tightly and
// columns are independent.  Heights are measured after insertion (no fixed box height).
function renderCityMap(){
  const ics=Object.keys(GEO);
  const sixBy={}, maxBy={}, predBy={};
  (DATA.sixmax||[]).forEach(s=>{sixBy[s.icao]=s.six_f;});
  (DATA.forecasts||[]).forEach(f=>{maxBy[f.icao]=f.day_max_f; predBy[f.icao]=f.predicted_high_f;});
  (DATA.metar||[]).forEach(m=>{ if(maxBy[m.icao]==null) maxBy[m.icao]=m.day_max_f; }); // fallback if no forecast yet
  const byCol=[[],[],[],[],[]];
  ics.forEach(ic=>byCol[VCOL[ic]].push(ic));
  byCol.forEach(col=>col.sort((a,b)=>GEO[b][0]-GEO[a][0]));   // north (high lat) first
  const cm=$('citymap');
  cm.innerHTML=ics.map(ic=>{
    const g=GEO[ic], on=isSel(ic), mx=maxBy[ic], pr=predBy[ic], six=sixBy[ic], parts=[];
    if(mx!=null) parts.push(`<span class="mx">MADIS-max ${mx}°</span>`);
    if(pr!=null) parts.push(`<span class="pr">pred ${Math.round(pr)}°</span>`);
    if(six!=null) parts.push(`<span class="sx">6hr-max ${six}°</span>`);
    const info=parts.length?parts.join(' · '):'<span class="dim">no data yet</span>';
    return `<div class="citybox${on?'':' off'}" id="cb-${ic}" data-ic="${ic}"`
      +` title="${ic} — click to ${on?'hide':'show'}" style="left:${(VCOL[ic]*COLW+1).toFixed(2)}%">`
      +`<div class="cb-city">${g[2]}</div><div class="cb-info">${info}</div></div>`;
  }).join('');
  // give every box the SAME height (the tallest box's content height, so nothing
  // clips), then float each column to the top stacking with a fixed gap.
  let uniformH=0;
  ics.forEach(ic=>{ const h=$('cb-'+ic).offsetHeight; if(h>uniformH) uniformH=h; });
  const GAP=8; let maxBottom=0;
  byCol.forEach(col=>{
    let top=0;
    col.forEach(ic=>{ const el=$('cb-'+ic); el.style.height=uniformH+'px'; el.style.top=top+'px';
      top+=uniformH+GAP; });
    if(top>maxBottom) maxBottom=top;
  });
  cm.style.height=(maxBottom+2)+'px';
  $('citymap-meta').textContent=`— ${ics.filter(isSel).length}/${ics.length} shown`;
}
// MADIS max as a quantization-aware cell: midpoint + the settled whole-°F range
// its ±0.9°F band spans (round-half-up of the edges).  e.g. 96.8 -> "96.8 (96–98)"
function maxBand(v){
  if(v==null) return '';
  const lo=Math.floor((v-0.9)+0.5), hi=Math.floor((v+0.9)+0.5);
  const rng=lo===hi?`${lo}`:`${lo}–${hi}`;
  return `${v}<span class="dim"> (${rng})</span>`;
}
function renderForecasts(){
  const rows=(DATA.forecasts||[]).slice().sort((a,b)=>(a.city||'').localeCompare(b.city||''));
  $('ftable').querySelector('tbody').innerHTML=rows.map(f=>{
    const ph=f.predicted_high_f==null?'':f.predicted_high_f.toFixed(1);
    const ci=f.high_ci95_f==null?'':'±'+f.high_ci95_f.toFixed(1);
    const st=f.peak_reached?'<span class="yes">✓ peaked</span>':'<span class="warn">→ rising</span>';
    const name=f.kalshi_url?`<a href="${f.kalshi_url}" target="_blank">${f.city||f.icao}</a>`:(f.city||f.icao);
    return `<tr><td class="txt"><b>${name}</b></td><td class="dim">${f.series||''}</td>`
      +`<td>${maxBand(f.day_max_f)}</td>`
      +`<td style="color:#f0883e"><b>${ph}</b></td><td class="dim">${ci}</td>`
      +`<td>${f.peak_z||''}${f.peak_z?'Z':''}</td><td>${st}</td>`
      +`<td class="dim">${f.n_obs??''}</td><td class="txt dim">${f.model||''}</td></tr>`;
  }).join('');
  $('fcast-meta').textContent=`— ${rows.length} stations`;
}
const MM_THRESH_PTS=4;
const KALSHI_TAKER_RATE=0.07;
const ENS_MIN_TOL_F=2.0, ENS_SD_MULT=1.5;
const TZNAME={'-5':'Eastern','-6':'Central','-7':'Mountain','-8':'Pacific'};
// compact bin label from strikes: both -> "80-81", cap-only -> "≤73", floor-only -> "≥82"
function binLabel(r){
  if(r.floor!=null&&r.cap!=null) return `${r.floor}-${r.cap}`;
  if(r.cap!=null) return `≤${r.cap-1}`;
  if(r.floor!=null) return `≥${r.floor+1}`;
  return r.subtitle||'';
}
function compactBinLabel(r){
  if(r.floor!=null&&r.cap!=null) return `${r.floor}-${r.cap}`;
  if(r.cap!=null) return `<${r.cap}`;
  if(r.floor!=null) return `>${r.floor}`;
  return r.subtitle||'';
}
// ── Robust market-following opportunity surface (client-side). ──
// The server computes probabilities over peak-time and ±1°F magnitude sweeps. The
// client re-slices the selected peak window and applies the user-selected net edge
// after executable cost and estimated fees across every stress scenario, plus
// independent ensemble agreement and a minimum after-fee payout.
const SURF_DEF={rwLo:720,rwHi:1140,ttp:2.5,gapPts:MM_THRESH_PTS,payoutCents:10};
let surfC=Object.assign({},SURF_DEF,JSON.parse(localStorage.getItem('surfCriteria')||'{}'));
surfC.gapPts=clampNum(surfC.gapPts,-2,10,MM_THRESH_PTS);
surfC.payoutCents=clampNum(surfC.payoutCents,-2,10,10);
function saveSurf(){ localStorage.setItem('surfCriteria',JSON.stringify({gapPts:surfC.gapPts,payoutCents:surfC.payoutCents})); }
let surfSort=localStorage.getItem('surfSort')||'edge';            // 'edge' | 'tz'
function setSurfSort(m){ surfSort=m; localStorage.setItem('surfSort',m); renderSurfaced(); }
// PER-LOCATION peak-sweep interval (wall minutes): defaults to a window centred on the
// ensemble peak whose HALF-WIDTH is that station's OWN ensemble peak-time uncertainty
// (±1 sd of the members' peak clock time), clamped to the server sweep grid (12:00–19:00).
// Stored only when the user overrides via the tiny per-row slider in the surfaced table.
let swByLoc=JSON.parse(localStorage.getItem('surfSweepByLoc')||'{}');
function saveSwByLoc(){ localStorage.setItem('surfSweepByLoc',JSON.stringify(swByLoc)); }
const SW_LO=720, SW_HI=1140;
const SW_HW_MIN=30, SW_HW_MAX=120;   // floor/ceil on the ensemble-sd half-width (sweep grid step .. 2h)
function swDefault(ic){
  // Window centred on the ENSEMBLE peak with a half-width = this station's ensemble
  // peak-time sd (±1 sd, floored at one sweep-grid step, capped at 2h).  Falls back to
  // a flat 1–5pm before any ensemble has loaded.
  const p=ENS_PEAK[ic];
  if(p!=null){
    const sd=(ENS_BY[ic]||{}).peak_sd_min;
    const hw=Math.max(SW_HW_MIN,Math.min(SW_HW_MAX,sd==null?60:Math.round(sd)));
    const lo=Math.max(SW_LO,Math.min(SW_HI,p-hw)), hi=Math.max(SW_LO,Math.min(SW_HI,p+hw));
    return {lo:Math.min(lo,hi),hi:Math.max(lo,hi)}; }
  return {lo:780,hi:1020};                          // 1:00pm–5:00pm
}
function swOf(ic){ const s=swByLoc[ic]; return (s&&s.lo!=null)?{lo:s.lo,hi:s.hi}:swDefault(ic); }
function hmLabel(mins){ let h=Math.floor(mins/60),m=mins%60,ap=h<12?'am':'pm',h12=(h%12)||12;
  return h12+(m?':'+String(m).padStart(2,'0'):'')+ap; }
function clampNum(v,lo,hi,d){ v=parseFloat(v); return isNaN(v)?d:Math.max(lo,Math.min(hi,v)); }
function posFill(loEl,hiEl,fillEl){
  const mn=+loEl.min,sp=(+loEl.max)-mn; if(sp<=0)return;
  const lf=(+loEl.value-mn)/sp, hf=(+hiEl.value-mn)/sp;
  fillEl.style.left=(lf*100)+'%'; fillEl.style.width=((hf-lf)*100)+'%';
}
function initSurfControls(){
  const gap=$('surf-gap'), profit=$('surf-profit');
  const syncControls=()=>{
    gap.value=surfC.gapPts;
    $('surf-gap-lab').textContent=surfC.gapPts+' points';
    $('surf-gap-rule').textContent=surfC.gapPts;
    profit.value=surfC.payoutCents;
    $('surf-profit-lab').textContent=surfC.payoutCents+'¢';
    $('surf-profit-rule').textContent=surfC.payoutCents+'¢';
  };
  syncControls();
  gap.addEventListener('input',()=>{
    surfC.gapPts=clampNum(gap.value,-2,10,MM_THRESH_PTS);
    saveSurf(); syncControls(); renderSurfaced(); renderLocations();
  });
  profit.addEventListener('input',()=>{
    surfC.payoutCents=clampNum(profit.value,-2,10,5);
    saveSurf(); syncControls(); renderSurfaced(); renderLocations();
  });
  // per-location sweep sliders live INSIDE the surfaced table; delegate their events.
  // During drag (input) only the dragged slider's fill/label update + state is stored;
  // the table re-renders on release (change) so the dragged thumb survives the drag.
  $('surfaced').addEventListener('input',e=>{
    const inp=e.target; if(!inp.classList||!(inp.classList.contains('sw-lo')||inp.classList.contains('sw-hi')))return;
    const d=inp.closest('.swmini'); if(!d)return;
    const lo=d.querySelector('.sw-lo'), hi=d.querySelector('.sw-hi');
    let lv=+lo.value, hv=+hi.value;
    if(lv>hv){ if(inp.classList.contains('sw-lo')) hv=lv; else lv=hv; lo.value=lv; hi.value=hv; }
    swByLoc[d.dataset.ic]={lo:lv,hi:hv};
    const lab=d.querySelector('.sw-lab'); if(lab) lab.textContent=hmLabel(lv)+'–'+hmLabel(hv);
  });
  $('surfaced').addEventListener('change',e=>{
    const inp=e.target; if(inp.classList&&(inp.classList.contains('sw-lo')||inp.classList.contains('sw-hi'))){
      saveSwByLoc(); renderSurfaced(); }
  });
}
function ensembleCheck(b,side){
  const e=ENS_BY[b.icao], x=e&&e.peak_temp_mean;
  if(x==null||b.pred_hi==null) return {ok:false}; // disagreement cannot pass silently
  // Ensemble temperatures are continuous.  These half-degree edges map them to
  // Kalshi's inclusive whole-degree buckets (for example 80.5° rounds to 81°).
  const inBin=(b.floor==null||x>=b.floor-0.5)&&(b.cap==null||x<b.cap+0.5);
  const sideOk=side==='YES'?inBin:!inBin;
  if(e.peak_temp_sd==null) return {ok:false};
  const sd=Number(e.peak_temp_sd); if(!Number.isFinite(sd)) return {ok:false};
  const tol=Math.max(ENS_MIN_TOL_F,ENS_SD_MULT*sd);
  const diff=Math.abs(b.pred_hi-x);
  // Direction is the independent vote. Denver on Oct 26 had a large absolute level
  // disagreement, but both forecasts correctly selected the same threshold side.
  return {ok:sideOk,diff,tol};
}
function marketFollowStats(b){
  const grid=DATA.surf_grid||[]; if(b.kalshi_p==null) return null;
  const sw=swOf(b.icao), idx=[];
  grid.forEach((pm,i)=>{ if(pm>=sw.lo&&pm<=sw.hi) idx.push(i); });
  if(!idx.length) return null;
  const base=idx.map(i=>b.model_ps[i]);
  const up=b.model_ps_up?idx.map(i=>b.model_ps_up[i]):[];
  const down=b.model_ps_down?idx.map(i=>b.model_ps_down[i]):[];
  if(!up.length||!down.length) return null;        // sensitivity data is mandatory
  const all=base.concat(up,down), mpLo=Math.min(...base), mpHi=Math.max(...base);
  const robustLo=Math.min(...all), robustHi=Math.max(...all);
  const sm=base.slice().sort((a,b)=>a-b), med=sm[(sm.length-1)>>1];
  const marketSide=b.kalshi_p>=0.5?'YES':'NO';
  const quote=marketSide==='YES'?Number(b.yes_ask):100-Number(b.yes_bid);
  if(!Number.isFinite(quote)||quote<=0||quote>=100) return null;
  const cost=quote/100, fee=KALSHI_TAKER_RATE*cost*(1-cost);
  const worstWin=marketSide==='YES'?robustLo:1-robustHi;
  const netEdge=worstWin-cost-fee, maxProfit=1-cost-fee;
  const ens=ensembleCheck(b,marketSide);
  const robust=cost>=75/100
    &&netEdge>=surfC.gapPts/100&&maxProfit>=surfC.payoutCents/100;
  const side=robust&&ens.ok?marketSide:null;
  return {side,marketSide,med,mpLo,mpHi,robustLo,robustHi,edge:netEdge,
    cost,fee,maxProfit,worstWin,ensDiff:ens.diff,ensTol:ens.tol};
}
// Every surfaced contract must also pass the station-local decision window and
// time-to-ensemble-peak limit. Missing stress or ensemble data fails closed.
// ── Current-positions tracker (read-only; synced from your live Kalshi account) ─────
// Server enriches each held contract (DATA.positions) with city/bin/dollar figures.  For
// the exit-criteria flag we re-derive, client-side, the same per-location peak-sweep model
// band the surfaced table uses (so the c-test honours any per-row sweep override).  A row
// is flagged yellow unless it still satisfies BOTH: the model band entirely on the held
// side at c% (YES band>100−c%, NO band<c%) AND |bin dist|>min — both adjustable above.
const PE_DEF={c:15,d:1.5};
let posExit=Object.assign({},PE_DEF,JSON.parse(localStorage.getItem('posExit')||'{}'));
function savePosExit(){ localStorage.setItem('posExit',JSON.stringify(posExit)); }
function syncPosExitLabels(){
  $('pe-c-lab').textContent='c='+posExit.c+'%';
  $('pe-d-lab').textContent='>'+(+posExit.d).toFixed(1)+'°';
}
function initPosExitControls(){
  $('pe-c').value=posExit.c; $('pe-d').value=posExit.d; syncPosExitLabels();
  $('pe-c').addEventListener('input',()=>{ posExit.c=clampNum($('pe-c').value,0,50,15);
    savePosExit(); syncPosExitLabels(); renderPositions(); });
  $('pe-d').addEventListener('input',()=>{ posExit.d=clampNum($('pe-d').value,0,6,1.5);
    savePosExit(); syncPosExitLabels(); renderPositions(); });
  $('pe-reset').addEventListener('click',e=>{ e.preventDefault(); posExit=Object.assign({},PE_DEF);
    $('pe-c').value=posExit.c; $('pe-d').value=posExit.d; savePosExit(); syncPosExitLabels(); renderPositions(); });
  $('pos-refresh').addEventListener('click',async()=>{
    const btn=$('pos-refresh'); const old=btn.textContent; btn.disabled=true; btn.textContent='⟳ refreshing…';
    try{ await fetch('/api/refresh_positions',{method:'POST'}); await refresh(); }
    catch(e){}
    finally{ btn.disabled=false; btn.textContent=old; }
  });
}
function findPosBin(p){
  if(p.floor==null&&p.cap==null) return null;
  return (DATA.surfaced_sweep||[]).find(b=>b.icao===p.icao && b.floor===p.floor && b.cap===p.cap);
}
function binSweepStats(b){            // model band over the EXIT window (peak±sd) + bin dist
  // Positions use swDefault, NOT swOf: the auto-exit engine evaluates the band over the fixed
  // ensemble peak±sd window (server _exit_sweep_window), so the position table must show that
  // exact window — never the user-dragged surfaced-table slider (swByLoc), which would display
  // a wider band than the exit ever sees and make the UI disagree with the actual exit.
  const grid=DATA.surf_grid||[]; if(b.kalshi_p==null) return null;
  const sw=swDefault(b.icao); const idx=[];
  grid.forEach((pm,i)=>{ if(pm>=sw.lo&&pm<=sw.hi) idx.push(i); });
  if(!idx.length) return null;
  const mps=idx.map(i=>b.model_ps[i]);
  const mpLo=Math.min(...mps), mpHi=Math.max(...mps);
  // ±1°F magnitude sweep: max model_p over the window with the high shifted up/down 1°F
  // (the auto-buy entry gate requires ↑ under c for every bin, ↓ under c for below bins)
  const mpUpHi=b.model_ps_up?Math.max(...idx.map(i=>b.model_ps_up[i])):null;
  const mpDownHi=b.model_ps_down?Math.max(...idx.map(i=>b.model_ps_down[i])):null;
  const sm=mps.slice().sort((a,b)=>a-b), med=sm[(sm.length-1)>>1];
  let dist=null, absd=null; const ph=b.pred_hi;
  if(ph!=null){
    if(b.floor!=null&&ph<b.floor) dist=b.floor-ph;
    else if(b.cap!=null&&ph>b.cap) dist=b.cap-ph;
    else dist=0;
    absd=Math.abs(dist);
  }
  return {mpLo,mpHi,mpUpHi,mpDownHi,med,dist,absd};
}
function fmtAgo(s){ s=Math.round(s); if(s<60)return s+'s'; if(s<3600)return Math.round(s/60)+'m'; return Math.round(s/3600)+'h'; }
function renderPositions(){
  const tb=$('positions').querySelector('tbody');
  const pct=v=>v==null?'—':(100*v).toFixed(0)+'%';
  const usd=v=>v==null?'—':'$'+(+v).toFixed(2);
  const POS=DATA.positions||[];
  if(!POS.length){
    tb.innerHTML='<tr><td colspan="12" class="dim">No open Kalshi positions.</td></tr>';
    $('pos-meta').textContent='';
    renderExitLog();               // the action log must render even with zero positions
    return; }
  let warn=0, cost=0, mval=0, pay=0;
  tb.innerHTML=POS.map(p=>{
    const b=findPosBin(p); const st=b?binSweepStats(b):null;
    const label=p.city||p.ticker;
    const name=p.kalshi_url?`<a href="${p.kalshi_url}" target="_blank" rel="noopener">${label}</a>`:label;
    const binlab=(p.floor!=null||p.cap!=null)?binLabel({floor:p.floor,cap:p.cap,subtitle:p.subtitle}):(p.subtitle||p.ticker);
    const sideTag=p.side==='YES'?'<span class="yes">YES</span>':'<span class="no">NO</span>';
    cost+=p.cost||0; mval+=p.market_value||0; pay+=p.payout||0;
    // current price (¢) / entry price (¢) + gain (¢): the live held-side price and the gain
    // (current − entry) are colored green when up / red when down; the entry price stays grey.
    let priceCell='<span class="dim">—</span>';
    if(p.side_price!=null){
      const curC=Math.round(p.side_price*100);
      const entryC=p.qty?Math.round(p.cost/p.qty*100):null;
      const cls=(entryC==null||curC>=entryC)?'yes':'no';
      priceCell=`<span class="${cls}">${curC}¢</span>`;
      if(entryC!=null){
        const gain=curC-entryC;
        priceCell+=` <span class="dim">/ ${entryC}¢</span> <span class="${gain>=0?'yes':'no'}">${gain>=0?'+':''}${gain}</span>`;
      }
    }
    let modelCell='<span class="dim">no live bin</span>',distCell='—',exitCell='',warnRow;
    if(st){
      const cLo=posExit.c/100, cHi=1-posExit.c/100;            // adjustable c% band threshold
      const cOk=p.side==='YES'?st.mpLo>cHi:st.mpHi<cLo;         // band one-sided on held side
      const distOk=st.absd!=null&&st.absd>posExit.d;
      const exitOk=cOk&&distOk; warnRow=!exitOk;
      modelCell=st.mpLo===st.mpHi?pct(st.med):`${pct(st.med)} <span class="dim">[${pct(st.mpLo)}–${pct(st.mpHi)}]</span>`;
      // ±1°F magnitude sweep: red when a shifted band breaches the entry c-band — this
      // bin only looks safe if the model's peak magnitude is exactly right.  The ↓ shift
      // is shown for BELOW bins (dist<0), where over-prediction is the loss mode.
      if(st.mpUpHi!=null)
        modelCell+=` <span class="${st.mpUpHi<cLo?'dim':'no'}" title="max model prob with the high +1°F (magnitude sweep)">↑1° ${pct(st.mpUpHi)}</span>`;
      if(st.mpDownHi!=null&&st.dist!=null&&st.dist<0)
        modelCell+=` <span class="${st.mpDownHi<cLo?'dim':'no'}" title="max model prob with the high −1°F (below-bin magnitude sweep)">↓1° ${pct(st.mpDownHi)}</span>`;
      distCell=st.dist==null?'—':(st.dist===0?'in':(st.dist>0?'+':'')+st.dist.toFixed(1));
      const miss=[]; if(!cOk)miss.push('c'); if(!distOk)miss.push('dist');
      exitCell=exitOk?'<span class="yes">ok</span>':`<span class="no">exit</span> <span class="dim">(${miss.join('+')})</span>`;
    } else { warnRow=true; exitCell='<span class="dim">no data</span>'; }
    if(warnRow) warn++;
    // signal-armed stop state: once the weak arm fires, the engine exits only when
    // the held-side price drops through mark − 5¢.
    if(p.arms&&Object.keys(p.arms).length){
      const a=Object.entries(p.arms).map(([k,v])=>`${k}@${Math.round(v*100)}¢`).join(' ');
      exitCell+=` <span class="no" title="signal-armed stop marks (exit fires below mark − stop)">armed ${a}</span>`;
    }
    // peak regime (server-computed): post-peak ↓ = obs decline confirmed (phys-lock input).
    let peakCell='<span class="dim">—</span>';
    if(p.peak_state){
      const bt='post-peak decline suppresses model arming (phys-lock)';
      peakCell=p.peak_state==='post-peak-decline'?`<span class="yes" title="${bt}">post-peak ↓</span>`
        :p.peak_state==='past-peak'?`<span title="${bt}">past peak</span>`
        :`<span class="dim" title="${bt}">pre-peak</span>`;
    }
    return `<tr class="${warnRow?'pos-warn':''}"><td class="txt"><b>${name}</b></td><td>${binlab}</td>`
      +`<td>${sideTag}</td><td>${priceCell}</td><td>${(+p.qty).toFixed(2)}</td><td>${usd(p.cost)}</td><td>${usd(p.market_value)}</td>`
      +`<td>${usd(p.payout)}</td><td>${modelCell}</td><td>${distCell}</td><td>${peakCell}</td><td>${exitCell}</td></tr>`;
  }).join('');
  const age=DATA.positions_age_sec==null?'':` · synced ${DATA.positions_age_sec}s ago`;
  const chk=DATA.position_check_age_sec==null?'auto-exit check: pending'
    :`auto-exit check: ${fmtAgo(DATA.position_check_age_sec)} ago`;
  const mode=DATA.auto_exit_armed?'<span class="no">ARMED</span>':'<span class="dim">dry-run</span>';
  $('pos-meta').innerHTML=`— ${POS.length} open · ${warn} flagged · cost ${usd(cost)} / mkt ${usd(mval)} / payout ${usd(pay)}${age} · ${chk} · ${mode}`;
  renderExitLog();
}
const EX_LABEL={force_exit_request:'force exit',exit_trigger:'exit',exit_pending:'pending',
  liquidate_order:'order',liquidate_done:'flat',liquidate_capped:'capped',
  liquidate_no_liquidity:'no liquidity',liquidate_dryrun:'dry-run',
  liquidate_market_error:'price err',liquidate_order_error:'order err',liquidate_exception:'error',
  buy_signal:'buy signal',buy_order:'buy',buy_result:'placed',
  buy_order_error:'buy err',buy_exception:'buy err'};
function exRowClass(ev){
  if(ev==='liquidate_order'||ev==='liquidate_done')return 'ex-fill';
  if(ev==='exit_trigger'||ev==='force_exit_request'||ev==='exit_pending')return 'ex-trig';
  if(ev==='liquidate_dryrun')return 'ex-dry';
  if(ev==='buy_order'||ev==='buy_result')return 'ex-buy';
  if(ev==='buy_signal')return 'ex-trig';
  return 'ex-warn';
}
function renderExitLog(){
  const tb=$('exitlog').querySelector('tbody'); const L=(DATA.exit_log||[]);
  if(!L.length){ tb.innerHTML='<tr><td colspan="4" class="dim">No buy/exit actions today.</td></tr>';
    $('exitlog-meta').textContent=''; return; }
  // newest first
  tb.innerHTML=L.slice().reverse().map(e=>{
    const ct=e.city?`${e.city} <span class="dim">${e.ticker}</span>`:(e.ticker||'');
    return `<tr class="${exRowClass(e.event)}"><td>${e.z}</td><td>${EX_LABEL[e.event]||e.event}</td>`
      +`<td class="txt">${ct}</td><td class="txt">${e.detail||''}</td></tr>`;
  }).join('');
  $('exitlog-meta').textContent=`· ${L.length} event${L.length>1?'s':''}`;
}
function renderSurfaced(){
  const sweep=DATA.surfaced_sweep||[];
  const tz=DATA.tz||{}, TZL={'-5':'ET','-6':'CT','-7':'MT','-8':'PT'};
  const pct=v=>v==null?'—':(100*v).toFixed(0)+'%';
  // ONE row per city.  Evaluate EVERY in-window bin (kept whether it surfaces or not) so the
  // table shows values for all cities; only cities with a passing bin are coloured.
  const cities={};
  sweep.forEach(b=>{
    const c=cities[b.icao]||(cities[b.icao]={city:b.city,icao:b.icao,bins:[],lmin:b.local_min});
    const inWin=b.local_min!=null&&b.local_min>=surfC.rwLo&&b.local_min<=surfC.rwHi;
    if(!inWin||b.kalshi_p==null) return;
    const st=marketFollowStats(b); if(!st) return;
    const {side,med,mpLo,mpHi,robustLo,robustHi,edge:medEdge}=st;
    // distance from our predicted high to this bin: (in) when inside [floor,cap];
    // else signed gap to the nearest edge — +x bin sits above the prediction, −x below.
    let dist='';
    const ph=b.pred_hi;
    if(ph!=null){
      if(b.floor!=null&&ph<b.floor) dist=`+${(b.floor-ph).toFixed(1)}`;
      else if(b.cap!=null&&ph>b.cap) dist=`${(b.cap-ph).toFixed(1)}`;
      else dist='in';
    }
    c.bins.push({bin:binLabel(b),dist,side,lean:medEdge>0?'YES':'NO',kp:b.kalshi_p,
      mpMed:med,mpLo,mpHi,robustLo,robustHi,edge:st.edge,cost:st.cost,
      });
  });
  const rows=Object.values(cities).map(c=>{
    const pass=c.bins.filter(x=>x.side).sort((a,b)=>Math.abs(b.edge)-Math.abs(a.edge));
    c.surf=pass.length>0; c.nPass=pass.length; c.best=pass[0];
    // Keep the opportunity table focused: non-qualifying bins are not rendered.
    c.show=pass;
    c.off=(tz[c.icao]==null?99:tz[c.icao]);
    // TTP: hours from the station's current local time to its ensemble predicted peak,
    // floored at 0 (peak already reached -> 0).  null when no ensemble peak yet.
    const pk=ENS_PEAK[c.icao];
    c.ttp=(pk!=null&&c.lmin!=null)?Math.max(0,(pk-c.lmin)/60):null;
    return c;
  }).filter(c=>c.surf)
    .filter(c=>c.ttp!=null&&c.ttp<surfC.ttp);   // missing ensemble peak time fails closed
  if(surfSort==='tz'){
    rows.sort((a,b)=> a.off!==b.off ? b.off-a.off : Math.abs(b.best.edge)-Math.abs(a.best.edge));
  } else {
    rows.sort((a,b)=> a.surf!==b.surf ? (a.surf?-1:1) : Math.abs(b.best.edge)-Math.abs(a.best.edge));
  }
  $('sort-edge').className=surfSort==='edge'?'on':''; $('sort-tz').className=surfSort==='tz'?'on':'';
  const tb=$('surfaced').querySelector('tbody');
  if(!rows.length){
    tb.innerHTML='<tr><td colspan="9" class="dim">No contracts pass every opportunity surface criterion.</td></tr>';
    $('surf-meta').textContent='— no robust, ensemble-confirmed opportunities'; return; }
  let nSurf=0;
  tb.innerHTML=rows.map(c=>{
    const surfaced=c.surf; if(surfaced) nSurf+=c.nPass;
    const name=`<a href="#loc-${c.icao}" onclick="gotoLoc('${c.icao}');return false;">${c.city}</a>`;
    const tzl=TZL[String(c.off)]||'';
    const sw=swOf(c.icao);
    const rs=c.show.length>1?` rowspan="${c.show.length}"`:'';   // merge per-city cells over its bin rows
    const swCell=`<td class="txt"${rs}><div class="swmini" data-ic="${c.icao}">`
      +`<div class="dl-track"></div><div class="dl-fill"></div>`
      +`<input type="range" class="sw-lo" min="${SW_LO}" max="${SW_HI}" step="15" value="${sw.lo}">`
      +`<input type="range" class="sw-hi" min="${SW_LO}" max="${SW_HI}" step="15" value="${sw.hi}">`
      +`<div class="sw-lab">${hmLabel(sw.lo)}–${hmLabel(sw.hi)}</div></div></td>`;
    const ttpCell=`<td${rs}>${c.ttp==null?'<span class="dim">—</span>':c.ttp.toFixed(1)}</td>`;
    // one <tr> per shown bin; the first row carries the rowspanned Location / TZ / Sweep cells.
    return c.show.map((o,i)=>{
      const cls=surfaced?(o.side==='YES'?'mm-buy':'mm-sell'):'';
      const e=100*o.edge, edge=(e>0?'+':'')+e.toFixed(0);
      const sd=o.side==='YES'?'<span class="yes">YES</span>':'<span class="no">NO</span>';
      let mr=`${pct(o.mpMed)} <span class="dim">[robust ${pct(o.robustLo)}–${pct(o.robustHi)}]</span>`;
      const edgeCell=o.side?edge:`<span class="dim">${edge}</span>`;
      const head=i===0?`<td class="txt"${rs}><b>${name}</b></td><td class="dim"${rs}>${tzl}</td>${swCell}${ttpCell}`:'';
      const distTag=o.dist?` <span class="dim">(${o.dist})</span>`:'';
      return `<tr class="${cls}">${head}`
        +`<td class="txt">${o.bin}${distTag}</td><td>${sd}</td><td>${pct(o.cost)}</td><td>${mr}</td><td>${edgeCell}</td></tr>`;
    }).join('');
  }).join('');
  posSwFills();
  $('surf-meta').textContent=`— ${nSurf} opportunities / ${rows.length} cities · favored side ≥ 75¢ · robust gap ≥ ${surfC.gapPts} points · profit ≥ ${surfC.payoutCents}¢ · ensemble direction confirmed · sort: ${surfSort}`;
}
// place the coloured fill on every per-row sweep slider after a (re)render
function posSwFills(){ document.querySelectorAll('#surfaced .swmini').forEach(d=>{
  const lo=d.querySelector('.sw-lo'),hi=d.querySelector('.sw-hi'),f=d.querySelector('.dl-fill');
  if(lo&&hi&&f) posFill(lo,hi,f); }); }
// Locations grouped by time zone (Eastern at top → Pacific at bottom), two per row;
// each cell = temperature chart (left) + its model-vs-market bins (right).
function locCell(c,mmByIcao,cityByIcao,sixByIcao,onFlag,ensByIcao){
  const g=mmByIcao[c.icao];
  const pct=v=>v==null?'—':(100*v).toFixed(0)+'%';
  let right;
  if(g&&g.rows&&g.rows.length){
    const rows=g.rows.map(r=>{
      if(r.impossible){                                  // ruled out by the 6h-max floor
        return `<tr class="mm-imp"><td class="txt">${compactBinLabel(r)}</td>`
          +`<td>${pct(r.kalshi_p)}</td><td>0%</td><td>—</td><td>—</td></tr>`;
      }
      let modelEdge='—',netEdge='—',modelTitle='',netTitle='',cls='';
      if(r.misprice!=null){
        const me=100*r.misprice;
        modelEdge=(me>0?'+':'')+me.toFixed(0);
        modelTitle=`model ${pct(r.model_p)} − YES midpoint ${pct(r.kalshi_p)} = ${modelEdge} points`;
        const b=(DATA.surfaced_sweep||[]).find(x=>x.ticker===r.ticker);
        const st=b?marketFollowStats(b):null;
        if(st){
          const e=100*st.edge; netEdge=(e>0?'+':'')+e.toFixed(0);
          netTitle=`worst stressed win ${pct(st.worstWin)} − executable ${pct(st.cost)} − fee ${pct(st.fee)} = ${netEdge} points`;
        }
        if(st&&st.side){ cls=st.side==='YES'?'mm-buy':'mm-sell'; onFlag(); } }
      return `<tr class="${cls}"><td class="txt">${compactBinLabel(r)}</td>`
        +`<td>${pct(r.kalshi_p)}</td><td>${pct(r.model_p)}</td><td title="${modelTitle}">${modelEdge}</td><td title="${netTitle}">${netEdge}</td></tr>`;
    }).join('');
    const name=g.kalshi_url?`<a href="${g.kalshi_url}" target="_blank" rel="noopener">${g.city}</a>`:g.city;
    const om=g.obs_max==null?'':`MADIS-max ${g.obs_max}°`;
    const ph=g.pred_hi==null?'':` · pred ${g.pred_hi.toFixed(0)}°`;
    const sm=sixByIcao[c.icao];
    const sx=sm==null?'':` · 6hr-max ${sm}°`;
    right=`<div class="mm-h"><b>${name}</b><span class="dim">${om}${ph}${sx}</span></div>`
      +`<table class="mm-t"><thead><tr><th class="txt">Bin</th><th title="YES bid/ask midpoint, used only to determine the market-favored side">YES mid</th>`
      +`<th title="Uncalibrated Monte Carlo probability conditional on model assumptions">Model</th>`
      +`<th title="Model probability minus the YES midpoint">Model edge</th>`
      +`<th title="Worst-case model win probability across the selected peak and ±1°F stress scenarios, minus executable cost and estimated taker fee">Robust net edge</th></tr></thead><tbody>${rows}</tbody></table>`;
  } else {
    right=`<div class="mm-h"><b>${cityByIcao[c.icao]||c.icao}</b></div>`
      +`<p class="dim">No daily-high bins yet (needs ≥6 obs &amp; open contracts).</p>`;
  }
  const e=ensByIcao?ensByIcao[c.icao]:null;
  const ensTog=e
    ?`<label class="ens-tog"><input type="checkbox" ${ENS_OFF.has(c.icao)?'':'checked'} `
      +`onchange="toggleEns('${c.icao}',this.checked)"> ensemble overlay</label>`
    :`<span class="ens-tog dim">ensemble n/a</span>`;
  return `<div class="loc-cell" id="loc-${c.icao}"><div class="loc-chart">${c.svg}`
    +fitBarHTML(c.icao)+peakRangeHTML(c.icao)+ensTog+`</div>`
    +`<div class="loc-mm">${right}${ensCaptionHTML(e)}${peakBarHTML(c.icao)}</div></div>`;
}
// Per-station ensemble peak summary (temp ±σ and time ±σ), shown below the bins table.
function ensCaptionHTML(e){
  if(!e) return '';
  const t=e.peak_temp_mean==null?'—':`${e.peak_temp_mean.toFixed(1)}±${(e.peak_temp_sd??0).toFixed(1)}°`;
  const sd=e.peak_sd_min==null?'':` ±${Math.round(e.peak_sd_min)}m`;
  const rng=(e.peak_temp_min==null||e.peak_temp_max==null)?''
    :` <span class="dim">[${e.peak_temp_min.toFixed(0)}–${e.peak_temp_max.toFixed(0)}°]</span>`;
  return `<div class="enscap">ensemble high <b>${t}</b>${rng} @ <b>${e.peak_z||'—'}</b>${sd}`
    +` <span class="dim">(${e.n??'?'} members)</span></div>`;
}
// Per-chart ensemble overlay toggle.  The overlay is a <g class="ens-overlay">
// baked into each SVG, hidden by default; flip its display and remember the choice
// so it survives the next poll-driven re-render.
// Overlay is ON by default; we only remember the stations the user explicitly turned OFF.
const ENS_OFF=new Set(), ENS_HAS=new Set();
let ENS_PEAK={};                             // icao -> ensemble peak wall-minutes (default pin)
let ENS_BY={};                               // icao -> full ensemble summary entry
// Rebuild the ensemble lookup maps from DATA.ensemble.  Called once per refresh BEFORE any
// render, so renderSurfaced (sweep defaults) and renderLocations both see fresh data.
function rebuildEnsMaps(){
  ENS_BY={}; ENS_PEAK={}; ENS_HAS.clear();
  (DATA.ensemble||[]).forEach(e=>{ ENS_BY[e.icao]=e; ENS_HAS.add(e.icao);
    if(e.peak_wall_min!=null) ENS_PEAK[e.icao]=e.peak_wall_min; });
}
function ensShown(ic){ return ENS_HAS.has(ic) && !ENS_OFF.has(ic); }
function applyEnsOne(icao){
  const cell=document.getElementById('loc-'+icao); if(!cell) return;
  const on=ensShown(icao);
  cell.querySelectorAll('.ens-overlay').forEach(g=>{g.style.display=on?'':'none';});
}
function toggleEns(icao,on){ if(on) ENS_OFF.delete(icao); else ENS_OFF.add(icao); applyEnsOne(icao); }
// click a surfaced-opportunity location -> select (if hidden) and scroll to its cell
function gotoLoc(icao){
  if(!isSel(icao)){ setSel(icao,true); renderCityMap(); renderForecasts(); renderLocations(); }
  const el=document.getElementById('loc-'+icao);
  if(el){ el.scrollIntoView({behavior:'smooth',block:'center'});
    el.classList.add('loc-flash'); setTimeout(()=>el.classList.remove('loc-flash'),1500); }
}
function renderLocations(){
  const charts=(DATA.charts||[]).filter(c=>isSel(c.icao));
  const mmByIcao={}; (DATA.model_markets||[]).forEach(g=>{mmByIcao[g.icao]=g;});
  const cityByIcao={}; (DATA.metar||[]).forEach(m=>{cityByIcao[m.icao]=m.city||m.icao;});
  const sixByIcao={}; (DATA.sixmax||[]).forEach(s=>{sixByIcao[s.icao]=s.six_f;});
  const ensByIcao=ENS_BY;                    // built in rebuildEnsMaps() at the top of refresh
  const tz=DATA.tz||{};
  if(!charts.length){
    $('loc-rows').innerHTML='<p class="dim">No cities selected — click a box in the map above.</p>';
    $('mm-meta').textContent=''; return; }
  // group by LST offset, order east (-5) -> west (-8)
  const groups={};
  charts.forEach(c=>{ const o=(tz[c.icao]==null?99:tz[c.icao]); (groups[o]=groups[o]||[]).push(c); });
  const offs=Object.keys(groups).map(Number).sort((a,b)=>b-a);
  let flagged=0; const onFlag=()=>{flagged++;};
  let html='';
  offs.forEach(o=>{
    const cells=groups[o].sort((a,b)=>(cityByIcao[a.icao]||a.icao).localeCompare(cityByIcao[b.icao]||b.icao));
    const label=TZNAME[String(o)]||(o===99?'Other':('UTC'+(o>=0?'+':'')+o));
    const utc=o===99?'':` <span class="dim">(UTC${o>=0?'+':''}${o} · ${cells.length})</span>`;
    html+=`<div class="tz-head">${label}${utc}</div><div class="loc-grid">`
      +cells.map(c=>locCell(c,mmByIcao,cityByIcao,sixByIcao,onFlag,ensByIcao)).join('')+'</div>';
  });
  $('loc-rows').innerHTML=html;
  charts.forEach(c=>applyEnsOne(c.icao));   // re-apply remembered overlay toggles
  $('mm-meta').textContent=`— ${charts.length} locations, ${flagged} bins flagged`;
}
function renderEnsemble(){
  const tb=$('etable').querySelector('tbody'); if(!tb) return;
  const rows=DATA.ensemble||[];
  // Last-updated display: the ensemble refreshes on a slow cadence (every 30 min; the
  // underlying NWP models only run ~every 6 h), so show both the absolute clock time of
  // the last successful fetch and the relative age, flagged stale if it exceeds ~40 min.
  const age=DATA.ensemble_age_sec;
  let upd;
  if(age!=null && DATA.now_ts!=null){
    const clk=new Date((DATA.now_ts-age)*1000).toISOString().slice(11,16);
    const cls=age>2400?'stale':'ok';
    upd=`last updated <span class="${cls}">${clk} UTC · ${fmtAge(age)} ago</span>`;
  } else {
    upd='<span class="dim">ensemble not yet fetched</span>';
  }
  ENS_HAS.clear(); rows.forEach(r=>ENS_HAS.add(r.icao));
  if(!rows.length){
    tb.innerHTML='<tr><td colspan="6" class="dim">No ensemble data yet (first fetch can take ~30 s after start).</td></tr>';
    $('ens-meta').innerHTML='— '+upd; return; }
  $('ens-meta').innerHTML=`— ${rows.length} stations · ${upd}`;
  tb.innerHTML=rows.map(r=>{
    const t=r.peak_temp_mean==null?'—':`${r.peak_temp_mean.toFixed(1)} ± ${(r.peak_temp_sd??0).toFixed(1)}`;
    const rng=(r.peak_temp_min==null||r.peak_temp_max==null)?'—':`${r.peak_temp_min.toFixed(0)}–${r.peak_temp_max.toFixed(0)}`;
    const sd=r.peak_sd_min==null?'—':`${Math.round(r.peak_sd_min)} m`;
    return `<tr><td class="txt"><b>${r.city||r.icao}</b> <span class="dim">${r.icao}</span></td>`
      +`<td style="color:#f778ba">${t}</td><td class="dim">${rng}</td>`
      +`<td>${r.peak_z||'—'}</td><td class="dim">±${sd}</td><td class="dim">${r.n??''}</td></tr>`;
  }).join('');
}
function renderMetar(){
  $('mtable').querySelector('tbody').innerHTML=(DATA.metar||[]).map(m=>
    `<tr><td class="txt"><b>${m.city||m.icao}</b></td><td class="txt dim">${m.icao}</td>`
    +`<td>${m.temp_f??''}</td><td class="warn">${m.day_max_f??''}</td><td style="color:#58a6ff">${m.day_min_f??''}</td>`
    +`<td class="dim">${m.obs}Z</td>`
    +`<td class="${m.obs_age_sec!=null&&m.obs_age_sec>900?'stale':'dim'}">${m.obs_age_sec==null?'':fmtAge(m.obs_age_sec)}</td>`
    +`<td class="dim">${m.n_obs??''}</td></tr>`).join('');
  $('metar-meta').textContent=`— ${(DATA.metar||[]).length} stations`;
}
// ── per-station fit-window bars, aligned to the chart's [gx0,gx1] x-range ──
// Window stored as absolute epochs: lo (null=open/start), hi (null=now/live).  Thumbs
// map linearly over [gx0,gx1] exactly like the chart's x-axis, so they line up pixel
// for pixel.  Thumbs are capped at "now" (no future data), and the default right thumb
// sits on the now line.
const winState={};
function winOf(ic){ return winState[ic]||(winState[ic]={lo:null,hi:null}); }
function gxr(){ const a=DATA.gx0,b=DATA.gx1; return (a!=null&&b!=null&&b>a)?[a,b]:null; }
function frac(ep){ const r=gxr(); return r?Math.max(0,Math.min(1,(ep-r[0])/(r[1]-r[0]))):0; }
function epAt(f){ const r=gxr(); return r?r[0]+f*(r[1]-r[0]):0; }
function hhmm(ep,ic){
  const off=(DATA.tzoff_s&&DATA.tzoff_s[ic])||0, d=new Date((ep+off)*1000);
  let h=d.getUTCHours(),m=d.getUTCMinutes(),ap=h<12?'am':'pm',h12=(h%12)||12;
  return h12+(m?':'+String(m).padStart(2,'0'):'')+ap;
}
function defLo(ic){ const m=DATA.fit_default_lo; return (m&&m[ic]!=null)?m[ic]:DATA.gx0; }
function fitBarHTML(ic){
  const r=gxr(); if(!r) return '';
  const w=winOf(ic), now=DATA.now_ts, nowF=frac(now);
  const loEp=w.lo!=null?w.lo:defLo(ic);        // default left edge = 8am local (stable zone)
  const loF=frac(loEp), hiF=w.hi!=null?frac(w.hi):nowF;
  return `<div class="fitbar" data-ic="${ic}" title="drag to set this station's fit window">`
    +`<div class="fb-track"></div>`
    +`<div class="fb-fill" style="left:${loF*100}%;width:${(hiF-loF)*100}%"></div>`
    +`<div class="fb-now" style="left:${nowF*100}%"></div>`
    +`<input type="range" class="fb-lo" min="0" max="1000" step="1" value="${Math.round(loF*1000)}">`
    +`<input type="range" class="fb-hi" min="0" max="1000" step="1" value="${Math.round(hiF*1000)}">`
    +`<div class="fb-lab">fit ${hhmm(loEp,ic)}–${w.hi!=null?hhmm(w.hi,ic):'now'}</div></div>`;
}
function winParam(){
  return Object.keys(winState).filter(ic=>{const w=winState[ic];return w.lo!=null||w.hi!=null;})
    .map(ic=>{const w=winState[ic];
      return `${ic}:${w.lo!=null?Math.round(w.lo):''}-${w.hi!=null?Math.round(w.hi):''}`;}).join(',');
}
let _dragging=false;
$('loc-rows').addEventListener('input',e=>{
  const inp=e.target; if(!inp.classList||!(inp.classList.contains('fb-lo')||inp.classList.contains('fb-hi')))return;
  const bar=inp.closest('.fitbar'); if(!bar)return; const ic=bar.dataset.ic, w=winOf(ic);
  const loEl=bar.querySelector('.fb-lo'), hiEl=bar.querySelector('.fb-hi');
  const nowV=Math.round(frac(DATA.now_ts)*1000);
  let loV=+loEl.value, hiV=+hiEl.value;
  if(loV>nowV) loV=nowV;                       // can't start in the future
  if(hiV>nowV) hiV=nowV;                        // can't include the future (cap at now)
  if(loV>hiV){ if(inp.classList.contains('fb-lo')) hiV=loV; else loV=hiV; }
  loEl.value=loV; hiEl.value=hiV;
  w.lo = epAt(loV/1000);                         // always explicit once dragged (far left = all data)
  w.hi = hiV>=nowV ? null : epAt(hiV/1000);      // at/right of now = live (open)
  const fill=bar.querySelector('.fb-fill');
  fill.style.left=(loV/10)+'%'; fill.style.width=((hiV-loV)/10)+'%';
  bar.querySelector('.fb-lab').textContent='fit '+hhmm(w.lo,ic)+'–'+(w.hi!=null?hhmm(w.hi,ic):'now');
});
$('loc-rows').addEventListener('change',e=>{
  const inp=e.target; if(!inp.classList||!(inp.classList.contains('fb-lo')||inp.classList.contains('fb-hi')))return;
  const bar=inp.closest('.fitbar'); refresh(true, bar&&bar.dataset.ic);
});
$('loc-rows').addEventListener('pointerdown',e=>{ if(e.target.closest&&e.target.closest('.fitbar'))_dragging=true; });
window.addEventListener('pointerup',()=>{ _dragging=false; });

// ── per-station PEAK-TIME slider (11am–7pm wall clock) ──
const peakState={};                          // icao -> wall minutes; null = per-station default
function defPeakWall(ic){                     // default pin = ensemble peak if available,
  const lo=DATA.peak_slider_min!=null?DATA.peak_slider_min:780;
  const hi=DATA.peak_slider_max!=null?DATA.peak_slider_max:1140;
  if(ENS_PEAK[ic]!=null) return Math.max(lo,Math.min(hi,ENS_PEAK[ic]));     // ensemble peak time
  const off=(DATA.tzoff_s&&DATA.tzoff_s[ic]!=null)?DATA.tzoff_s[ic]/3600:0; // else static prior:
  const lst=(DATA.tz&&DATA.tz[ic]!=null)?DATA.tz[ic]:0;                     // LST offset (h)
  const prior=(DATA.peak_prior_lst&&DATA.peak_prior_lst[ic]!=null)
    ?DATA.peak_prior_lst[ic]:(DATA.default_peak_lst!=null?DATA.default_peak_lst:15);
  return Math.max(lo,Math.min(hi,Math.round((prior+(off-lst))*60)));        // clamp to slider
}
function peakOf(ic){ return peakState[ic]!=null?peakState[ic]:defPeakWall(ic); }
function fmtClock(mins){ let h=Math.floor(mins/60),m=((mins%60)+60)%60,ap=h<12?'am':'pm',h12=(h%12)||12;
  return h12+':'+String(m).padStart(2,'0')+ap; }
// Likely window the station settles to its daily high (local), from the last ~3 dry days.
function peakRangeHTML(ic){
  const r=DATA.peak_range&&DATA.peak_range[ic]; if(!r) return '';
  return `<div class="peakrange">⏱ likely daily high reached <b>${fmtClock(r[0])}–${fmtClock(r[1])}</b> local`
    +` <span class="dim">(past 3 days, normal wx)</span></div>`;
}
function peakBarHTML(ic){
  if(!DATA.tzoff_s||DATA.tzoff_s[ic]==null) return '';
  const v=peakOf(ic);
  const lo=DATA.peak_slider_min!=null?DATA.peak_slider_min:780;
  const hi=DATA.peak_slider_max!=null?DATA.peak_slider_max:1140;
  return `<div class="peakbar" data-ic="${ic}" title="drag to set this station's diurnal peak time">`
    +`peak <input type="range" class="pk-h" min="${lo}" max="${hi}" step="15" value="${v}">`
    +`<span class="pk-lab">${fmtClock(v)}</span></div>`;
}
function peakParam(){
  return Object.keys(peakState).filter(ic=>peakState[ic]!=null)
    .map(ic=>`${ic}:${peakState[ic]}`).join(',');
}
$('loc-rows').addEventListener('input',e=>{
  const inp=e.target; if(!inp.classList||!inp.classList.contains('pk-h'))return;
  const bar=inp.closest('.peakbar'); if(!bar)return;
  peakState[bar.dataset.ic]=+inp.value;
  bar.querySelector('.pk-lab').textContent=fmtClock(+inp.value);
});
$('loc-rows').addEventListener('change',e=>{
  const inp=e.target; if(!inp.classList||!inp.classList.contains('pk-h'))return;
  const bar=inp.closest('.peakbar'); refresh(true, bar&&bar.dataset.ic);
});
$('loc-rows').addEventListener('pointerdown',e=>{ if(e.target.closest&&e.target.closest('.peakbar'))_dragging=true; });

// A partial payload (?only=…) covers just the changed station(s); splice its
// per-icao arrays into the cached DATA by icao instead of replacing the whole thing,
// so the other stations' charts/bins/sweep are kept and only one station recomputes.
function mergePartial(P){
  const ics=new Set(P.partial||[]);
  ['charts','forecasts','metar','model_markets','surfaced_sweep','sixmax','settlement_sources'].forEach(k=>{
    const kept=(DATA[k]||[]).filter(e=>!ics.has(e.icao));
    const add=(P[k]||[]).filter(e=>ics.has(e.icao));
    DATA[k]=kept.concat(add);
  });
}
let _recalcN=0;                                // outstanding user-driven refreshes
async function refresh(userDriven, onlyIcao){
  // A slider drag forces a server recompute; gray out the grid and block dragging
  // until it returns.  With onlyIcao we recompute just that one station (fast) and
  // merge it in, instead of recomputing every selected station.
  if(userDriven){ _recalcN++; $('loc-rows').classList.add('recalc'); }
  try{
    const qs=[]; const w=winParam(), pk=peakParam();
    if(w) qs.push('win='+encodeURIComponent(w));
    if(pk) qs.push('peak='+encodeURIComponent(pk));
    if(onlyIcao) qs.push('only='+encodeURIComponent(onlyIcao));
    const r=await fetch('/api/data'+(qs.length?'?'+qs.join('&'):''),{cache:'no-store'});
    const P=await r.json();
    if(P.partial) mergePartial(P); else DATA=P;
    rebuildEnsMaps();
    renderStatus();renderSettlementSources();renderCityMap();renderForecasts();renderSurfaced();renderPositions();renderLocations();renderEnsemble();renderMetar();
  }catch(e){ $('status').innerHTML='<span class="stale">fetch error</span>'; }
  finally{ if(userDriven && --_recalcN<=0){ _recalcN=0; $('loc-rows').classList.remove('recalc'); } }
}
initSurfControls(); initPosExitControls();
refresh(); setInterval(()=>{ if(!_dragging) refresh(); },30000);
</script></body></html>"""

# ── Auto-trade criteria panel (Current positions section) ───────────────────────────
# Rendered from the live constants so the description can never drift from the code.
_LEGACY_CRITERIA_HTML = f"""
<details id="criteria-wrap"><summary class="exitlog-sum">Auto-trade criteria
  <span class="dim">(historical entry rules; buying blocked under current source)</span></summary>
<div class="legend" style="margin-top:6px">
<p style="color:#c33"><b>Current Weather Company settlement has not been validated for
these rules. Auto-buy remains blocked after 2026-08-13 even if its switch is enabled.
NWS observation floors no longer mark current bins impossible.</b></p>
{'' if AUTO_BUY_ENABLED and AUTO_EXIT_ENABLED else
 '<p style="color:#c33"><b>AUTO-TRADING PAUSED (2026-07-10, manual trading): '
 + ('' if AUTO_BUY_ENABLED else 'auto-buy OFF')
 + ('' if AUTO_BUY_ENABLED or AUTO_EXIT_ENABLED else ', ')
 + ('' if AUTO_EXIT_ENABLED else 'auto-exit OFF')
 + '.</b> The historical rules below are inactive.</p>'}
<p><b>Historical NWS-only floor entry (${AUTO_BUY_GUARANTEED_DOLLARS:.0f}/bin — or the remaining cash
balance if less):</b> under the old source assumption, if the
day's confirmed observed high has already climbed above a bin's entire range (the bin is
struck out as impossible — floor = strongest of the 6h-synoptic / hourly-METAR / MADIS 5-min
running max, each band-de-rated), its NO was treated as locked: buy it whenever the NO still
fills below {AUTO_BUY_GUARANTEED_MAX_COST*100:.0f}¢, on fresh obs alone (no edge/peak/dry/synth
gate).</p>
<p><b>Lotto-tail entry (auto-buy — YES contracts only, ${AUTO_BUY_DOLLARS:g}/market, checked
every {AUTO_BUY_CHECK_SEC}s):</b> buy cheap convex YES whose model confidence survives every
robustness stress, and <b>hold to settlement</b> (no stop — the leg's P&amp;L is carried by rare
large payoffs; 2026-07-07 redesign replacing the model-edge NO leg, which backtested at −6% ROI
at every threshold). A contract qualifies only when <i>all</i> hold:</p>
<ul>
  <li><b>Robust probability</b> — worst-case model P(YES) ≥ {AUTO_BUY_TAIL_PMIN:.0%}, where
      worst-case = the minimum over the per-station peak sweep (ensemble peak ± sd) <i>and</i>
      the ±{AUTO_BUY_MAG_SWEEP_F}°F magnitude shifts — the confidence must survive the peak
      landing anywhere in the window and the high running {AUTO_BUY_MAG_SWEEP_F}°F off the
      model either way.</li>
  <li><b>Price cap</b> — YES ask ≤ {AUTO_BUY_TAIL_MAX_PRICE*100:.0f}¢ (win pays ≥
      {(1-AUTO_BUY_TAIL_MAX_PRICE)*100:.0f}¢, loss costs ≤
      {AUTO_BUY_TAIL_MAX_PRICE*100:.0f}¢; widened from the launch 30¢ lottery cap on the
      2026-07-07 ensemble-gate re-sweep — flat plateau 55–80¢).</li>
  <li><b>Min edge</b> — worst-case P(YES) − ask ≥ {AUTO_BUY_TAIL_MIN_EDGE:.0%}.</li>
  <li><b>Ensemble agrees</b> — the ensemble-mean daily high sits <i>inside</i> the bin by
      ≥ {AUTO_BUY_TAIL_ENS_MARGIN_F:g}°F (≤ cap−{AUTO_BUY_TAIL_ENS_MARGIN_F:g} /
      ≥ floor+{AUTO_BUY_TAIL_ENS_MARGIN_F:g}): never bet against ensemble consensus — every
      backtest loser was the model calling the peak early while the ensemble said more rise
      was coming, and settlement landed on the ensemble each time (2026-07-07).</li>
  <li><b>Time window</b> — {AUTO_BUY_TAIL_LOCAL_MIN[0]//60}:00–{AUTO_BUY_TAIL_LOCAL_MIN[1]//60 - 1}:59
      <b>station-local</b> (entering on the late-morning rise fills eventual winners cheaper;
      a per-station gate treats coasts consistently — 2026-07-07 window sweep).</li>
</ul>
<p><b>Exit (auto-exit — checked every {AUTO_EXIT_CHECK_SEC}s):</b> only <b>YES positions</b>
can auto-exit. A YES is invalidated when the observation floor puts the entire YES range
behind the observed high. NO positions have no auto-exit guard: an intraday observation
cannot prove that a NO contract will settle outside its YES range. Model bands, price moves,
take-profit, risk caps, and stale-data fallbacks never trigger auto-exit.</p>
<ul>
  <li>YES observation invalidation is acted on immediately; no second sweep or quote confirmation is required.</li>
  <li>An auto-exited contract remains permanently claimed in the auto-trade ledger, so it
      cannot be bought again and the one-entry-per-station/event-date cap remains intact.</li>
</ul>
<p class="dim">Live order placement is {"<b>ARMED</b>" if AUTO_EXIT_ARMED else "in dry-run"} on this host.</p>
</div></details>"""
CRITERIA_HTML = f"""
<details id="criteria-wrap"><summary class="exitlog-sum">Auto-trade criteria
  <span class="dim">(fixed entry rule, independent of the display sliders)</span></summary>
<div class="legend" style="margin-top:6px">
<p><b>Status:</b> auto-trade is {"enabled" if AUTO_TRADE_ENABLED else "disabled"}; auto-exit is
{"enabled" if AUTO_EXIT_ENABLED else "disabled"}; live orders are
{"armed" if AUTO_EXIT_ARMED else "in dry-run because the live-order arm is off"}.</p>
<p><b>Entry:</b> when the newest robust opportunity surface rule qualifies, place exactly
${AUTO_TRADE_DOLLARS:.2f} on the market-favored side: YES when the YES midpoint is at least
50%, otherwise NO. The executable quote is YES ask for YES and 100% minus YES bid for NO.</p>
<ul>
  <li>Station-local decision time is {AUTO_TRADE_LOCAL_MIN[0]//60:02d}:00–{AUTO_TRADE_LOCAL_MIN[1]//60:02d}:00,
      with less than 2.5 hours to the ensemble peak.</li>
  <li>The model probability must remain robust across the ensemble peak ±1 standard deviation
      sweep and both ±{AUTO_BUY_MAG_SWEEP_F}°F magnitude shifts.</li>
  <li>The executable favored side must cost at least <b>{AUTO_TRADE_MIN_SIDE_PRICE_CENTS}¢</b>.</li>
  <li>Fixed minimum robust gap: <b>{AUTO_TRADE_MIN_ROBUST_GAP_CENTS}¢</b> after executable cost and estimated taker fee.</li>
  <li>Fixed minimum maximum profit: <b>{AUTO_TRADE_MIN_PROFIT_CENTS}¢</b> after estimated taker fee.</li>
  <li>The independent ensemble mean must select the same contract side, and the hybrid and ensemble
      projected highs must be within <b>{AUTO_TRADE_MAX_ENSEMBLE_DISTANCE_F:.1f}°F</b>.</li>
  <li>The selected forecast's newest temperature cutoff must be no more than
      <b>{AUTO_TRADE_MAX_OBSERVATION_AGE_SEC // 60} minutes old</b>; a missing, delayed, or
      clock-inconsistent cutoff blocks the order.</li>
  <li>No order is placed when a position already exists for the ticker.</li>
  <li>At most <b>{AUTO_TRADE_MAX_PER_LOCATION_EVENT}</b> automatic entry is allowed per station and event date.</li>
</ul>
<p><b>At-most-once guard:</b> before a live order request, the ticker is recorded in
<code>{AUTO_TRADE_LEDGER}</code>. A filled or uncertain request stays blocked across a restart; an
explicit exchange response with zero fills releases the reservation so a still-qualified opportunity
may be retried. Manual operator actions remain separate.</p>
<p><b>Audit:</b> every surfaced candidate decision records its timestamp, ticker, side, event date,
bin, model probability arrays, predicted high, observed high, ensemble values, executable quote,
fee, robust gap, maximum profit, exact forecast cutoff/age, thresholds, and order result or skip
reason in the local ledger.</p>
<p><b>Frozen-threshold research:</b> otherwise-qualified candidates are appended every sweep to
<code>{AUTO_TRADE_CANDIDATE_LEDGER}</code> with fixed 5¢, 10¢, and 15¢ payoff pass/fail fields.</p>
<p class="dim">The dashboard's robust-gap and minimum-profit sliders only change what is displayed.
Auto-trade always uses a {AUTO_TRADE_MIN_SIDE_PRICE_CENTS}¢ favored-side floor,
{AUTO_TRADE_MIN_ROBUST_GAP_CENTS}¢ robust gap, and {AUTO_TRADE_MIN_PROFIT_CENTS}¢ remaining profit.</p>
</div></details>"""
HTML = HTML.replace("__CRITERIA__", CRITERIA_HTML)


@app.route("/")
def index():
    return render_template_string(HTML)


def start_background():
    reload_today()
    reload_sixmax_today()               # restore today's NWS 6h-max proxy
    refresh_madis()                     # prime the data source before first request
    refresh_metar()                     # prime the official hourly-METAR overlay
    refresh_sixmax()                    # prime the NWS 6-hour-max proxy
    refresh_prices()                    # prime live Kalshi quotes
    refresh_positions()                 # prime your open Kalshi positions (also for the first exit check)
    threading.Thread(target=forecast_snapshot_writer_loop, daemon=True).start()
    threading.Thread(target=refresher_loop, daemon=True).start()
    threading.Thread(target=nws_cli_loop, daemon=True).start()
    threading.Thread(target=auto_exit_loop, daemon=True).start()


def nws_cli_loop():
    """Keep slower public climate-report requests off the observation poller."""
    while True:
        try:
            refresh_nws_cli()
        except Exception as e:
            with LOCK:
                STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("nws_cli")]
                STATE["errors"].append(f"nws_cli: {e}")
        time.sleep(6 * 3600)


def auto_exit_loop():
    """Dedicated thread for the auto-exit + auto-buy sweeps: kept off the data-refresh loop
    because an order can block for many seconds of FAK retries.  Exits and entries share this
    one thread so two order flows never submit concurrently."""
    last = last_buy = 0.0
    while True:
        try:
            if time.time() - last >= AUTO_EXIT_CHECK_SEC:
                auto_exit_check()
                last = time.time()
            if time.time() - last_buy >= AUTO_BUY_CHECK_SEC:
                auto_buy_check()
                last_buy = time.time()
        except Exception as e:
            with LOCK:
                STATE["errors"] = [x for x in STATE["errors"] if not x.startswith("auto_exit")] \
                                  + [f"auto_exit loop: {e}"]
        time.sleep(5)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    start_background()
    print(f"Live dashboard at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)
