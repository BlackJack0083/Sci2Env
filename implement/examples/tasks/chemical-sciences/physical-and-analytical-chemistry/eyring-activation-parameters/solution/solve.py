#!/usr/bin/env python3
"""Reference solution: Eyring analysis of every reaction's rate-constant series.

Linear form of the Eyring equation (transmission coefficient 1):
    ln(k/T) = ln(kB/h) + dS/R - dH/(R*T)
The noise on k is multiplicative, so ordinary least squares of ln(k/T) on 1/T (T in kelvin) is the
maximum-likelihood fit: dH = -slope*R, dS = R*(intercept - ln(kB/h)).

All container paths are prefixed with $TASK_ROOT (unset inside the container).
"""

import csv
import math
import os

import numpy as np

KB = 1.380649e-23
H = 6.62607015e-34
R = 8.314462618

ROOT = os.environ.get("TASK_ROOT", "")
DATA_DIR = ROOT + "/root/data"
OUT_PATH = ROOT + "/root/results/activation_parameters.csv"


def load_series(path):
    temps_c, ks = [], []
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            temps_c.append(float(row["temp_c"]))
            ks.append(float(row["k_s"]))
    return np.array(temps_c), np.array(ks)


def eyring_fit(temps_c, ks):
    t = temps_c + 273.15
    slope, intercept = np.polyfit(1.0 / t, np.log(ks / t), 1)
    dh_kj = -slope * R / 1000.0
    ds_j = R * (intercept - math.log(KB / H))
    return dh_kj, ds_j


def main():
    reactions = []
    with open(os.path.join(DATA_DIR, "index.csv"), newline="") as fh:
        for row in csv.DictReader(fh):
            reactions.append((row["reaction_id"].strip(), row["file"].strip()))
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["reaction_id", "quantity", "value"])
        for rid, fname in reactions:
            dh, ds = eyring_fit(*load_series(os.path.join(DATA_DIR, fname)))
            w.writerow([rid, "dH_kJ_per_mol", "%.6g" % dh])
            w.writerow([rid, "dS_J_per_mol_K", "%.6g" % ds])


if __name__ == "__main__":
    main()
