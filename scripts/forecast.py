#!/usr/bin/env python3
"""
Diurnal daily-HIGH forecast (shared by collector.py and dashboard.py).

Air temperature over a day is dominated by a single 24-hour cycle, so we fit a
truncated Fourier series (harmonic regression) by ordinary least squares and read
the day's predicted high — its value, a 95% uncertainty, and the time the peak is
reached — off the fitted curve.  See docs/research/forecast/FORECAST_MODEL.md
for the full write-up.

Pure Python (no numpy) to stay memory-light on the 2 GB collector box.
"""
import math, random

W1 = 2 * math.pi / 86400.0      # one cycle / 24 h  (diurnal fundamental)
W2 = 2 * math.pi / 43200.0      # one cycle / 12 h  (asymmetry harmonic)
PEAK_SEC = 15.0 * 3600          # local time the 24-h fundamental is pinned to peak at
Z95 = 1.96
# MADIS hfmetar temperature is round-to-nearest whole °C (verified: mean residual
# vs the 0.1°C T-group ≈ 0 over 79 pairs).  So every reading is uniform over a
# symmetric ±0.5°C = ±0.9°F band.  Q_HALF_F is that half-width; Q_STD is the std of
# a uniform of full width 1°C (=1.8°F): 1.8/√12.  We propagate this everywhere so
# the fit/high never claims precision finer than the feed actually has.
Q_HALF_F = 0.9
Q_STD = 1.8 / math.sqrt(12.0)   # ≈ 0.52 °F
HORIZON_SEC = 5 * 3600          # how far past the last reading the curve is drawn
STEP_SEC = 600                  # sampling step for the curve / high search
SIM_STEP_SEC = 900              # Monte-Carlo step for the daily-high distribution
N_SIMS = 2500                   # paths per daily-high distribution
# One-sided, per-station-adaptive sanity ceiling on the predicted high (°F).  NOT a
# prior — it never pulls a realistic fit.  A morning fit can extrapolate an impossible
# afternoon peak (KDEN 137°F); we forbid the predicted high from exceeding the running
# observed max by more than MAX_REMAINING_RISE_F.  Because it is anchored to each
# station's OWN obs_max it is naturally tight where it must be (Phoenix, already at 91°F
# at dawn) and loose where the day really can still climb — a single global amplitude
# cap can't do that (it must clear Denver's genuine ~18°F swing, far too big for
# Phoenix).  Crucially it is afternoon-safe: by the time you'd trade, obs_max is within
# a few °F of the true high, so obs_max + 22°F is never reached and the prediction is
# returned exactly as the data gives it — zero bias.  Propagated to the daily-high
# Monte-Carlo and the drawn band so the table, chart, and signals stay consistent.
MAX_REMAINING_RISE_F = 22.0
# Turnover guard.  The pinned solar cosine always slopes UP toward mid-afternoon, so on
# a day that has demonstrably already rolled over (sea-breeze cap at a coastal station,
# a frontal passage) the fit keeps extrapolating phantom afternoon rise the data has
# ruled out — e.g. Boston peaking ~10:00 then falling, while the model still bets on a
# 3-4pm high.  When we can SEE the turnover in the observations we forbid any further
# rise: cap the curve / band / predicted-high / Monte-Carlo at the observed max plus its
# own measurement band.  A flat TOP (temps holding within the quantization band of the
# max) is deliberately NOT a turnover — the drop must exceed TURNOVER_DROP_F — so broad
# desert plateaus (Phoenix) are untouched; only a genuine decline trips it.
TURNOVER_WINDOW_SEC = 45 * 60      # look-back: is the recent temp still near the max?
TURNOVER_MIN_SINCE_SEC = 75 * 60   # the max must be at least this old to call a turnover
TURNOVER_DROP_F = 2.0              # …and temps must have since fallen this far below it


def _solve(A, b):
    """Return (x, Ainv) for the n×n system A·x = b, or (None, None) if singular."""
    n = len(A)
    M = [A[i][:] + [1.0 if i == j else 0.0 for j in range(n)] + [b[i]]
         for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            return None, None
        M[col], M[piv] = M[piv], M[col]
        d = M[col][col]
        M[col] = [v / d for v in M[col]]
        for r in range(n):
            if r != col and M[r][col]:
                f = M[r][col]
                M[r] = [a - f * c for a, c in zip(M[r], M[col])]
    x = [M[i][2 * n] for i in range(n)]
    Ainv = [M[i][n:2 * n] for i in range(n)]
    return x, Ainv


def _chol(M):
    """Lower-triangular Cholesky factor L (L·Lᵀ = M) for a small SPD matrix."""
    n = len(M)
    L = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                d = M[i][i] - s
                L[i][j] = math.sqrt(d) if d > 0 else 0.0
            else:
                L[i][j] = (M[i][j] - s) / L[j][j] if L[j][j] > 1e-12 else 0.0
    return L


def distribution_quantile(dist, probability):
    """Smallest outcome whose cumulative probability reaches the requested level."""
    if not dist or not 0 <= probability <= 1:
        raise ValueError("a nonempty distribution and probability in [0, 1] are required")
    total = sum(dist.values())
    if total <= 0 or any(v < 0 for v in dist.values()):
        raise ValueError("probability mass must be nonnegative with a positive total")
    target = probability * total
    cumulative = 0.0
    for outcome, mass in sorted(dist.items()):
        cumulative += mass
        if cumulative >= target:
            return outcome
    return max(dist)


def fit_and_predict(temps, horizon_sec=HORIZON_SEC, step_sec=STEP_SEC,
                    day_end_epoch=None, n_sims=N_SIMS, halfwidths=None,
                    peak_end_epoch=None, max_remaining_rise=MAX_REMAINING_RISE_F,
                    wx_state=None, peak_sec=PEAK_SEC, rng=None,
                    running_max_temps=None, running_max_halfwidths=None):
    """Fit the diurnal model to one day's observations and predict the daily high.

    ``temps`` is the subset of a measurement day used to fit the harmonic curve.
    ``running_max_temps`` may contain the complete measurement day; when supplied,
    its maximum anchors the already-observed daily high without forcing overnight
    or dawn observations into the regression.  Returns a dict, or ``None`` when
    there are too few points to fit:

        predicted_high   float °F   max of the drawn (persistence-corrected) curve, >= obs max
        high_ci95        float °F   95% half-width of the high estimate
        peak_time_epoch  float      unix time of the predicted peak
        peak_reached     bool       peak time is at/behind the last reading
        n                int        observations used
        model            str        "harmonic-{p}" ("a" = solar-phase-pinned; p=2/3, or 3/5 free)
        sigma            float      residual std-dev of the fit (°F)
        rho1             float      lag-1 residual autocorrelation
        line             [[t,ŷ]]    forecast curve, last reading -> +horizon
        band             [[t,lo,hi]] 95% prediction band over the same span
        high_dist        {int:p}    P(daily high == k °F), or None

    The band is an AR(1) prediction interval: it starts narrow right after the
    last reading (the current anomaly is known) and fans out to the residual
    spread, with the central line carrying that anomaly forward (persistence
    correction).  ``high_dist`` is a running-max Monte-Carlo over the rest of the
    day, computed only when ``day_end_epoch`` (local midnight, unix) is supplied.

    ``wx_state`` (optional) makes the forecast weather-aware: a dict with
    ``rise_factor`` (scales the remaining-rise ceiling, Lever 1) and
    ``sigma_factor`` (scales the predictive spread, Lever 2), as produced by
    ``fetch_metar.classify_wx``.  Active precip/fog caps how far the afternoon can
    still climb and widens the band; ``None`` (or the identity factors a dry day
    yields) leaves the model unchanged.  See
    docs/research/intraday-weather/08-precipitation-and-weather-effects.md.
    """
    # A caller-owned generator makes concurrent dashboard requests reproducible
    # without reseeding or consuming another request's random stream.
    rng = rng if rng is not None else random
    if day_end_epoch is not None and (not isinstance(n_sims, int) or n_sims <= 0):
        raise ValueError("n_sims must be a positive integer")
    if not temps:
        return None
    # Weather modulation (Levers 1 & 2).  Default = identity: a dry day, a missing
    # wx_state, or a stale reading the caller chose not to pass all behave exactly
    # as before.
    rise_factor = float(wx_state.get("rise_factor", 1.0)) if wx_state else 1.0
    sigma_factor = float(wx_state.get("sigma_factor", 1.0)) if wx_state else 1.0
    # Recovery timescale for the horizon-decaying cap: the rain suppression applies
    # hard at the last reading and relaxes back toward full headroom over ~tau, so a
    # clearing afternoon is allowed to recover (a passing shower doesn't cap the whole
    # day).  Set from T−Td upstream; default ~3 h.  Only matters when rise_factor < 1.
    tau_h = (wx_state.get("tau_recover_h") if wx_state else None)
    tau_recover = (tau_h if tau_h else 3.0) * 3600.0
    # Each observation carries a measurement half-width (°F): whole-°C MADIS points
    # are ±Q_HALF_F, hourly METAR points are ±0.5°F (whole-°F resolution — they only
    # *look* 0.1°C; see METAR_HW_F).  Mixing them lets the tighter points pin the
    # curve and the peak (the seed for
    # the running-max sim) when one lands at/above the running max.  ``halfwidths``
    # is parallel to ``temps``; default = all MADIS-quantized (reproduces the old
    # behaviour exactly).  The OLS fit still weights points equally — the residual
    # is dominated by genuine sub-harmonic weather noise, not measurement error, so
    # optimal weights are ~equal anyway; the precise points earn their keep by
    # entering the cloud and by giving the peak a tight band.
    temps = list(temps)
    hw_in = list(halfwidths) if halfwidths is not None else [Q_HALF_F] * len(temps)
    trip = sorted(zip(temps, hw_in), key=lambda x: x[0][0])
    pts = [t for t, _ in trip]
    if len(pts) < 6:
        return None
    t0 = pts[0][0]
    obs = [(t - t0, f) for t, f in pts]
    n = len(obs)
    span = obs[-1][0]
    use2 = n >= 12 and span >= 6 * 3600        # add 12-h harmonic only when rich

    # Solar-phase-PINNED harmonic fit (amplitudes only).  A free-phase fit (cos+sin per
    # harmonic) lets the peak TIME float, but on the trimmed intraday arc that phase is
    # not reliably identifiable — it's dominated by noise, so the fit blows up and the
    # predicted high swings wildly with the fit window (measured: median window-spread
    # 12.5°F free vs 0.9°F pinned, ~14× worse; 17/19 stations unstable free vs 3/19
    # pinned).  We therefore PIN both harmonic phases to the solar clock and fit only
    # their amplitudes: the 24-h fundamental peaks at PEAK_SEC (15:00 local), the 12-h
    # asymmetry harmonic at PEAK2_SEC (~14:00; fast-warm / slow-cool).  This costs a
    # small phase bias — but it's tiny: sweeping the pin 14:00↔16:00 moves the predicted
    # high a median of only 1.7°F, far below the ~12°F variance it removes, so pinning is
    # both far more stable AND more accurate in practice.  ``phase_off`` maps relative fit
    # time t back to absolute local time (t0 is the first obs).  Needs local midnight
    # (from day_end_epoch); falls back to a free-phase fit only when it's unknown.
    local_mid = day_end_epoch - 86400.0 if day_end_epoch is not None else None
    pinned = local_mid is not None
    phase_off = (t0 - local_mid) if pinned else 0.0

    # ``peak_sec`` is the pinned peak (seconds since LST midnight); default 15:00 LST,
    # overridable per station by the dashboard's 1pm-5pm peak-time slider.  We pin ONLY
    # the 24-h fundamental, so the fitted curve peaks EXACTLY at peak_sec — the slider,
    # the chart peak marker, and the prediction all agree.  The 12-h asymmetry harmonic
    # is dropped in the pinned model: with a fixed phase it shifted the COMBINED peak off
    # the set time (sometimes to absurd hours, e.g. an 18:00 peak), broke slider↔peak
    # consistency, and was a source of instability (negative-amplitude midnight humps).
    def basis(t):
        if pinned:
            return [1.0, math.cos(W1 * (t + phase_off - peak_sec))]
        b = [1.0, math.cos(W1 * t), math.sin(W1 * t)]
        if use2:
            b += [math.cos(W2 * t), math.sin(W2 * t)]
        return b

    p = len(basis(0.0))
    if n <= p:
        return None

    XtX = [[0.0] * p for _ in range(p)]
    Xty = [0.0] * p
    for t, y in obs:
        bx = basis(t)
        for i in range(p):
            Xty[i] += bx[i] * y
            for j in range(p):
                XtX[i][j] += bx[i] * bx[j]
    beta, XtXinv = _solve(XtX, Xty)
    if beta is None:
        return None

    fitted = [sum(beta[i] * bx[i] for i in range(p)) for t, y in obs for bx in (basis(t),)]
    resid = [y - fh for (t, y), fh in zip(obs, fitted)]
    sse = sum(r * r for r in resid)
    dof = n - p
    sigma = math.sqrt(sse / dof) if dof > 0 else 0.0

    # Quantization-aware: the observations are whole-°C band MIDPOINTS, so the OLS
    # central fit is unchanged (a symmetric error leaves the midpoint the best
    # input).  But the predictive spread must not fall below the ±0.9°F measurement
    # band — a deceptively smooth day would otherwise claim sub-quantization
    # certainty — so floor the residual std at the quantization std.
    sigma = max(sigma, Q_STD)
    # Lever 2: present weather (rain/fog) makes the rest of the day genuinely less
    # predictable, so inflate the PREDICTIVE spread used by the band and the
    # daily-high Monte-Carlo.  The reported ``sigma`` stays the raw fit residual;
    # ``sigma_pred`` carries the inflation.  For precip the upper tail it adds is
    # then clipped by the (lowered) Lever-1 ceiling below, yielding the correct
    # downside-skewed widening; for fog-only the cap is gentle so both tails widen.
    sigma_pred = sigma * sigma_factor
    t_last = obs[-1][0]

    # Residual AR(1) / Ornstein-Uhlenbeck structure.  Intraday temperature
    # residuals are strongly autocorrelated, so the classic iid band is the wrong
    # shape.  Estimate a lag-1 autocorrelation, turn it into a correlation time
    # ``tau``, and carry the last residual forward: the band then starts narrow at
    # the last reading and fans out to the residual spread, and the central line
    # is persistence-corrected.  A non-positive autocorrelation collapses to the
    # near-iid behaviour (tau small -> the fan-out term saturates immediately).
    e_last = resid[-1]
    num = sum(resid[i] * resid[i - 1] for i in range(1, n))
    den = sum(resid[i - 1] ** 2 for i in range(1, n))
    rho1 = num / den if den > 1e-9 else 0.0
    rho1 = max(1e-3, min(0.999, rho1))
    diffs = [obs[i][0] - obs[i - 1][0] for i in range(1, n)]
    dt_med = sorted(diffs)[len(diffs) // 2] if diffs else 3600.0
    tau = -dt_med / math.log(rho1)              # >0; small rho1 -> fast fan-out

    def predict_mean(t):
        bx = basis(t)
        return sum(beta[i] * bx[i] for i in range(p)), bx

    def se_at(t):
        yhat, bx = predict_mean(t)
        q = sum(bx[a] * sum(XtXinv[a][c] * bx[c] for c in range(p)) for a in range(p))
        delta = max(0.0, t - t_last)
        fan = 1.0 - math.exp(-2.0 * delta / tau)     # AR(1) residual fan-out
        return yhat, sigma_pred * math.sqrt(max(0.0, fan + q))

    def center_at(t):
        yhat, _ = predict_mean(t)
        delta = t - t_last
        corr = e_last * math.exp(-delta / tau) if delta >= 0 else 0.0
        return yhat + corr                           # persistence-corrected mean

    # Per-station sanity ceiling (see MAX_REMAINING_RISE_F): the day can't be predicted
    # to rise more than this above the running observed max.  obs-anchored, so it self-
    # scales per station and never binds an afternoon fit.  Applied to the drawn curve/
    # band, the predicted high, and the running-max Monte-Carlo so all three agree.
    # Lever 1 (horizon-decaying): scale the remaining-rise headroom by weather, but
    # let the cap RELAX with forecast horizon.  At the last reading the cap is tight
    # (rise_factor × max_rise — rain pins the near term near the wet-bulb); over
    # ~tau_recover it relaxes back to the full dry-day headroom, so a clearing day can
    # recover.  A dry day (rise_factor = 1) is the flat ceiling as before — and even
    # under rain the cap never exceeds obs_max + max_remaining_rise, so the original
    # morning-blow-up guard is fully preserved.  Floored at obs_max: never fights data.
    # The regression window and the physical running maximum are different inputs.
    # A trimmed fit can exclude dawn noise, but it must not erase a warmer reading
    # that already happened during the same settlement day.
    max_temps = list(running_max_temps) if running_max_temps is not None else temps
    max_hws = (list(running_max_halfwidths) if running_max_halfwidths is not None
               else ([Q_HALF_F] * len(max_temps) if running_max_temps is not None
                     else hw_in))
    if len(max_temps) != len(max_hws):
        raise ValueError("running_max_halfwidths must parallel running_max_temps")
    max_trip = sorted(zip(max_temps, max_hws), key=lambda x: x[0][0])
    max_i = max(range(len(max_trip)), key=lambda i: max_trip[i][0][1])
    observed_day_max = max_trip[max_i][0][1]
    observed_day_max_hw = max_trip[max_i][1]
    obs_max_val = observed_day_max

    # Turnover detection (see TURNOVER_* notes): the day has rolled over when the running
    # max happened a while ago AND the temperature has since dropped clearly below it.
    # Turnover itself uses the regression-window peak and recent fitted observations;
    # the full-day maximum separately remains the physical floor and simulation seed.
    imax = max(range(n), key=lambda i: obs[i][1])
    fit_obs_max = obs[imax][1]
    # Time since the max was LAST seen (not first): a re-touch of the max resets the
    # clock, so an oscillating-near-the-top station is not mistaken for a clean turnover.
    t_peak_last = max(tt for tt, v in obs if v >= fit_obs_max - 1e-9)
    since_peak = t_last - t_peak_last
    recent = [v for tt, v in obs if tt >= t_last - TURNOVER_WINDOW_SEC]
    recent_max = max(recent) if recent else obs[-1][1]
    rolled_over = (since_peak >= TURNOVER_MIN_SINCE_SEC
                   and recent_max <= fit_obs_max - TURNOVER_DROP_F)
    # On a confirmed turnover the high is in: forbid the forward path from exceeding the
    # observed max at all.  The residual settlement spread then comes ONLY from the peak
    # reading's own measurement band (the full-day Monte-Carlo seed), not
    # from further extrapolated climbing — so the high_dist concentrates on the true value
    # of the observed peak instead of piling against a rounded-up cap.  ``inf`` (no
    # turnover) leaves the cap entirely unchanged.
    turn_cap = max(observed_day_max, fit_obs_max) if rolled_over else float("inf")

    def cap_at(t):
        if rise_factor >= 1.0:
            base = obs_max_val + max_remaining_rise           # dry: flat, unchanged
        else:
            dt = max(0.0, t - t_last)
            frac = rise_factor + (1.0 - rise_factor) * (1.0 - math.exp(-dt / tau_recover))
            base = obs_max_val + max_remaining_rise * frac
        return min(base, turn_cap)                            # turnover guard (usually inf)

    # Forecast curve + AR(1) band for plotting (last reading -> +horizon).
    steps = max(1, int(horizon_sec // step_sec))
    line, band = [], []
    for i in range(steps + 1):
        tt = t_last + horizon_sec * i / steps
        cap = cap_at(tt)
        c = min(center_at(tt), cap)
        _, se = se_at(tt)
        line.append([t0 + tt, round(c, 2)])
        band.append([t0 + tt, round(c - Z95 * se, 2), round(min(c + Z95 * se, cap), 2)])

    # Daily high = max of the fitted mean curve.  The search must run deep enough to
    # actually REACH the afternoon peak, not just the (short) display horizon — early
    # in the day the curve is still climbing at +horizon, so a horizon-bounded search
    # pins the "high" to a still-rising edge.  Search out to ``peak_end_epoch`` (the
    # 6pm-local cap the caller passes) when given; the daily high is essentially always
    # reached by then, and the cap stops the anchored curve being read absurdly far
    # out.  The visible line/band above are unchanged (still only horizon_sec long).
    search_rel = ((peak_end_epoch - t0) if peak_end_epoch is not None
                  else span + horizon_sec)
    search_rel = max(search_rel, span)            # never search less than observed span
    gsteps = max(1, int(search_rel // step_sec))
    # Read the high off the SAME curve we draw and the Monte-Carlo simulates: the
    # persistence-corrected mean ``center_at`` (raw harmonic mean + the AR(1) anomaly
    # e_last·exp(−Δ/tau) carried forward from the last reading), clipped at the decaying
    # sanity cap.  Using the raw ``predict_mean`` here instead put the purple
    # predicted-high marker off the visible curve whenever the last residual was non-zero
    # and the peak was near the last reading; center_at keeps the marker ON the curve and
    # consistent with the high_dist sim (whose paths also start from e_last).  For t ≤
    # t_last the correction is zero, so the historical arc is unchanged.
    hi_v = hi_t = None
    for i in range(gsteps + 1):
        tt = search_rel * i / gsteps
        c = min(center_at(tt), cap_at(tt))
        if hi_v is None or c > hi_v:
            hi_v, hi_t = c, tt

    # The full-day observed maximum and its measurement width were computed above.
    # Peak-latch gate: flagging peak_reached (and collapsing the predicted high onto the
    # running obs max with a near-zero CI) is only legitimate when the day is actually
    # done.  "Done" means EITHER a confirmed turnover (``rolled_over``) OR the clock has
    # reached the pinned/ensemble peak time (last reading's LST-seconds ≥ peak_sec).  This
    # must gate BOTH ways the peak can land in the past:
    #   (a) the obs-max branch (a single high reading meets the curve ceiling — Miami at
    #       noon), and
    #   (b) the curve-peak branch, where on a flat / heavily-quantized morning the fitted
    #       amplitude is ~0 so the persistence-corrected curve's argmax ``hi_t`` collapses
    #       onto the just-ticked-up last reading (LA's marine-layer morning), firing
    #       peak_reached even though peak_sec is still hours ahead.
    # When we are NOT yet done, the peak is by construction still ahead at the pin, so we
    # force ``peak_rel`` to the pinned peak time: peak_reached stays False and peak_se is
    # read forward (with AR(1) fan-out) instead of collapsing.  Unpinned fits have no
    # trustworthy peak time, so they keep the old obs-vs-curve behaviour.
    last_lst = t_last + phase_off                 # last reading in seconds-since-LST-midnight
    peak_rel_pinned = (peak_sec - phase_off) if pinned else hi_t   # pin in t-relative coords
    latch_ok = rolled_over or (not pinned) or (last_lst >= peak_sec)
    if not latch_ok:                             # day not done -> peak is still ahead at the pin
        peak_rel = peak_rel_pinned
        # Floor at the running obs max: the day can never finish below what's already been
        # measured.  The mean stays here while peak_rel sits in the future, so the CI (and
        # the running-max MC) carry the still-open afternoon upside instead of collapsing.
        predicted_high = max(hi_v, observed_day_max)
    elif observed_day_max >= hi_v:               # done, and obs max already above curve peak
        peak_rel = max(obs, key=lambda q: q[1])[0]
        predicted_high = observed_day_max
    else:                                        # done, curve peak above obs (already cap-clipped)
        peak_rel = hi_t
        predicted_high = max(hi_v, observed_day_max)
    peak_se = se_at(peak_rel)[1]

    # Daily-high distribution via running-max Monte-Carlo (the contracts settle on
    # a binned integer max, which is an order statistic, not a Gaussian draw).
    # Each path carries TWO sources of uncertainty: (a) a coherent draw of the fit
    # coefficients β* ~ N(β, σ²(XᵀX)⁻¹) — the amplitude/phase uncertainty that
    # dominates early in the day and shifts the whole afternoon together; and
    # (b) the AR(1) residual noise on top.  We take max(running_max, peak) each
    # path and round to integer °F; the max() lock collapses the spread to ~0 as
    # the realised peak is approached.  Only runs when the caller passes the local
    # day-end epoch (it knows each station's timezone).
    high_dist = None
    if day_end_epoch is not None:
        # Run the running-max sim only to the SAME horizon the predicted-high search uses
        # (peak_end_epoch ≈ 6pm local), NOT to local midnight.  The daily high is always
        # reached by then; simulating into the cooling evening/night adds no real upside
        # and lets an imperfect fit climb back (e.g. a negative-amplitude pin that peaks
        # at 3am) — which would put phantom high mass in the distribution, inconsistent
        # with the curve/band/predicted-high.  Always run at least one step past now so a
        # past-peak station still yields a distribution concentrated at the realised max.
        sim_cap = peak_end_epoch if peak_end_epoch is not None else day_end_epoch
        sim_end = min(day_end_epoch, sim_cap) - t0
        sim_end = max(sim_end, t_last + SIM_STEP_SEC)
        if sim_end > t_last:
            nsteps = max(1, min(160, int((sim_end - t_last) / SIM_STEP_SEC)))
            dt = (sim_end - t_last) / nsteps
            bvecs = [basis(t_last + dt * i) for i in range(1, nsteps + 1)]
            caps = [cap_at(t_last + dt * i) for i in range(1, nsteps + 1)]  # decaying cap
            L = _chol(XtXinv)                         # coeff-covariance factor / σ
            rho = math.exp(-dt / tau)
            sd_inn = sigma_pred * math.sqrt(max(0.0, 1.0 - rho * rho))
            counts = {}
            for _ in range(n_sims):
                z = [rng.gauss(0.0, 1.0) for _ in range(p)]
                bstar = [beta[a] + sigma_pred * sum(L[a][k] * z[k] for k in range(a + 1))
                         for a in range(p)]
                # The observed running max's true value is uniform over its own
                # measurement band: ±0.9°F for a whole-°C MADIS peak,
                # but only ±0.5°F if a whole-°F METAR/SPECI reading is the max
                # — collapsing the high distribution onto that value.
                e = e_last
                pk = observed_day_max + rng.uniform(-observed_day_max_hw,
                                                     observed_day_max_hw)
                for bv, cap in zip(bvecs, caps):
                    m = sum(bstar[a] * bv[a] for a in range(p))
                    e = rho * e + rng.gauss(0.0, sd_inn)
                    v = min(m + e, cap)               # clip at the step's decaying cap
                    if v > pk:
                        pk = v
                k = math.floor(pk + 0.5)
                counts[k] = counts.get(k, 0) + 1
            inv = 1.0 / n_sims
            # Keep the probability measure normalized internally. Round only at
            # display boundaries, not before moments, quantiles, or bin sums.
            high_dist = {k: c * inv for k, c in sorted(counts.items())}

    return {
        "predicted_high": round(predicted_high, 1),
        "high_ci95": round(Z95 * peak_se, 1),
        "peak_time_epoch": t0 + peak_rel,
        "peak_reached": peak_rel <= t_last + 1,
        "n": n,
        "model": f"harmonic-{p}{'a' if pinned else ''}",   # 'a' = solar-anchored (phase pinned)
        "sigma": round(sigma, 2),
        "rho1": round(rho1, 3),
        "line": line,
        "band": band,
        "high_dist": high_dist,
        # present-weather adjustment that was applied, for display ("light precip",
        # "fog/mist", …); None when dry / no wx_state / identity factors.
        "wx_adj": (wx_state.get("label") if wx_state and
                   (rise_factor != 1.0 or sigma_factor != 1.0) else None),
    }
