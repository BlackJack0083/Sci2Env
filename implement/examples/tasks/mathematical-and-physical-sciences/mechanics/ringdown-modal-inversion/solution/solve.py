#!/usr/bin/env python3
"""Reference solution: full-model nonlinear least squares for every ringdown record.

Model: x(t) = A exp(-s t) cos(wd t + phi) + c0 + c1 t   (s = zeta*w0, wd = w0*sqrt(1-zeta^2))
1. Initial wd from a zero-padded, Hann-windowed FFT peak (parabolic interpolation).
2. Initial decay rate s from a log-linear fit of the Hilbert envelope of the detrended record.
3. Grid-refine (s, wd) with variable projection (A, phi, c0, c1 solved linearly).
4. Polish all six parameters with Levenberg-Marquardt.
Then w0 = sqrt(wd^2 + s^2), zeta = s / w0, f0 = w0 / 2pi.

All container paths are prefixed with $TASK_ROOT (unset inside the container).
"""

import csv
import math
import os

import numpy as np
from scipy.optimize import least_squares
from scipy.signal import hilbert

ROOT = os.environ.get("TASK_ROOT", "")
DATA_DIR = ROOT + "/root/data"
OUT_PATH = ROOT + "/root/results/modal_parameters.csv"


def load_record(path):
    t, x = [], []
    with open(path, newline="") as fh:
        rows = csv.reader(fh)
        next(rows)
        for row in rows:
            t.append(float(row[0]))
            x.append(float(row[1]))
    return np.asarray(t), np.asarray(x)


def initial_guess(t, x):
    fs = 1.0 / (t[1] - t[0])
    n = len(x)
    xd = x - np.polyval(np.polyfit(t, x, 1), t)
    nfft = 1 << int(math.ceil(math.log2(n * 16)))
    spec = np.abs(np.fft.rfft(xd * np.hanning(n), nfft))
    spec[0] = 0.0
    k = int(np.argmax(spec))
    if 0 < k < len(spec) - 1:
        a, b, c = np.log(spec[k - 1 : k + 2] + 1e-300)
        k = k + 0.5 * (a - c) / (a - 2 * b + c)
    wd = 2 * math.pi * k * fs / nfft
    env = np.abs(hilbert(xd))
    lo, hi = int(0.05 * n), int(0.95 * n)
    seg_t, seg_e = t[lo:hi], env[lo:hi]
    keep = seg_e > 0.2 * seg_e.max()
    if keep.sum() < 8:
        keep = np.ones_like(seg_e, dtype=bool)
    s = max(-np.polyfit(seg_t[keep], np.log(seg_e[keep] + 1e-12), 1)[0], 1e-3 * wd)
    return s, wd


def linear_part(t, x, s, wd):
    e = np.exp(-s * t)
    basis = np.column_stack([e * np.cos(wd * t), e * np.sin(wd * t), np.ones_like(t), t])
    coef, *_ = np.linalg.lstsq(basis, x, rcond=None)
    resid = x - basis @ coef
    return coef, float(resid @ resid)


def fit_record(t, x):
    s0, wd0 = initial_guess(t, x)
    best = None
    for fs_ in np.linspace(0.5, 1.5, 21):
        for fw in np.linspace(0.995, 1.005, 11):
            s, wd = s0 * fs_, wd0 * fw
            coef, cost = linear_part(t, x, s, wd)
            if best is None or cost < best[0]:
                best = (cost, s, wd, coef)
    _, s, wd, (a, b, c0, c1) = best
    p0 = [math.hypot(a, b), s, wd, math.atan2(-b, a), c0, c1]

    def resid(p):
        amp, s_, wd_, phi, c0_, c1_ = p
        return amp * np.exp(-s_ * t) * np.cos(wd_ * t + phi) + c0_ + c1_ * t - x

    sol = least_squares(resid, p0, method="lm", x_scale="jac", xtol=1e-12, ftol=1e-12)
    _, s, wd, _, _, _ = sol.x
    w0 = math.hypot(wd, s)
    return w0 / (2 * math.pi), abs(s) / w0


def main():
    samples = []
    with open(os.path.join(DATA_DIR, "index.csv"), newline="") as fh:
        for row in csv.DictReader(fh):
            samples.append((row["sample_id"].strip(), row["file"].strip()))
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["sample_id", "parameter", "value"])
        for sid, fname in samples:
            f0, zeta = fit_record(*load_record(os.path.join(DATA_DIR, fname)))
            w.writerow([sid, "f0_hz", "%.8g" % f0])
            w.writerow([sid, "zeta", "%.8g" % zeta])


if __name__ == "__main__":
    main()
