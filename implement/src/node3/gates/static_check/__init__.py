"""G1 static check: a rule registry aligned with Terminal-Bench-Science's ci_checks.

Output protocol (same as TB-Science): ``FAIL <path>: <reason>`` / ``WARN <path>: <reason>``;
the gate fails on any FAIL. Rule ids reuse the TB-Science script names where the semantics
match; extensions are marked in rules.py.
"""

from __future__ import annotations

from pathlib import Path

from node3.gates.static_check.base import RULES, TaskPackage
from node3.gates.static_check import rules as _rules  # noqa: F401  (registers the rules)
from node3.profiles import Profile, get_profile
from node3.schemas import Finding


def run_static_check(pkg_dir: Path, profile: Profile | str, only: list[str] | None = None) -> list[Finding]:
    profile = get_profile(profile) if isinstance(profile, str) else profile
    pkg = TaskPackage.load(Path(pkg_dir), profile)
    findings: list[Finding] = []
    for rule_id, fn in RULES.items():
        if only and rule_id not in only:
            continue
        try:
            findings.extend(fn(pkg))
        except Exception as exc:  # a crashing rule is itself a finding, never a silent pass
            findings.append(Finding(rule_id=rule_id, level="FAIL", path=str(pkg_dir), message=f"rule crashed: {exc!r}"))
    return findings


__all__ = ["RULES", "TaskPackage", "run_static_check"]
