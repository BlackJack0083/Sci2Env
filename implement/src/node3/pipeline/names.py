"""Names of the files node3 adds to a task directory.

Harbor and Sci2Env fix five names (FIXED). If the expert already has one of these files, theirs is used as
it is and node3 writes nothing there. Every other file node3 adds carries the prefix ``node3_``, so it can
not collide with expert material, now or after a later edit. The copies of data/ and tools/ under
environment/ keep their names (an identical expert copy is left alone; a different one is a conflict); when
there are too many of them, each folder becomes one tar instead (see pipeline/archive.py)."""

from __future__ import annotations

import re

FIXED = ("task.toml", "environment/Dockerfile", "tests/Dockerfile", "tests/test.sh", "solution/solve.sh")

ACCEPTANCE = "tests/node3_acceptance.json"      # what is graded, compiled from the expert's material
GRADE = "tests/node3_grade.py"                  # grades the hand-in, writes reward-details.json
EMIT_REWARD = "tests/node3_emit_reward.py"      # reward-details.json -> Harbor's reward.json (structured reward)
TEST_OUTPUTS = "tests/node3_test_outputs.py"    # one named pytest case per check, for the CTRF report
SOLVER = "solution/node3_solve.py"              # the reference solution, when a model wrote it from solution.md
CHECKS = "tests/node3_checks.py"                # the grader, when a model wrote it from verification.md
EXAMPLES = "tests/node3_examples.json"          # hand-ins a model made to test the grader, and what each earns
EXAMPLES_DIR = "tests/examples"                 # ... their files: tests/examples/node3_<id>/<hand-in file>
COMPILED_IR = "authoring/provenance/node3_task_spec.yaml"
MANIFEST = "authoring/provenance/node3_manifest.json"   # which files are node3's, with their hashes


def archive_name(folder: str) -> str:
    """The tar that stands for environment/<folder>/."""
    return f"environment/node3_{folder}.tar"


def is_archive(rel: str) -> bool:
    return re.fullmatch(r"environment/node3_[^/]+\.tar", rel) is not None
