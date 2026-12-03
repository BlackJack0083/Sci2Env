#!/usr/bin/env python3
"""Synthetic rate-constant series for six first-order reactions (provenance: generator).

Each reaction follows the Eyring equation with transmission coefficient 1:
    k(T) = (kB*T/h) * exp(dS/R) * exp(-dH/(R*T))
Temperatures are logged in degrees Celsius; each k carries independent multiplicative noise
(log-normal, sigma = NOISE_REL) and is written with 5 significant digits. The truth table holds the
exact generator parameters, so it does not depend on any fitting method. Fixed seed => byte-identical
outputs.

usage: generate_data.py <submission_dir> [--seed N]
"""

import argparse
import csv
import json
import math
import os

import numpy as np

SEED = 20261202
NOISE_REL = 0.007
KB = 1.380649e-23        # J/K
H = 6.62607015e-34       # J s
R = 8.314462618          # J/(mol K)
N_REACTIONS = 6


def eyring_k(t_kelvin, dh_kj, ds_j):
    return KB * t_kelvin / H * math.exp(ds_j / R) * math.exp(-dh_kj * 1000.0 / (R * t_kelvin))


def make_dataset(seed=SEED):
    """Return [(reaction_id, dH_kJ_per_mol, dS_J_per_mol_K, [(temp_c, k_s), ...]), ...]."""
    out = []
    for i in range(N_REACTIONS):
        rng = np.random.default_rng([seed, i])
        dh = round(float(rng.uniform(48.0, 105.0)), 3)
        ds = round(float(rng.uniform(-110.0, 15.0)), 2)
        n = int(rng.integers(7, 11))                       # 7..10 temperatures
        span = float(rng.choice([40.0, 50.0, 60.0, 70.0]))  # K
        t_lo = float(rng.choice([5.0, 10.0, 15.0, 20.0, 25.0]))
        temps_c = [round(t_lo + span * j / (n - 1), 2) for j in range(n)]
        rows = []
        for tc in temps_c:
            k = eyring_k(tc + 273.15, dh, ds) * math.exp(rng.normal(0.0, NOISE_REL))
            rows.append((tc, float("%.5g" % k)))
        out.append(("r%02d" % (i + 1), dh, ds, rows))
    return out


def write_submission(root, seed=SEED):
    data = make_dataset(seed)
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    os.makedirs(os.path.join(root, "tests", "reference"), exist_ok=True)
    with open(os.path.join(root, "data", "index.csv"), "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["reaction_id", "file", "n_points", "temperature_unit", "rate_unit"])
        for rid, _, _, rows in data:
            w.writerow([rid, rid + ".csv", len(rows), "degC", "1/s"])
    for rid, _, _, rows in data:
        with open(os.path.join(root, "data", rid + ".csv"), "w", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["temp_c", "k_s"])
            for tc, k in rows:
                w.writerow(["%.2f" % tc, "%.5g" % k])
    with open(os.path.join(root, "tests", "reference", "truth.csv"), "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["reaction_id", "quantity", "value"])
        for rid, dh, ds, _ in data:
            w.writerow([rid, "dH_kJ_per_mol", "%.3f" % dh])
            w.writerow([rid, "dS_J_per_mol_K", "%.2f" % ds])
    params = {rid: {"dH_kJ_per_mol": dh, "dS_J_per_mol_K": ds, "n_points": len(rows)} for rid, dh, ds, rows in data}
    with open(os.path.join(root, "authoring", "provenance", "generator_params.json"), "w") as fh:
        json.dump({"seed": seed, "noise_rel": NOISE_REL, "reactions": params}, fh, indent=2, sort_keys=True)
        fh.write("\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("submission_dir")
    ap.add_argument("--seed", type=int, default=SEED)
    a = ap.parse_args()
    write_submission(a.submission_dir, a.seed)
