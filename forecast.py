#!/usr/bin/env python3
"""
Diurnal daily-HIGH forecast (shared by collector.py and dashboard.py).

Air temperature over a day is dominated by a single 24-hour cycle, so we fit a
truncated Fourier series (harmonic regression) by ordinary least squares and read
the day's predicted high — its value, a 95% uncertainty, and the time the peak is
reached — off the fitted curve.  See FORECAST_MODEL.md for the full write-up.

Pure Python (no numpy) to stay memory-light on the 2 GB collector box.
"""
import math, random

W1 = 2 * math.pi / 86400.0      # one cycle / 24 h  (diurnal fundamental)
W2 = 2 * math.pi / 43200.0      # one cycle / 12 h  (asymmetry harmonic)
PEAK_SEC = 15.0 * 3600          # local hour the 24-h diurnal fundamental peaks at
PEAK2_SEC = 14.0 * 3600         # local hour the 12-h asymmetry harmonic peaks at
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


def fit_and_predict(temps, horizon_sec=HORIZON_SEC, step_sec=STEP_SEC,
                    day_end_epoch=None, n_sims=N_SIMS, halfwidths=None,
                    peak_end_epoch=None, max_remaining_rise=MAX_REMAINING_RISE_F):
    """Fit the diurnal model to one day's observations and predict the daily high.

    ``temps`` is an iterable of ``(epoch_seconds, temp_f)`` for a single
    measurement day (any order).  Returns a dict, or ``None`` when there are too
    few points to fit:

        predicted_high   float °F   max of the fitted curve (>= observed max)
        high_ci95        float °F   95% half-width of the high estimate
        peak_time_epoch  float      unix time of the predicted peak
        peak_reached     bool       peak time is at/behind the last reading
        n                int        observations used
        model            str        "harmonic-{p}" ("a" suffix = solar-anchored)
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
    """
    if not temps:
        return None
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
    hws = [h for _, h in trip]
    if len(pts) < 6:
        return None
    t0 = pts[0][0]
    obs = [(t - t0, f) for t, f in pts]
    n = len(obs)
    span = obs[-1][0]
    use2 = n >= 12 and span >= 6 * 3600        # add 12-h harmonic only when rich

    # Solar-phase anchoring (fixes Gap A — see recent-weather-forecast/01).  A free
    # OLS fit of cos(W1·t)+sin(W1·t) over a morning-only / non-sinusoidal arc is
    # ill-conditioned: the diurnal amplitude and phase are nearly unidentified, so
    # the afternoon peak drifts hours late and the extrapolated curve blows up — the
    # "afternoon curve still climbing / absurd high" failure.  When local midnight is
    # known (derived from day_end_epoch) we pin BOTH harmonics' phases and fit only
    # their AMPLITUDES: the 24-h fundamental peaks at PEAK_SEC and the 12-h harmonic
    # at PEAK2_SEC (~1 h earlier, encoding the fast-warm / slow-cool asymmetry).  That
    # makes the system tiny (p = 2 or 3) and well-conditioned, so the curve can no
    # longer run away, while the amplitudes keep the high data-driven.  (Pinning the
    # fundamental alone is insufficient — the still-free 12-h pair explodes on a
    # smooth partial arc.)  ``phase_off`` is the time-of-day of the first observation,
    # mapping the relative fit time ``t`` back to absolute local time so all the range
    # / band / Monte-Carlo logic below is unchanged.  Falls back to the old free-phase
    # fit when local midnight is unknown (no day_end_epoch).
    local_mid = day_end_epoch - 86400.0 if day_end_epoch is not None else None
    anchored = local_mid is not None
    phase_off = (t0 - local_mid) if anchored else 0.0

    def basis(t):
        if anchored:
            b = [1.0, math.cos(W1 * (t + phase_off - PEAK_SEC))]
            if use2:
                b += [math.cos(W2 * (t + phase_off - PEAK2_SEC))]
        else:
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
        return yhat, sigma * math.sqrt(max(0.0, fan + q))

    def center_at(t):
        yhat, _ = predict_mean(t)
        delta = t - t_last
        corr = e_last * math.exp(-delta / tau) if delta >= 0 else 0.0
        return yhat + corr                           # persistence-corrected mean

    # Per-station sanity ceiling (see MAX_REMAINING_RISE_F): the day can't be predicted
    # to rise more than this above the running observed max.  obs-anchored, so it self-
    # scales per station and never binds an afternoon fit.  Applied to the drawn curve/
    # band, the predicted high, and the running-max Monte-Carlo so all three agree.
    obs_max_val = max(y for _, y in obs)
    ceiling = obs_max_val + max_remaining_rise

    # Forecast curve + AR(1) band for plotting (last reading -> +horizon).
    steps = max(1, int(horizon_sec // step_sec))
    line, band = [], []
    for i in range(steps + 1):
        tt = t_last + horizon_sec * i / steps
        c = min(center_at(tt), ceiling)
        _, se = se_at(tt)
        line.append([t0 + tt, round(c, 2)])
        band.append([t0 + tt, round(c - Z95 * se, 2), round(min(c + Z95 * se, ceiling), 2)])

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
    hi_v = hi_t = None
    for i in range(gsteps + 1):
        tt = search_rel * i / gsteps
        yhat, _ = predict_mean(tt)
        if hi_v is None or yhat > hi_v:
            hi_v, hi_t = yhat, tt

    imax = max(range(n), key=lambda i: obs[i][1])
    obs_max = obs[imax][1]
    obs_max_hw = hws[imax]                        # measurement band of the peak point
    if obs_max >= hi_v:                          # already peaked above the fit
        peak_rel = max(obs, key=lambda q: q[1])[0]
        predicted_high = obs_max
    else:
        peak_rel = hi_t
        predicted_high = hi_v
    predicted_high = min(predicted_high, ceiling)     # sanity ceiling (morning blow-ups)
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
        sim_end = day_end_epoch - t0                  # to local midnight
        if sim_end > t_last:
            nsteps = max(1, min(160, int((sim_end - t_last) / SIM_STEP_SEC)))
            dt = (sim_end - t_last) / nsteps
            bvecs = [basis(t_last + dt * i) for i in range(1, nsteps + 1)]
            L = _chol(XtXinv)                         # coeff-covariance factor / σ
            rho = math.exp(-dt / tau)
            sd_inn = sigma * math.sqrt(max(0.0, 1.0 - rho * rho))
            counts = {}
            for _ in range(n_sims):
                z = [random.gauss(0.0, 1.0) for _ in range(p)]
                bstar = [beta[a] + sigma * sum(L[a][k] * z[k] for k in range(a + 1))
                         for a in range(p)]
                # The observed running max's true value is uniform over its own
                # measurement band (±obs_max_hw): ±0.9°F for a whole-°C MADIS peak,
                # but only ±0.5°F if a whole-°F METAR/SPECI reading is the max
                # — collapsing the high distribution onto that value.
                e = e_last
                pk = obs_max + random.uniform(-obs_max_hw, obs_max_hw)
                for bv in bvecs:
                    m = sum(bstar[a] * bv[a] for a in range(p))
                    e = rho * e + random.gauss(0.0, sd_inn)
                    v = m + e
                    if v > pk:
                        pk = v
                k = int(round(min(pk, ceiling)))      # same sanity ceiling as the high
                counts[k] = counts.get(k, 0) + 1
            inv = 1.0 / n_sims
            high_dist = {k: round(c * inv, 4) for k, c in sorted(counts.items())}

    return {
        "predicted_high": round(predicted_high, 1),
        "high_ci95": round(Z95 * peak_se, 1),
        "peak_time_epoch": t0 + peak_rel,
        "peak_reached": peak_rel <= t_last + 1,
        "n": n,
        "model": f"harmonic-{p}{'a' if anchored else ''}",
        "sigma": round(sigma, 2),
        "rho1": round(rho1, 3),
        "line": line,
        "band": band,
        "high_dist": high_dist,
    }
