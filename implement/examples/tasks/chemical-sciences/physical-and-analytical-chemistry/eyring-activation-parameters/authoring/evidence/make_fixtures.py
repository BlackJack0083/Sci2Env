#!/usr/bin/env python3
"""Build the positive/negative example outputs and the tolerance-calibration evidence.

Positive (must pass):  the reference Eyring fit, and an independent route (nonlinear least squares on
                       k itself with relative residuals, no linearisation).
Negative (must fail):  convention slips a hurried analyst could plausibly ship.

  arrhenius_ea  fits ln k vs 1/T and reports Ea as dH (Ea = dH + RT) and R*ln(A*h/(kB*Tm)) as dS
  celsius       Eyring fit with the logged temperatures used as if they were kelvin
  log10_slope   linearises with log10 but converts the slope with R (missing ln 10)
  missing_e     converts Ea correctly (dH = Ea - R*Tm) but drops the factor e in A -> dS

usage: make_fixtures.py <submission_dir> [--audit-seeds K]
"""

import argparse
import csv
import importlib.util
import math
import os

import numpy as np
from scipy.optimize import least_squares

HERE = os.path.dirname(os.path.abspath(__file__))
TOL = {"dH_kJ_per_mol": 1.0, "dS_J_per_mol_K": 3.5}   # abs tolerances proposed in verification.md


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GEN = _load("gen", os.path.join(HERE, "..", "provenance", "generate_data.py"))
SOL = _load("sol", os.path.join(HERE, "..", "..", "solution", "solve.py"))
KB, H, R = SOL.KB, SOL.H, SOL.R


def arrhenius(tc, k):
    t = tc + 273.15
    slope, intercept = np.polyfit(1.0 / t, np.log(k), 1)
    return -slope * R, intercept, float(np.mean(t))      # Ea [J/mol], ln A, Tm


def m_oracle(tc, k):
    return SOL.eyring_fit(tc, k)


def m_nls_direct(tc, k):
    t = tc + 273.15
    dh0, ds0 = SOL.eyring_fit(tc, k)

    def resid(p):
        model = KB * t / H * np.exp(p[1] / R) * np.exp(-p[0] * 1000.0 / (R * t))
        return model / k - 1.0
    sol = least_squares(resid, [dh0 + 3.0, ds0 - 10.0], method="lm", xtol=1e-14, ftol=1e-14)
    return float(sol.x[0]), float(sol.x[1])


def m_arrhenius_ea(tc, k):
    ea, ln_a, tm = arrhenius(tc, k)
    return ea / 1000.0, R * (ln_a + math.log(H / (KB * tm)))


def m_celsius(tc, k):
    slope, intercept = np.polyfit(1.0 / tc, np.log(k / tc), 1)
    return -slope * R / 1000.0, R * (intercept - math.log(KB / H))


def m_log10_slope(tc, k):
    t = tc + 273.15
    slope, intercept = np.polyfit(1.0 / t, np.log10(k / t), 1)
    return -slope * R / 1000.0, R * (intercept - math.log10(KB / H))


def m_missing_e(tc, k):
    ea, ln_a, tm = arrhenius(tc, k)
    return (ea - R * tm) / 1000.0, R * (ln_a + math.log(H / (KB * tm)))


METHODS = {"oracle": m_oracle, "nls_direct": m_nls_direct, "arrhenius_ea": m_arrhenius_ea,
           "celsius": m_celsius, "log10_slope": m_log10_slope, "missing_e": m_missing_e}


def run(method, data):
    out = {}
    for rid, _, _, rows in data:
        tc = np.array([r[0] for r in rows])
        k = np.array([r[1] for r in rows])
        out[rid] = method(tc, k)
    return out


def worst(est, data):
    w = {"dH_kJ_per_mol": 0.0, "dS_J_per_mol_K": 0.0}
    for rid, dh, ds, _ in data:
        w["dH_kJ_per_mol"] = max(w["dH_kJ_per_mol"], abs(est[rid][0] - dh) / TOL["dH_kJ_per_mol"])
        w["dS_J_per_mol_K"] = max(w["dS_J_per_mol_K"], abs(est[rid][1] - ds) / TOL["dS_J_per_mol_K"])
    return w


def write_csv(path, est):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["reaction_id", "quantity", "value"])
        for rid, (dh, ds) in est.items():
            w.writerow([rid, "dH_kJ_per_mol", "%.6g" % dh])
            w.writerow([rid, "dS_J_per_mol_K", "%.6g" % ds])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("submission_dir")
    ap.add_argument("--audit-seeds", type=int, default=40)
    a = ap.parse_args()
    data = GEN.make_dataset()
    lines = ["canonical dataset, worst error / tolerance (dH, dS):"]
    for name, m in METHODS.items():
        est = run(m, data)
        w = worst(est, data)
        lines.append("  %-13s dH %9.3fx   dS %9.3fx" % (name, w["dH_kJ_per_mol"], w["dS_J_per_mol_K"]))
        if name == "oracle":
            write_csv(os.path.join(a.submission_dir, "solution", "expected", "activation_parameters.csv"), est)
        elif name == "nls_direct":
            write_csv(os.path.join(a.submission_dir, "tests", "examples", "positive", name + ".csv"), est)
        else:
            write_csv(os.path.join(a.submission_dir, "tests", "examples", "negative", name + ".csv"), est)
    lines.append("seed audit over %d regenerated datasets (worst ratio over seeds; for negatives the"
                 " smallest per-dataset worst ratio; #datasets failing):" % a.audit_seeds)
    for name, m in METHODS.items():
        per = [worst(run(m, d), d) for d in (GEN.make_dataset(1000 + s) for s in range(a.audit_seeds))]
        fails = sum(1 for w in per if max(w.values()) > 1.0)
        pick = max if name in ("oracle", "nls_direct") else min
        lines.append("  %-13s dH %9.3fx   dS %9.3fx   failing %d/%d" % (
            name, pick(w["dH_kJ_per_mol"] for w in per), pick(w["dS_J_per_mol_K"] for w in per), fails, a.audit_seeds))
    text = "\n".join(lines) + "\n"
    with open(os.path.join(a.submission_dir, "authoring", "evidence", "calibration_audit.txt"), "w") as fh:
        fh.write(text)
    print(text, end="")


if __name__ == "__main__":
    main()
