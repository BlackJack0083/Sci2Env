#!/usr/bin/env python3
# @@CANARY@@
"""Verifier runtime: grade the whitelisted artifact against /tests/node3_acceptance.json.

Runs inside the separate, network-isolated verifier container (stdlib only). Every
absolute path is resolved under $TASK_ROOT (unset in the container), so the very same
code also runs in node3's host sandbox for fixture checks.

Writes /logs/verifier/reward-details.json (a structured RewardOutput). It never writes
Harbor's reward files itself: test.sh does that (literal 0/1 with ``--reward binary``,
node3_emit_reward.py with ``--reward structured``).

Exit code: 0 = graded (pass or fail), 2 = internal error (no result written).
"""

import csv
import io
import json
import math
import os
import sys

ROOT = os.environ.get("TASK_ROOT", "")
FORMAT = "reward-output/v1"
MAX_DIAGNOSTICS_PER_CHECK = 25


class InternalError(Exception):
    """A problem with the grader or its fixtures, never with the submission."""


def resolve(path):
    return ROOT + path if ROOT else path


def read_table(path, art):
    """Parse a CSV deliverable. Returns (rows or None, problems).

    rows maps key tuple -> float. Header matching ignores case and surrounding blanks;
    extra columns are ignored; any malformed row is a contract violation.
    """
    full = resolve(path)
    if not os.path.isfile(full):
        return None, ["missing deliverable " + path]
    try:
        with open(full, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return None, ["cannot read %s: %s" % (path, exc)]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, [path + " is not valid UTF-8"]
    try:
        records = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error as exc:
        return None, ["%s is not valid CSV: %s" % (path, exc)]
    records = [r for r in records if any(cell.strip() for cell in r)]
    if not records:
        return None, [path + " is empty"]
    header = [cell.strip().lower() for cell in records[0]]
    index = {}
    problems = []
    for col in art["columns"]:
        name = col["name"]
        if header.count(name.lower()) != 1:
            problems.append("header must contain column '%s' exactly once (found: %s)" % (name, ",".join(header)))
        else:
            index[name] = header.index(name.lower())
    if problems:
        return None, problems
    enums = {c["name"]: c["enum"] for c in art["columns"] if c.get("enum")}
    rows = {}
    for lineno, rec in enumerate(records[1:], start=2):
        if len(rec) != len(header):
            problems.append("line %d: expected %d fields, got %d" % (lineno, len(header), len(rec)))
            continue
        key = tuple(rec[index[k]].strip() for k in art["key"])
        if not all(key):
            problems.append("line %d: empty key field" % lineno)
            continue
        bad_enum = [n for n, allowed in enums.items() if rec[index[n]].strip() not in allowed]
        if bad_enum:
            n = bad_enum[0]
            problems.append("line %d: %s=%r is not one of %s" % (lineno, n, rec[index[n]].strip(), enums[n]))
            continue
        text_value = rec[index[art["value_column"]]].strip()
        try:
            value = float(text_value)
        except ValueError:
            problems.append("line %d: %s=%r is not a number" % (lineno, art["value_column"], text_value))
            continue
        if not math.isfinite(value):
            problems.append("line %d: %s is not finite" % (lineno, art["value_column"]))
            continue
        if key in rows:
            problems.append("line %d: duplicate entry for %s" % (lineno, "/".join(key)))
            continue
        rows[key] = value
    if not rows and not problems:
        problems.append(path + " has a header but no data rows")
    return (None if problems else rows), problems


def key_str(key):
    return "/".join(key)


def key_matches(key, art, wanted):
    named = dict(zip(art["key"], key))
    return all(named.get(col) == val for col, val in wanted.items())


def tolerance_for(check, key, art):
    for override in check.get("overrides", []):
        if key_matches(key, art, override["key"]):
            return override["tolerance"]
    return check["tolerance"]


def absolute_tolerance(tol, truth):
    if tol["mode"] == "rel":
        return tol["value"] * abs(truth)
    if tol["mode"] == "abs":
        return tol["value"]
    return max(tol["rel"] * abs(truth), tol["abs"])


def shaped_score(error, tol, baseline_error):
    """1 inside tolerance; log-decay to 0 at the trivial-baseline error (or at 10x tol)."""
    if error <= tol:
        return 1.0
    if not math.isfinite(error) or tol <= 0:
        return 0.0
    if baseline_error is not None and baseline_error > tol:
        score = math.log(baseline_error / error) / math.log(baseline_error / tol)
    else:
        score = 1.0 - math.log10(error / tol)
    return max(0.0, min(1.0, score))


def finite_or_none(x):
    return x if (x is not None and math.isfinite(x)) else None


def grade(acc, reward_mode):
    art = acc["artifact"]
    checks = acc["checks"]
    truth, truth_problems = read_table(acc["truth_path"], art)
    if truth is None:
        raise InternalError("truth table is invalid: " + "; ".join(truth_problems[:3]))

    rows, problems = read_table(art["path"], art)
    contract_ok = rows is not None
    outcomes, subs, diags = {}, [], []

    def add_diag(check_id, message, key=None, severity="error"):
        if sum(1 for d in diags if d["check_id"] == check_id) < MAX_DIAGNOSTICS_PER_CHECK:
            diags.append({"check_id": check_id, "severity": severity, "message": message, "key": key})

    for check in checks:
        cid, kind, weight = check["id"], check["kind"], check.get("weight", 1.0)
        if kind == "contract":
            outcomes[cid] = {"kind": kind, "passed": contract_ok, "score": 1.0 if contract_ok else 0.0,
                             "weight": weight, "evaluated": True,
                             "message": "" if contract_ok else problems[0]}
            for p in problems:
                add_diag(cid, p)
        elif not contract_ok:
            outcomes[cid] = {"kind": kind, "passed": False, "score": 0.0, "weight": weight, "evaluated": False,
                             "message": "not evaluated: the deliverable failed the output contract"}
        elif kind == "key_set":
            expected, got = set(truth), set(rows)
            missing, extra = sorted(expected - got), sorted(got - expected)
            union = len(expected | got)
            ok = not missing and not extra
            outcomes[cid] = {"kind": kind, "passed": ok, "score": (len(expected & got) / union) if union else 1.0,
                             "weight": weight, "evaluated": True,
                             "message": "" if ok else "%d missing, %d unexpected entries" % (len(missing), len(extra))}
            for k in missing:
                add_diag(cid, "missing entry " + key_str(k), key_str(k))
            for k in extra:
                add_diag(cid, "unexpected entry " + key_str(k), key_str(k))
        elif kind == "quantity":
            keys = sorted(k for k in truth if key_matches(k, art, check.get("select", {})))
            if not keys:
                raise InternalError("check %s selects no truth entries" % cid)
            baseline = acc.get("baseline_error", {}).get(cid, {})
            scores, all_ok = [], True
            for k in keys:
                t = truth[k]
                tol = absolute_tolerance(tolerance_for(check, k, art), t)
                v = rows.get(k)
                err = abs(v - t) if v is not None else math.inf
                ok = err <= tol * (1 + 1e-9) + 1e-15
                score = shaped_score(err, tol, baseline.get(key_str(k)))
                ratio = (err / tol) if (tol > 0 and math.isfinite(err)) else None
                subs.append({"check_id": cid, "key": key_str(k), "value": v, "error": finite_or_none(err),
                             "tolerance": tol, "ratio": finite_or_none(ratio), "score": round(score, 6), "passed": ok})
                scores.append(score)
                if not ok:
                    all_ok = False
                    if v is None:
                        add_diag(cid, "%s: no value reported" % key_str(k), key_str(k))
                    else:
                        add_diag(cid, "%s: error %.4g is %.2fx the tolerance" % (key_str(k), err, ratio or float("inf")),
                                 key_str(k))
            outcomes[cid] = {"kind": kind, "passed": all_ok, "score": round(sum(scores) / len(scores), 6),
                             "weight": weight, "evaluated": True,
                             "message": "" if all_ok else "%d of %d entries outside tolerance"
                             % (sum(1 for s in subs if s["check_id"] == cid and not s["passed"]), len(keys))}
        else:
            raise InternalError("unknown check kind %r" % kind)

    passed = all(o["passed"] for o in outcomes.values())
    if passed:
        reward = 1.0
    elif reward_mode == "binary" or not contract_ok:
        reward = 0.0
    else:
        jaccard = 1.0
        for check in checks:
            if check["kind"] == "key_set":
                jaccard *= outcomes[check["id"]]["score"]
        qty = [c for c in checks if c["kind"] == "quantity"]
        total_w = sum(c.get("weight", 1.0) for c in qty)
        quality = (sum(c.get("weight", 1.0) * outcomes[c["id"]]["score"] for c in qty) / total_w) if qty else 1.0
        reward = round(min(acc["partial_cap"] * jaccard * quality, acc["partial_cap"]), 6)
    return {"format": FORMAT, "reward_mode": reward_mode, "reward": reward, "passed": passed,
            "checks": outcomes, "sub_metrics": subs, "diagnostics": diags}


def main(argv):
    reward_mode = "structured"
    if "--reward" in argv:
        reward_mode = argv[argv.index("--reward") + 1]
    if reward_mode not in ("structured", "binary"):
        print("INTERNAL ERROR: unknown reward mode %r" % reward_mode, file=sys.stderr)
        return 2
    try:
        with open(resolve("/tests/node3_acceptance.json"), encoding="utf-8") as fh:
            acc = json.load(fh)
        result = grade(acc, reward_mode)
        out_dir = resolve("/logs/verifier")
        os.makedirs(out_dir, exist_ok=True)
        tmp = os.path.join(out_dir, ".reward-details.json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, sort_keys=True, allow_nan=False)
        os.replace(tmp, os.path.join(out_dir, "reward-details.json"))
    except Exception as exc:  # any grader-side failure is infrastructure, not a 0 score
        print("INTERNAL ERROR: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    for cid, outcome in sorted(result["checks"].items()):
        print("check %-24s %s  %s" % (cid, "PASS" if outcome["passed"] else "FAIL", outcome["message"]))
    print("passed=%s reward=%s" % (result["passed"], result["reward"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
