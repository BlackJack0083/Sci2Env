#!/usr/bin/env python3
# @@CANARY@@
"""Structured reward only: project reward-details.json onto Harbor's flat reward.json.

Harbor parses /logs/verifier/reward.json as {name: finite number}; nested values are a
VerifierOutputParseError, so only numbers go here. The structured result stays in
reward-details.json. Exit code 2 (and no reward file) if the details are missing.
"""

import json
import math
import os
import sys

ROOT = os.environ.get("TASK_ROOT", "")
LOGS = (ROOT + "/logs/verifier") if ROOT else "/logs/verifier"


def flat(details):
    out = {"reward": float(details["reward"]), "passed": 1.0 if details["passed"] else 0.0}
    for cid in sorted(details["checks"]):
        check = details["checks"][cid]
        out["chk_" + cid] = 1.0 if check["passed"] else 0.0
        out["score_" + cid] = round(float(check["score"]), 6)
    for name, value in out.items():
        if not math.isfinite(value):
            raise ValueError("non-finite reward entry %s" % name)
    return out


def main():
    try:
        with open(os.path.join(LOGS, "reward-details.json"), encoding="utf-8") as fh:
            details = json.load(fh)
        payload = flat(details)
    except Exception as exc:
        print("INTERNAL ERROR: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    tmp = os.path.join(LOGS, ".reward.json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, sort_keys=True)
    os.replace(tmp, os.path.join(LOGS, "reward.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
