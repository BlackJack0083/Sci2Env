#!/usr/bin/env python3
"""Mock-data generator for the ringdown-modal-inversion demo task (authoring only).

Each sample is the free decay of a single lightly-to-heavily damped mechanical mode,
recorded by a displacement sensor with a DC offset, a slow linear drift and white noise:

    x(t) = A exp(-zeta*w0*t) cos(wd*t + phi) + c0 + c1*t + noise,   wd = w0*sqrt(1 - zeta^2)

The ground truth (f0 = w0 / 2pi and zeta) is the generator parameters themselves
(provenance: generator). Fixed seed => byte-identical outputs.

usage: generate_data.py <submission_dir> [--seed N]
"""

import argparse
import csv
import json
import math
import os

import numpy as np

SEED = 20261202

# sample_id, f0 [Hz], zeta [-], fs [Hz]
MODES = [
    ("s01", 37.5, 0.0040, 1000),
    ("s02", 121.3, 0.0120, 5000),
    ("s03", 8.9, 0.0650, 1000),
    ("s04", 250.0, 0.0025, 10000),
    ("s05", 64.2, 0.1300, 10000),
    ("s06", 19.7, 0.2100, 4000),
    ("s07", 410.0, 0.0350, 20000),
    ("s08", 95.5, 0.1700, 10000),
]
NOISE_REL = 0.02  # white-noise std relative to the initial amplitude


def make_dataset(seed=SEED):
    """Return {sample_id: dict(t, x, params)} for one realization."""
    out = {}
    for stream, (sid, f0, zeta, fs) in enumerate(MODES):
        rng = np.random.default_rng([seed, stream])
        w0 = 2 * math.pi * f0
        tau = 1.0 / (zeta * w0)
        duration = min(max(5 * tau, 8.0 / f0), 4.0)
        n = int(round(duration * fs))
        t = np.arange(n) / fs
        amp = float(rng.uniform(0.5, 2.0))
        phi = float(rng.uniform(0, 2 * math.pi))
        c0 = float(rng.choice([-1, 1]) * rng.uniform(0.1, 0.4) * amp)
        c1 = float(rng.choice([-1, 1]) * rng.uniform(0.02, 0.06) * amp / duration)
        wd = w0 * math.sqrt(1 - zeta**2)
        x = amp * np.exp(-zeta * w0 * t) * np.cos(wd * t + phi) + c0 + c1 * t
        x = x + rng.normal(0.0, NOISE_REL * amp, size=n)
        out[sid] = {
            "t": t,
            "x": x,
            "params": {"f0_hz": f0, "zeta": zeta, "fs_hz": fs, "n_samples": n, "amplitude_um": amp,
                       "phase_rad": phi, "offset_um": c0, "drift_um_per_s": c1, "noise_std_um": NOISE_REL * amp},
        }
    return out


def write_submission(root, seed=SEED):
    data = make_dataset(seed)
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    os.makedirs(os.path.join(root, "tests", "reference"), exist_ok=True)
    with open(os.path.join(root, "data", "index.csv"), "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["sample_id", "file", "fs_hz", "n_samples", "quantity", "unit"])
        for sid, d in data.items():
            w.writerow([sid, sid + ".csv", d["params"]["fs_hz"], d["params"]["n_samples"], "displacement", "um"])
    for sid, d in data.items():
        with open(os.path.join(root, "data", sid + ".csv"), "w", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["t_s", "x_um"])
            for ti, xi in zip(d["t"], d["x"]):
                w.writerow(["%.7f" % ti, "%.6f" % xi])
    with open(os.path.join(root, "tests", "reference", "truth.csv"), "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["sample_id", "parameter", "value"])
        for sid, d in data.items():
            w.writerow([sid, "f0_hz", repr(d["params"]["f0_hz"])])
            w.writerow([sid, "zeta", repr(d["params"]["zeta"])])
    params = {sid: d["params"] for sid, d in data.items()}
    with open(os.path.join(root, "authoring", "provenance", "generator_params.json"), "w") as fh:
        json.dump({"seed": seed, "noise_rel": NOISE_REL, "samples": params}, fh, indent=2, sort_keys=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("submission_dir")
    ap.add_argument("--seed", type=int, default=SEED)
    a = ap.parse_args()
    write_submission(a.submission_dir, a.seed)
