"""Format a Harbor rubric report or trial rewards for the PR comment."""

import json
import math
import os
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


def results(mode, attempts):
    root = Path("jobs") / mode
    if mode == "run":
        trials = [json.loads(p.read_text()) for p in sorted(root.glob("*/result.json"))]
        if len(trials) != attempts:
            raise ValueError("Incomplete Harbor trials")
        scores = []
        for trial in trials:
            rewards = (trial.get("verifier_result") or {}).get("rewards") or {}
            score = rewards.get("reward")
            if trial.get("exception_info") or type(score) not in (int, float) or not math.isfinite(score):
                raise ValueError("Harbor did not return a valid trial reward")
            scores.append(str(score))
        return "Trial rewards: " + ", ".join(scores)
    report = json.loads((root / "check_report.json").read_text())["results"]
    return format_review(report, Path("rubric.toml").read_text())


def format_review(report, rubric):
    """Format a complete Harbor report in the order of the trusted rubric."""
    expected = [c["name"] for c in tomllib.loads(rubric)["criteria"]]
    if len(report) != 1 or report[0].get("error") or set(report[0]["checks"]) != set(expected):
        raise ValueError("Incomplete Harbor rubric report")
    lines = []
    for name in expected:
        check = report[0]["checks"][name]
        if check["outcome"] not in {"pass", "fail", "not_applicable"}:
            raise ValueError("Unknown rubric outcome")
        explanation = " ".join(check["explanation"].split()).replace("@", "＠")
        lines.append(f"{name} [{check['outcome']}]  {explanation[:750]}")
    return "\n".join(lines)


if __name__ == "__main__":
    Path("result.txt").write_text(results(os.environ["MODE"], int(os.environ["ATTEMPTS"])))
