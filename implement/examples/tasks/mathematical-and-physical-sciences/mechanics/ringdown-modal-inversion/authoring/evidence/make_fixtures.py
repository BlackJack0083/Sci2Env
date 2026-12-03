#!/usr/bin/env python3
"""Build the positive/negative example outputs and the tolerance-calibration evidence.

Positive (must pass):  the reference fit, and an independent matrix-pencil route.
Negative (must fail):  careless pipelines a hurried analyst could plausibly ship.

  fd_as_f0      reports the damped frequency wd/2pi as the natural frequency f0
  omega_as_hz   reports w0 in rad/s in the Hz column
  logdec_raw    logarithmic decrement on raw peaks (offset/drift not removed)
  fft_halfpower half-power bandwidth of an unwindowed FFT (resolution-limited)

usage: make_fixtures.py <submission_dir> [--audit-seeds K]
"""

import argparse
import csv
import importlib.util
import math
import os

import numpy as np
from scipy.signal import find_peaks

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def detrend(t, x):
    return x - np.polyval(np.polyfit(t, x, 1), t)


def alt_matrix_pencil(t, x, order=4, max_len=2400):
    """Independent route: matrix-pencil pole estimation (linear prediction, no iterative fit).

    Model order 4 = one complex-conjugate mode pair + two real poles near z=1 that absorb
    the DC offset and the linear drift. Records longer than max_len samples are decimated.
    """
    dt = t[1] - t[0]
    fs = 1.0 / dt
    xd = x - x.mean()
    spec = np.abs(np.fft.rfft(xd * np.hanning(len(xd))))
    spec[0] = 0
    f_peak = np.argmax(spec) * fs / len(xd)
    step = max(1, -(-len(x) // max_len))  # decimate only to bound the Hankel size
    y = x[::step][:max_len]
    dts = dt * step
    n = len(y)
    pencil = n // 3
    hankel = np.array([y[i : i + pencil + 1] for i in range(n - pencil)])
    _, _, vh = np.linalg.svd(hankel, full_matrices=False)
    v = vh.conj().T[:, :order]
    poles = np.linalg.eigvals(np.linalg.pinv(v[:-1, :]) @ v[1:, :])
    s = np.log(poles.astype(complex)) / dts
    # the mode is the conjugate pair whose frequency is closest to the spectral peak
    k = int(np.argmin(np.abs(s.imag - 2 * math.pi * f_peak) + 1e9 * (s.imag <= 0)))
    sigma, wd = -s[k].real, s[k].imag
    w0 = math.hypot(wd, sigma)
    return w0 / (2 * math.pi), sigma / w0


def logdec_raw(t, x):
    # careless: peak heights of the raw record (offset and drift not removed)
    fs = 1.0 / (t[1] - t[0])
    spec = np.abs(np.fft.rfft((x - x.mean()) * np.hanning(len(x))))
    spec[0] = 0
    f_peak = np.argmax(spec) * fs / len(x)
    peaks, _ = find_peaks(x, distance=max(1, int(0.7 * fs / f_peak)))
    k = min(len(peaks) - 1, 6)
    delta = math.log(abs(x[peaks[0]]) / abs(x[peaks[k]])) / k
    zeta = delta / math.sqrt(4 * math.pi**2 + delta**2)
    fd = 1.0 / np.mean(np.diff(t[peaks[: k + 1]]))
    return fd / math.sqrt(1 - zeta**2), zeta


def fft_halfpower(t, x):
    fs = 1.0 / (t[1] - t[0])
    spec = np.abs(np.fft.rfft(x - x.mean()))
    freqs = np.fft.rfftfreq(len(x), 1 / fs)
    spec[0] = 0
    k = int(np.argmax(spec))
    half = spec[k] / math.sqrt(2)
    lo = k
    while lo > 0 and spec[lo] > half:
        lo -= 1
    hi = k
    while hi < len(spec) - 1 and spec[hi] > half:
        hi += 1
    bw = max(freqs[hi] - freqs[lo], freqs[1])
    return freqs[k], bw / (2 * freqs[k])


def run_methods(dataset, solve):
    """Return {method: {sid: (f0, zeta)}}."""
    out = {m: {} for m in ("oracle", "alt_pencil", "fd_as_f0", "omega_as_hz", "logdec_raw", "fft_halfpower")}
    for sid, d in dataset.items():
        t, x = d["t"], d["x"]
        f0, zeta = solve.fit_record(t, x)
        out["oracle"][sid] = (f0, zeta)
        out["alt_pencil"][sid] = alt_matrix_pencil(t, x)
        out["fd_as_f0"][sid] = (f0 * math.sqrt(1 - zeta**2), zeta)
        out["omega_as_hz"][sid] = (2 * math.pi * f0, zeta)
        out["logdec_raw"][sid] = logdec_raw(t, x)
        out["fft_halfpower"][sid] = fft_halfpower(t, x)
    return out


def write_table(path, est):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["sample_id", "parameter", "value"])
        for sid in sorted(est):
            f0, zeta = est[sid]
            w.writerow([sid, "f0_hz", "%.8g" % f0])
            w.writerow([sid, "zeta", "%.8g" % zeta])


def ratios(est, dataset, tol_f0_rel, tol_z_rel, tol_z_abs):
    """Worst error/tolerance ratio per parameter."""
    wf = wz = 0.0
    for sid, d in dataset.items():
        f0_t, z_t = d["params"]["f0_hz"], d["params"]["zeta"]
        f0, z = est[sid]
        wf = max(wf, abs(f0 - f0_t) / (tol_f0_rel * f0_t))
        wz = max(wz, abs(z - z_t) / max(tol_z_rel * z_t, tol_z_abs))
    return wf, wz


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("submission_dir")
    ap.add_argument("--audit-seeds", type=int, default=0)
    ap.add_argument("--tol", nargs=3, type=float, default=[0.004, 0.05, 0.0003],
                    metavar=("F0_REL", "ZETA_REL", "ZETA_ABS"))
    a = ap.parse_args()
    root = os.path.abspath(a.submission_dir)
    gen = _load("gen", os.path.join(root, "authoring", "provenance", "generate_data.py"))
    solve = _load("solve", os.path.join(root, "solution", "solve.py"))

    canonical = gen.make_dataset()
    est = run_methods(canonical, solve)
    write_table(os.path.join(root, "solution", "expected", "modal_parameters.csv"), est["oracle"])
    write_table(os.path.join(root, "tests", "examples", "positive", "alt_pencil.csv"), est["alt_pencil"])
    for m in ("fd_as_f0", "omega_as_hz", "logdec_raw", "fft_halfpower"):
        write_table(os.path.join(root, "tests", "examples", "negative", m + ".csv"), est[m])

    print("canonical dataset, worst error / tolerance (f0, zeta):")
    for m, e in est.items():
        wf, wz = ratios(e, canonical, *a.tol)
        print("  %-14s f0 %8.3fx   zeta %8.3fx" % (m, wf, wz))

    if a.audit_seeds:
        worst = {m: [0.0, 0.0] for m in est}
        caught = {m: 0 for m in est}
        for seed in range(1, a.audit_seeds + 1):
            ds = gen.make_dataset(seed)
            res = run_methods(ds, solve)
            for m, e in res.items():
                wf, wz = ratios(e, ds, *a.tol)
                worst[m] = [max(worst[m][0], wf), max(worst[m][1], wz)]
                caught[m] += int(wf > 1 or wz > 1)
        print("seed audit over %d regenerated datasets (worst ratio, #datasets failing):" % a.audit_seeds)
        for m in est:
            print("  %-14s f0 %8.3fx   zeta %8.3fx   failing %d/%d"
                  % (m, worst[m][0], worst[m][1], caught[m], a.audit_seeds))


if __name__ == "__main__":
    main()
