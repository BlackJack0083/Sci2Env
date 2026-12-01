"""Calibrate the scientific proposal review against labeled Markdown examples."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci_checks"))
from rubric_review import DECISIONS, assess


CASES = ROOT / "tests/fixtures/proposal-eval.json"


def load_cases(path):
    cases = json.loads(path.read_text())
    ids = set()
    for case in cases:
        if case["id"] in ids or not case["markdown"].strip() or case["expected"] not in DECISIONS:
            raise ValueError(f"Invalid calibration example: {case['id']}")
        ids.add(case["id"])
    if not cases:
        raise ValueError("No calibration examples")
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    cases = load_cases(args.cases)
    if not args.live:
        print(f"Validated {len(cases)} Markdown examples offline.")
        return 0
    mismatches = 0
    for case in cases:
        decision = assess(case["markdown"])["decision"]
        print(f"{case['id']}: expected {case['expected']}, received {decision}")
        mismatches += decision != case["expected"]
    return int(bool(mismatches))


if __name__ == "__main__":
    raise SystemExit(main())
