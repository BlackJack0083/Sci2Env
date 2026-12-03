"""Dual-track isolation: Track A never sees answers or acceptance; Track B never sees the solution.

A unique token is planted in each protected side; the test asserts it reaches neither the other
track's context nor the files that track produced.
"""

from __future__ import annotations

import json

from node3.agents import AgentResponse, MockBackend, OutputScopeError
from node3.pipeline.env_builder import build_environment
from node3.pipeline.spec_compiler import compile_spec
from node3.pipeline.synthesizer import build_track_a_context, build_track_b_context, synthesize
from node3.profiles import get_profile

SOLUTION_TOKEN = "CANARYTOKEN-SOLUTION-7f3a"
TRUTH_TOKEN = "CANARYTOKEN-RATIONALE-91bc"


def _plant(submission):
    sol = submission / "solution"
    (sol / "solve.py").write_text((sol / "solve.py").read_text() + f"\n# {SOLUTION_TOKEN}\n")
    (sol / "solution.md").write_text((sol / "solution.md").read_text() + f"\n{SOLUTION_TOKEN}\n")
    ver = submission / "tests" / "verification.md"
    ver.write_text(ver.read_text().replace("| Reference fit and", f"| {TRUTH_TOKEN} Reference fit and"))


def test_contexts_are_disjoint(submission_copy, tmp_path):
    _plant(submission_copy)
    cs = compile_spec(submission_copy, get_profile("sci2env"))
    a = json.dumps(build_track_a_context(cs.ir), ensure_ascii=False)
    b = json.dumps(build_track_b_context(cs.ir), ensure_ascii=False)
    assert SOLUTION_TOKEN in a and SOLUTION_TOKEN not in b
    assert TRUTH_TOKEN in b and TRUTH_TOKEN not in a
    assert "acceptance" not in build_track_a_context(cs.ir)
    assert "reference_solution" not in build_track_b_context(cs.ir)
    assert "truth" not in {d["id"] for d in build_track_a_context(cs.ir)["environment"]["agent_data"]}


def test_backend_sees_isolated_contexts_and_outputs_stay_clean(submission_copy, tmp_path):
    _plant(submission_copy)
    profile = get_profile("sci2env")
    cs = compile_spec(submission_copy, profile)
    pkg, gen = build_environment(cs, profile, tmp_path / "out")
    backend = MockBackend()
    synthesize(cs, profile, pkg, gen, backend)
    assert SOLUTION_TOKEN not in backend.seen_by("track_b")
    assert TRUTH_TOKEN not in backend.seen_by("track_a")
    for f in (pkg / "tests").rglob("*"):
        if f.is_file():
            assert SOLUTION_TOKEN not in f.read_text(errors="replace"), f
    for f in (pkg / "solution").rglob("*"):
        if f.is_file():
            assert TRUTH_TOKEN not in f.read_text(errors="replace"), f
    # verifier-only data never reaches the agent image build context
    truth_bytes = (pkg / "tests/reference/truth.csv").read_bytes()
    assert all(f.read_bytes() != truth_bytes for f in (pkg / "environment").rglob("*") if f.is_file())


def test_backend_writes_outside_its_track_are_refused(submission_copy, tmp_path):
    profile = get_profile("sci2env")
    cs = compile_spec(submission_copy, profile)
    pkg, gen = build_environment(cs, profile, tmp_path / "out")
    rogue = MockBackend({"track_a": AgentResponse(files={"tests/node3_grade.py": "print('pwned')"})})
    try:
        synthesize(cs, profile, pkg, gen, rogue)
    except OutputScopeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("track A wrote into tests/")
    assert "pwned" not in (pkg / "tests").joinpath("node3_grade.py").read_text() if (pkg / "tests/node3_grade.py").exists() else True


def test_absolute_and_parent_paths_are_refused(submission_copy, tmp_path):
    profile = get_profile("sci2env")
    cs = compile_spec(submission_copy, profile)
    pkg, gen = build_environment(cs, profile, tmp_path / "out")
    for bad in ("/etc/passwd", "solution/../tests/x.py"):
        rogue = MockBackend({"track_a": AgentResponse(files={bad: "x"})})
        try:
            synthesize(cs, profile, pkg, gen, rogue)
        except OutputScopeError:
            continue
        raise AssertionError(f"{bad} was accepted")
