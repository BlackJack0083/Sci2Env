#!/usr/bin/env python3
# @@CANARY@@
"""Verifier runtime for pytest files (the expert's own, or the one node3 had written): run them once,
write the result.

Runs inside the separate, network-isolated verifier container. Every absolute path is resolved
under $TASK_ROOT (unset in the container), so the same code also runs in node3's host sandbox.

Rules:
* a deliverable is missing -> reward 0, the tests do not run;
* every test passes -> reward 1; anything else (a failing test, or a test file that cannot even be
  imported because the hand-in is malformed) -> reward 0;
* if the acceptance file gives points per test ("weights", they add up to 1): the reward is the sum of the
  points of the tests that pass. A test that did not run earned nothing. With --reward binary: still 0 or 1;
* pytest itself is broken or finds no test at all -> exit 2 without a result. That is a problem of
  the grader, never a 0 for the hand-in.

Writes /logs/verifier/reward-details.json; the reward file itself is written by test.sh.
"""

import json
import os
import re
import sys

ROOT = os.environ.get("TASK_ROOT", "")
FORMAT = "reward-output/v1"


def resolve(path):
    return ROOT + path if ROOT else path


class Recorder:
    """pytest plugin: one entry per test, and per test file that could not be imported."""

    def __init__(self, single_file):
        self.single_file = single_file
        self.results = {}  # check id -> (passed, message)

    def _id(self, nodeid):
        path, _, rest = nodeid.partition("::")
        stem = os.path.splitext(os.path.basename(path))[0]
        name = rest if (self.single_file and rest) else (stem + "_" + rest if rest else stem)
        return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "test"

    def _put(self, nodeid, passed, message):
        cid = self._id(nodeid)
        old = self.results.get(cid)
        if old is None or old[0]:  # a failure is never overwritten by a later pass of the same test
            self.results[cid] = (passed, message)

    def pytest_runtest_logreport(self, report):
        if report.when == "call":
            self._put(report.nodeid, report.passed, "" if report.passed else self._reason(report))
        elif report.failed or (report.when == "setup" and report.skipped):
            # a skipped test proves nothing about the hand-in, so it does not count as passed
            self._put(report.nodeid, False, "skipped" if report.skipped else self._reason(report))

    def pytest_collectreport(self, report):
        if report.failed:
            self._put(report.nodeid, False, "cannot be imported: " + self._reason(report))

    @staticmethod
    def _reason(report):
        lines = [ln for ln in str(report.longrepr or "").splitlines() if ln.strip()]
        errors = [ln.strip() for ln in lines if ln.startswith("E ")]
        return (errors[0] if errors else (lines[-1].strip() if lines else ""))[:300]


def outcome(kind, passed, message, weight=1.0):
    return {"kind": kind, "passed": passed, "score": 1.0 if passed else 0.0, "weight": weight, "evaluated": True,
            "message": message}


def grade(acc, reward_mode):
    missing = [a for a in acc["artifacts"] if not os.path.isfile(resolve(a))]
    weights = acc.get("weights") or {}
    checks = {"contract": outcome("contract", not missing,
                                  "missing deliverable " + ", ".join(missing) if missing else "")}
    if not missing:
        import pytest

        os.chdir(resolve("/tests"))
        files = [resolve("/" + t) for t in acc["tests"]]
        rec = Recorder(single_file=len(files) == 1)
        code = int(pytest.main(["-p", "no:cacheprovider", "-q", "-rA", *files], plugins=[rec]))
        if not rec.results or code not in (0, 1, 2):
            raise RuntimeError("pytest ended with exit code %d and %d test results" % (code, len(rec.results)))
        if code != 0 and all(ok for ok, _ in rec.results.values()):
            raise RuntimeError("pytest ended with exit code %d although every test passed" % code)
        for cid, (ok, message) in rec.results.items():
            checks[cid if cid != "contract" else "test_contract"] = outcome("test", ok, message, weights.get(cid, 1.0))
        for cid in weights:
            if cid not in checks:
                checks[cid] = outcome("test", False, "did not run", weights[cid])
    passed = all(c["passed"] for c in checks.values())
    reward = 1.0 if passed else 0.0
    if weights and not passed and not missing and reward_mode != "binary":
        earned = sum(w for cid, w in weights.items() if checks[cid]["passed"])
        reward = min(round(earned, 6), 0.999999)  # only a hand-in that passes everything gets 1
    diags = [{"check_id": cid, "severity": "error", "message": c["message"], "key": None}
             for cid, c in sorted(checks.items()) if not c["passed"]]
    return {"format": FORMAT, "reward_mode": reward_mode, "reward": reward, "passed": passed,
            "checks": checks, "sub_metrics": [], "diagnostics": diags}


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
    for cid, c in sorted(result["checks"].items()):
        print("check %-24s %s  %s" % (cid, "PASS" if c["passed"] else "FAIL", c["message"]))
    print("passed=%s reward=%s" % (result["passed"], result["reward"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
