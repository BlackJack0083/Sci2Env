"""Dual-track isolation: whoever writes the solution never sees criteria or reference values; whoever
writes the grader or the examples never sees the solution.

A unique token is planted on each side; the tests assert it reaches neither the other track's request
nor the files of the other track.
"""

from __future__ import annotations

import json

from node3.pipeline.env_builder import build_environment
from node3.pipeline.generate import examples_request, grader_request, solver_request
from node3.pipeline.spec_compiler import compile_spec
from node3.pipeline.synthesizer import synthesize
from node3.profiles import get_profile

SOLUTION_TOKEN = "CANARYTOKEN-SOLUTION-7f3a"
TRUTH_TOKEN = "CANARYTOKEN-RATIONALE-91bc"
AUTHOR_TOKEN = "CANARYTOKEN-AUTHOR-55d0"


def _plant(submission):
    sol = submission / "solution"
    (sol / "solve.py").write_text((sol / "solve.py").read_text() + f"\n# {SOLUTION_TOKEN}\n")
    (sol / "solution.md").write_text((sol / "solution.md").read_text() + f"\n{SOLUTION_TOKEN}\n")
    ver = submission / "tests" / "verification.md"
    ver.write_text(ver.read_text().replace("| Reference fit and", f"| {TRUTH_TOKEN} Reference fit and"))
    ins = submission / "instruction.md"
    ins.write_text(ins.read_text() + f"\n## Author Information\n\n- Name: {AUTHOR_TOKEN}\n- Email: someone@example.org\n")


def _seen(build, cs, src) -> str:
    return json.dumps(build(cs.ir, src).model_dump(), ensure_ascii=False).replace("\\n", "\n")


def test_each_request_holds_only_what_its_track_may_see(submission_copy):
    _plant(submission_copy)
    cs = compile_spec(submission_copy, get_profile("sci2env"))
    a, b, x = (_seen(build, cs, submission_copy) for build in (solver_request, grader_request, examples_request))
    assert SOLUTION_TOKEN in a and SOLUTION_TOKEN not in b and SOLUTION_TOKEN not in x
    assert TRUTH_TOKEN in b and TRUTH_TOKEN in x and TRUTH_TOKEN not in a
    truth_row = (submission_copy / "tests/reference/truth.csv").read_text().splitlines()[1]
    assert truth_row in b and truth_row in x and truth_row not in a  # reference values: for the grader only
    data_row = sorted((submission_copy / "data").rglob("*.csv"))[0].read_text().splitlines()[1]
    assert data_row in a and data_row not in b and data_row not in x  # the grader runs without the inputs
    for seen in (a, b, x):
        assert AUTHOR_TOKEN not in seen and "someone@example.org" not in seen  # who wrote the task is no part of it


def test_a_request_may_only_write_its_own_files(submission_copy):
    cs = compile_spec(submission_copy, get_profile("sci2env"))
    assert solver_request(cs.ir, submission_copy).allowed_outputs == ["solution/node3_solve.py"]
    assert grader_request(cs.ir, submission_copy).allowed_outputs == ["tests/node3_checks.py"]
    assert examples_request(cs.ir, submission_copy).allowed_outputs == ["tests/node3_examples.json", "tests/examples/node3_*/*"]


def test_the_files_of_one_track_hold_nothing_of_the_other(submission_copy, tmp_path):
    _plant(submission_copy)
    profile = get_profile("sci2env")
    cs = compile_spec(submission_copy, profile)
    pkg, gen = build_environment(cs, profile, tmp_path / "out")
    synthesize(cs, profile, pkg, gen)
    for f in (pkg / "tests").rglob("*"):
        if f.is_file():
            assert SOLUTION_TOKEN not in f.read_text(errors="replace"), f
    for f in (pkg / "solution").rglob("*"):
        if f.is_file():
            assert TRUTH_TOKEN not in f.read_text(errors="replace"), f
    # verifier-only data never reaches the agent image build context
    truth_bytes = (pkg / "tests/reference/truth.csv").read_bytes()
    assert all(f.read_bytes() != truth_bytes for f in (pkg / "environment").rglob("*") if f.is_file())
