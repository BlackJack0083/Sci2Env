"""Compare the production Node 1 judge against labeled material reports."""

import sys
import argparse
import hashlib
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))

from proposal_feedback import CRITERIA, assess, judge_identity


CASES = Path(__file__).resolve().parents[1] / "tests/fixtures/proposal-eval.json"


def load_cases(path):
    bundle = json.loads(path.read_text())
    cases = []
    for case in bundle["cases"]:
        sources = {**bundle["sources"], **case.get("replace_sources", {})}
        issues = case.get("issues", [])
        contents = json.dumps([sources, issues], sort_keys=True).encode()
        digest = hashlib.sha256(contents).hexdigest()[:40]
        report = {"task": bundle["task"], "head": digest,
                  "sources": sources, "issues": issues}
        targets = case["expected_checks"]
        if (case["expected"] not in {"pass", "revise"} or not targets
                or any(key not in CRITERIA or value not in {"pass", "revise"} for key, value in targets.items())):
            raise ValueError(f"Invalid label in {case['id']}")
        if any(existing["id"] == case["id"] for existing, _ in cases):
            raise ValueError(f"Duplicate case {case['id']}")
        cases.append((case, report))
    if not cases:
        raise ValueError("No labeled cases")
    return cases


def evaluate(cases, judge):
    results = []
    for case, report in cases:
        assessment = judge(report)
        actual = "pass" if assessment.passed else "revise"
        differences = {key: {"expected": expected, "actual": assessment.checks[key]["status"]}
                       for key, expected in case["expected_checks"].items()
                       if assessment.checks[key]["status"] != expected}
        results.append({"id": case["id"], "expected": case["expected"], "actual": actual, "science_decision": assessment.decision,
                        "check_differences": differences, "served_model": assessment.served_model})
    return {
        "judge": judge_identity(), "cases": results,
        "missed_revisions": sum(r["expected"] == "revise" and r["actual"] == "pass" for r in results),
        "unnecessary_revisions": sum(r["expected"] == "pass" and r["actual"] == "revise" for r in results),
        "matched": sum(r["expected"] == r["actual"] and not r["check_differences"] for r in results),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--live", action="store_true", help="send reports to the configured model gateway")
    args = parser.parse_args()
    cases = load_cases(args.cases)
    if not args.live:
        print(f"Validated {len(cases)} labeled examples offline.")
        return 0
    result = evaluate(cases, assess)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result["matched"] != len(cases))


if __name__ == "__main__":
    raise SystemExit(main())
