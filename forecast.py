#!/usr/bin/env python3
"""
Diurnal daily-HIGH forecast (shared by collector.py and dashboard.py).

Air temperature over a day is dominated by a single 24-hour cycle, so we fit a
truncated Fourier series (harmonic regression) by ordinary least squares and read
the day's predicted high — its value, a 95% uncertainty, and the time the peak is
reached — off the fitted curve.  See FORECAST_MODEL.md for the full write-up.

Pure Python (no numpy) to stay memory-light on the 2 GB collector box.
"""
import math

W1 = 2 * math.pi / 86400.0      # one cycle / 24 h  (diurnal fundamental)
W2 = 2 * math.pi / 43200.0      # one cycle / 12 h  (asymmetry harmonic)
Z95 = 1.96
HORIZON_SEC = 5 * 3600          # how far past the last reading the curve is drawn
STEP_SEC = 600                  # sampling step for the curve / high search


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


def fit_and_predict(temps, horizon_sec=HORIZON_SEC, step_sec=STEP_SEC):
    """Fit the diurnal model to one day's observations and predict the daily high.

    ``temps`` is an iterable of ``(epoch_seconds, temp_f)`` for a single
    measurement day (any order).  Returns a dict, or ``None`` when there are too
    few points to fit:

        predicted_high   float °F   max of the fitted curve (>= observed max)
        high_ci95        float °F   95% half-width of the high estimate
        peak_time_epoch  float      unix time of the predicted peak
        peak_reached     bool       peak time is at/behind the last reading
        n                int        observations used
        model            str        "harmonic-3" or "harmonic-5"
        sigma            float      residual std-dev of the fit (°F)
        line             [[t,ŷ]]    forecast curve, last reading -> +horizon
        band             [[t,lo,hi]] 95% prediction band over the same span
    """
    if not temps:
        return None
    pts = sorted(temps)
    if len(pts) < 6:
        return None
    t0 = pts[0][0]
    obs = [(t - t0, f) for t, f in pts]
    n = len(obs)
    span = obs[-1][0]
    use2 = n >= 12 and span >= 6 * 3600        # add 12-h harmonic only when rich

    def basis(t):
        b = [1.0, math.cos(W1 * t), math.sin(W1 * t)]
        if use2:
            b += [math.cos(W2 * t), math.sin(W2 * t)]
        return b

    p = 5 if use2 else 3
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

    sse = sum((y - sum(beta[i] * bx[i] for i in range(p))) ** 2
              for t, y in obs for bx in (basis(t),))
    dof = n - p
    sigma = math.sqrt(sse / dof) if dof > 0 else 0.0

    def predict(t):
        bx = basis(t)
        yhat = sum(beta[i] * bx[i] for i in range(p))
        q = sum(bx[a] * sum(XtXinv[a][c] * bx[c] for c in range(p)) for a in range(p))
        se = sigma * math.sqrt(max(0.0, 1.0 + q))
        return yhat, se

    t_last = obs[-1][0]

    # Forecast curve + band for plotting (last reading -> +horizon).
    steps = max(1, int(horizon_sec // step_sec))
    line, band = [], []
    for i in range(steps + 1):
        tt = t_last + horizon_sec * i / steps
        yhat, se = predict(tt)
        line.append([t0 + tt, round(yhat, 2)])
        band.append([t0 + tt, round(yhat - Z95 * se, 2), round(yhat + Z95 * se, 2)])

    # Daily high = max of the fitted curve over the whole day so far + horizon.
    gsteps = max(1, int((span + horizon_sec) // step_sec))
    hi_v = hi_t = hi_se = None
    for i in range(gsteps + 1):
        tt = (span + horizon_sec) * i / gsteps
        yhat, se = predict(tt)
        if hi_v is None or yhat > hi_v:
            hi_v, hi_t, hi_se = yhat, tt, se

    obs_max = max(f for _, f in obs)
    if obs_max >= hi_v:                          # already peaked above the fit
        peak_rel = max(obs, key=lambda q: q[1])[0]
        predicted_high = obs_max
        peak_se = predict(peak_rel)[1]
    else:
        peak_rel = hi_t
        predicted_high = hi_v
        peak_se = hi_se

    return {
        "predicted_high": round(predicted_high, 1),
        "high_ci95": round(Z95 * peak_se, 1),
        "peak_time_epoch": t0 + peak_rel,
        "peak_reached": peak_rel <= t_last + 1,
        "n": n,
        "model": f"harmonic-{p}",
        "sigma": round(sigma, 2),
        "line": line,
        "band": band,
    }
