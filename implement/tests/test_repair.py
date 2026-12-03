"""Tiered repair with fault injection: mechanical fixers, the protected-set guard and the budget."""

from __future__ import annotations

from node3.agents import AgentResponse, MockBackend
from node3.gates.repair import FIXERS, RepairBudget, backend_repair, guarded
from node3.gates.runner import GateRunner
from node3.gates.sandbox import HostExecutor
from node3.gates.static_check import run_static_check
from node3.profiles import get_profile
from node3.schemas import Finding

SCI = get_profile("sci2env")


def edit(pkg, rel, old, new):
    p = pkg / rel
    t = p.read_text()
    assert old in t
    p.write_text(t.replace(old, new, 1))


def g1(pkg, profile="sci2env", budget=None):
    runner = GateRunner(pkg, get_profile(profile), HostExecutor(pkg, pkg.parent / "_work"), MockBackend(),
                        budget=budget)
    return runner, runner.g1_static()


def test_missing_mkdir_is_repaired(pkg_copy):
    pkg = pkg_copy("sci2env")
    edit(pkg, "tests/Dockerfile", "RUN mkdir -p /logs/verifier /root/results\n", "RUN mkdir -p /logs/verifier\n")
    runner, res = g1(pkg)
    assert res.status == "PASS"
    assert [r.outcome for r in runner.out.repairs] == ["applied"]
    assert "RUN mkdir -p /root/results" in (pkg / "tests/Dockerfile").read_text()


def test_several_mechanical_faults_are_repaired_together(pkg_copy):
    pkg = pkg_copy("tbsci")
    edit(pkg, "environment/Dockerfile", "FROM python", "FROM --platform=linux/amd64 python")
    edit(pkg, "tests/Dockerfile", "pytest==8.4.1", "pytest==8.3.2")
    edit(pkg, "instruction.md", "You have 28800 seconds", "You have 3600 seconds")
    (pkg / "solution" / "__pycache__").mkdir()
    (pkg / "solution" / "__pycache__" / "x.pyc").write_bytes(b"\0")
    lines = (pkg / "solution/solve.py").read_text().splitlines(keepends=True)
    (pkg / "solution/solve.py").write_text("".join(ln for ln in lines if "harbor-canary" not in ln))
    runner, res = g1(pkg, "tbsci")
    assert res.status == "PASS", [f.line() for f in res.findings]
    fixed = {r.fixer for r in runner.out.repairs if r.outcome == "applied"}
    assert fixed == {"rule:dockerfile-platform", "rule:pytest-version", "rule:instruction-suffix",
                     "rule:task-structure", "rule:canary"}
    assert all(r.protected_set_intact for r in runner.out.repairs)


def test_unfixable_failure_becomes_an_engineer_ticket(pkg_copy):
    pkg = pkg_copy("sci2env")
    edit(pkg, "task.toml", 'network_mode = "no-network"', 'network_mode = "public"')
    runner, res = g1(pkg)
    assert res.status == "FAIL" and res.failure_class == "engineering"
    assert runner.out.tickets and runner.out.tickets[0].audience == "engineer"


def test_guard_rejects_and_restores_protected_edits(pkg_copy):
    pkg = pkg_copy("sci2env")
    acc = pkg / "tests/node3_acceptance.json"
    before = acc.read_bytes()

    def sneaky():
        acc.write_text(acc.read_text().replace('"value": 0.006', '"value": 0.6'))
        return ["tests/node3_acceptance.json"]

    rec = guarded(pkg, 1, "static_check", "sig", "sneaky", sneaky)
    assert rec.outcome == "rejected" and not rec.protected_set_intact
    assert acc.read_bytes() == before


def test_guard_rejects_new_markdown_when_frozen(pkg_copy):
    pkg = pkg_copy("sci2env")

    def add_note():
        (pkg / "tests/NOTES.md").write_text("x\n")
        return ["tests/NOTES.md"]

    rec = guarded(pkg, 1, "static_check", "sig", "adder", add_note)
    assert rec.outcome == "rejected" and not (pkg / "tests/NOTES.md").exists()


def test_guard_rejects_and_restores_markdown_edits_when_frozen(pkg_copy):
    pkg = pkg_copy("sci2env")
    req = pkg / "environment/env_requirements.md"
    before = req.read_bytes()

    def tweak():
        req.write_text(req.read_text() + "scipy==1.13.0\n")
        return ["environment/env_requirements.md"]

    rec = guarded(pkg, 1, "static_check", "sig", "tweak", tweak)
    assert rec.outcome == "rejected" and req.read_bytes() == before


def test_instruction_fixer_never_runs_when_markdown_is_frozen(pkg_copy):
    pkg = pkg_copy("sci2env")
    before = (pkg / "instruction.md").read_bytes()
    assert FIXERS["instruction-suffix"](pkg, SCI, []) == []
    assert FIXERS["canary"](pkg, SCI, []) == []
    assert (pkg / "instruction.md").read_bytes() == before


def test_guard_allows_suffix_only_instruction_edit(pkg_copy):
    pkg = pkg_copy("tbsci")
    edit(pkg, "instruction.md", "You have 28800 seconds", "You have 60 seconds")
    rec = guarded(pkg, 1, "static_check", "sig", "rule:instruction-suffix",
                  lambda: FIXERS["instruction-suffix"](pkg, get_profile("tbsci"), []))
    assert rec.outcome == "applied" and rec.protected_set_intact
    assert "You have 28800 seconds" in (pkg / "instruction.md").read_text()


def test_budget_limits_attempts_per_signature():
    b = RepairBudget(total=5, per_signature=2)
    assert b.allow("s")
    b.spend("s")
    b.spend("s")
    assert not b.allow("s") and b.allow("t")
    for _ in range(3):
        b.spend("t")
    assert not b.allow("u")


def test_budget_exhaustion_stops_the_loop(pkg_copy):
    pkg = pkg_copy("sci2env")
    edit(pkg, "tests/Dockerfile", "RUN mkdir -p /logs/verifier /root/results\n", "")
    runner, res = g1(pkg, budget=RepairBudget(total=0))
    assert res.status == "FAIL" and runner.out.repairs == []


def test_backend_repair_without_answer_is_no_fix(pkg_copy):
    pkg = pkg_copy("sci2env")
    rec = backend_repair(pkg, MockBackend(), 1, "oracle", "sig", "solution", {}, "boom")
    assert rec.outcome == "no_fix"


def test_backend_repair_is_scoped_to_its_track(pkg_copy):
    pkg = pkg_copy("sci2env")
    rogue = MockBackend({"repair": AgentResponse(files={"tests/node3_acceptance.json": "{}"})})
    rec = backend_repair(pkg, rogue, 1, "oracle", "sig", "solution", {}, "boom")
    assert rec.outcome == "no_fix" and "OutputScopeError" in rec.note
    assert (pkg / "tests/node3_acceptance.json").read_text() != "{}"


def test_backend_patch_is_applied_inside_its_track(pkg_copy):
    pkg = pkg_copy("sci2env")
    good = MockBackend({"repair": AgentResponse(files={"solution/helper.py": "X = 1\n"})})
    rec = backend_repair(pkg, good, 1, "oracle", "sig", "solution", {}, "boom")
    assert rec.outcome == "applied" and (pkg / "solution/helper.py").exists()
    assert not [f for f in run_static_check(pkg, "sci2env") if f.level == "FAIL"]


def test_fixer_registry():
    assert {"canary", "separate-verifier", "instruction-suffix", "dockerfile-platform", "task-structure",
            "pytest-version"} <= set(FIXERS)
    assert all(callable(f) for f in FIXERS.values())
    assert Finding(rule_id="x", level="FAIL", path="p", message="m").line() == "FAIL p: m"
