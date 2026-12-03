# @@CANARY@@
"""CTRF reporting layer: one named pytest case per acceptance check (test_check_<id>).

The grading itself happens once in node3_grade.py; these tests only read its result, so the
CTRF report (/logs/verifier/ctrf.json) and the reward always tell the same story.
Checks become separate *functions* rather than one parametrized test because
pytest-json-ctrf 0.3.5 folds parametrized cases into a single entry (reported as retries),
which would hide which check failed.
"""

import json
import os

ROOT = os.environ.get("TASK_ROOT", "")
DETAILS_PATH = (ROOT + "/logs/verifier/reward-details.json") if ROOT else "/logs/verifier/reward-details.json"


def _load():
    try:
        with open(DETAILS_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


DETAILS = _load()
CHECK_IDS = sorted(DETAILS["checks"]) if DETAILS else []


def test_grader_produced_result():
    assert DETAILS is not None, "the grader did not produce reward-details.json"


def _check_test(check_id):
    def test():
        outcome = DETAILS["checks"][check_id]
        notes = [d["message"] for d in DETAILS["diagnostics"] if d["check_id"] == check_id][:10]
        assert outcome["passed"], "%s failed: %s" % (check_id, "; ".join(notes) or outcome["message"])

    test.__name__ = "test_check_" + check_id
    return test


for _cid in CHECK_IDS:
    globals()["test_check_" + _cid] = _check_test(_cid)
