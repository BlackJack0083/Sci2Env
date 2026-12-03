"""The expert's own grading script (pytest files or tests/test.sh), and what happens when there is none:
the project team writes it, the expert's Markdown stays untouched."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from node3.gates.fixtures import FixtureCase
from node3.gates.sandbox import rebase
from node3.gates.static_check import run_static_check
from node3.pipeline.names import ACCEPTANCE, EMIT_REWARD, GRADE, MANIFEST, TEST_OUTPUTS
from node3.pipeline.orchestrator import RunConfig, implement, run
from node3.pipeline.render import TEMPLATES
from node3.pipeline.spec_compiler import SpecError, absolute_paths, compile_spec, example_dirs, find_grader, infer_deliverables
from node3.pipeline.writeback import markdown, snapshot
from node3.profiles import get_profile

INSTRUCTION = """# 求和

读取`/root/data/numbers.txt`（每行一个整数），把总和与个数写入/root/results/answer.json，格式为 {"total": 整数, "count": 整数}。
"""
SOLVE = """import json, pathlib
xs = [int(x) for x in pathlib.Path('/root/data/numbers.txt').read_text().split()]
out = pathlib.Path('/root/results'); out.mkdir(parents=True, exist_ok=True)
(out / 'answer.json').write_text(json.dumps({'total': sum(xs), 'count': len(xs)}))
"""
TEST_OUTPUTS_PY = """import json
from pathlib import Path

ANSWER = json.loads(Path('/root/results/answer.json').read_text())
TRUTH = json.loads(Path('/tests/reference/truth.json').read_text())


def test_total():
    assert ANSWER['total'] == TRUTH['total']


def test_count():
    assert ANSWER['count'] == TRUTH['count']
"""
TEST_SH = """#!/bin/bash
mkdir -p /logs/verifier
if python3 /tests/judge.py; then echo 1 > /logs/verifier/reward.txt; else echo 0 > /logs/verifier/reward.txt; fi
"""
JUDGE = """import json, sys
a = json.load(open('/root/results/answer.json'))
t = json.load(open('/tests/reference/truth.json'))
sys.exit(0 if a == t else 1)
"""
TASK = "tasks/mathematical-and-physical-sciences/mechanics/sum-numbers"


def put(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def prose_task(tmp_path) -> Path:
    """A complete submission whose grading is only described in words."""
    root = tmp_path / "pr" / TASK
    put(root, "instruction.md", INSTRUCTION)
    put(root, "environment/env_requirements.md", "# 环境\n\n- Python 3.11\n")
    put(root, "data/numbers.txt", "1\n2\n3\n")
    put(root, "solution/solution.md", "# 解法\n\n逐行相加。\n")
    put(root, "solution/solve.py", SOLVE)
    put(root, "solution/expected/answer.json", json.dumps({"total": 6, "count": 3}))
    put(root, "tests/verification.md", "# 怎么判\n\n总和与个数都要和标准答案完全相等。标准答案由生成器得到。\n")
    put(root, "tests/reference/truth.json", json.dumps({"total": 6, "count": 3}))
    put(root, "tests/examples/pass/same.json", json.dumps({"count": 3, "total": 6}))
    put(root, "tests/examples/fail/off-by-one.json", json.dumps({"total": 5, "count": 3}))
    return root


@pytest.fixture
def script_task(prose_task) -> Path:
    put(prose_task, "tests/test_outputs.py", TEST_OUTPUTS_PY)
    return prose_task


def cfg(tmp_path) -> RunConfig:
    return RunConfig(sandbox="docker", out_root=tmp_path / "build")  # simulated: see conftest


# ---------------------------------------------------------------- no script: the project team writes it
def test_prose_only_grading_is_the_project_teams_job(prose_task, tmp_path):
    before = snapshot(prose_task)
    rep = implement(prose_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.gates == []
    assert [t.audience for t in rep.tickets] == ["engineer"] and "[A39]" in rep.tickets[0].evidence[0]
    assert snapshot(prose_task) == before

    put(prose_task, "tests/test_outputs.py", TEST_OUTPUTS_PY)  # the project team's script: not Markdown
    rep = implement(prose_task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]
    assert markdown(snapshot(prose_task)) == markdown(before)  # the approval still holds


def test_nothing_said_about_grading_goes_back_to_the_expert(prose_task, tmp_path):
    (prose_task / "tests/verification.md").unlink()
    rep = run(prose_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_EXPERT" and any("[A36]" in e for e in rep.tickets[0].evidence)


def test_both_kinds_of_missing_parts_make_two_tickets(prose_task, tmp_path):
    (prose_task / "solution/solve.py").unlink()                      # words only: the project team writes the code
    put(prose_task, "instruction.md", "# 求和\n\n求总和，写入结果文件。\n")  # does not say which file: the expert
    rep = run(prose_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_EXPERT"
    by_owner = {t.audience: " ".join(t.evidence) for t in rep.tickets}
    assert set(by_owner) == {"expert", "engineer"}
    assert "[A21]" in by_owner["expert"] and "[A39]" in by_owner["engineer"]


def test_a_script_nobody_can_run_is_the_project_teams_job(prose_task):
    put(prose_task, "tests/check_answer.py", "print('ok')\n")
    with pytest.raises(SpecError) as exc:
        compile_spec(prose_task, get_profile("sci2env"))
    f = next(x for x in exc.value.findings if x.code == "A39")
    assert f.owner == "engineer" and "tests/check_answer.py" in f.message


# ---------------------------------------------------------------- pytest files
def test_expert_pytest_files_grade_the_hand_in(script_task, tmp_path):
    before = snapshot(script_task)
    rep = implement(script_task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]
    matrix = {r["id"]: r for r in rep.gate("fixture_check").evidence["matrix"]}
    assert set(matrix) == {"pass_same", "fail_off_by_one", "__nop__", "__empty__", "__garbage__", "__expected__"}
    assert matrix["fail_off_by_one"]["failed"] == ["test_total"] and matrix["fail_off_by_one"]["reward"] == 0.0
    assert matrix["__expected__"]["reward"] == 1.0
    after = snapshot(script_task)
    assert {k: v for k, v in after.items() if k in before} == before  # the expert's files are untouched
    assert {GRADE, EMIT_REWARD, TEST_OUTPUTS, ACCEPTANCE, "tests/test.sh"} <= set(after) - set(before)
    assert not [f for f in run_static_check(script_task, "sci2env") if f.level == "FAIL"]
    report = (tmp_path / "build/runs/sum-numbers/verification_report.md").read_text()
    assert "任务自带的评分脚本" in report and "`tests/test_outputs.py`" in report and "`/root/results/answer.json`" in report

    again = implement(script_task, cfg(tmp_path))  # the generated test.sh is not taken for the expert's
    assert again.written_back == [] and snapshot(script_task) == after


def test_a_script_that_lets_anything_pass_is_caught(script_task, tmp_path):
    put(script_task, "tests/test_outputs.py", "def test_nothing():\n    assert True\n")
    rep = run(script_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_EXPERT"
    bad = {r["id"] for r in rep.gate("fixture_check").evidence["matrix"] if not r["ok"]}
    assert {"__empty__", "__garbage__", "fail_off_by_one"} <= bad


def test_a_reference_solution_that_fails_the_script_goes_to_the_expert(script_task, tmp_path):
    put(script_task, "solution/solve.py", SOLVE.replace("sum(xs)", "sum(xs) + 1"))
    rep = run(script_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_EXPERT" and rep.gate("oracle").status == "FAIL"
    assert any("test_total" in e for t in rep.tickets for e in t.evidence)


def test_repairs_may_not_touch_the_experts_script(script_task, tmp_path):
    rep = run(script_task, cfg(tmp_path))
    man = json.loads((Path(rep.package_dir) / MANIFEST).read_text())
    assert {"tests/test_outputs.py", "tests/reference/truth.json", ACCEPTANCE, "instruction.md"} <= set(man["protected_digests"])


def test_the_script_wins_over_a_table_and_says_so(submission_copy):
    put(submission_copy, "tests/test_outputs.py", "def test_x():\n    assert True\n")
    cs = compile_spec(submission_copy, get_profile("sci2env"))
    assert cs.ir.acceptance.mode == "script" and cs.ir.acceptance.checks == []
    assert any(f.code == "A48" for f in cs.audit)
    assert cs.ir.deliverables.artifacts[0].path == "/root/results/modal_parameters.csv"


def test_caught_by_names_the_script_does_not_have_are_only_a_warning(script_task, tmp_path):
    """An examples table written for a tolerance table names its checks; the expert's script has other names."""
    ver = script_task / "tests/verification.md"
    table = "\n## 正反例\n\n| file | expect | caught_by |\n|---|---|---|\n| examples/fail/off-by-one.json | fail | {} |\n"
    words = ver.read_text()
    ver.write_text(words + table.format("total_accuracy"))
    rep = run(script_task, cfg(tmp_path))
    g2 = rep.gate("fixture_check")
    assert rep.verdict == "VERIFIED" and g2.status == "WARN"
    assert any("total_accuracy" in w for w in g2.evidence["warnings"])
    ver.write_text(words + table.format("test_count"))  # a test it does have, but which does not catch this one
    rep = run(script_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_EXPERT"


@pytest.mark.parametrize("by_test_sh", [False, True])
def test_script_grading_in_the_tbsci_export(script_task, tmp_path, by_test_sh):
    if by_test_sh:
        (script_task / "tests/test_outputs.py").unlink()
        put(script_task, "tests/test.sh", TEST_SH)
        put(script_task, "tests/judge.py", JUDGE)
    put(script_task, "proposal.yaml", "subfield: arithmetic\ntags: [sums]\nkeywords: [sums]\ndescription: Add numbers.\n"
                                      "difficulty: easy to get wrong\nscientific_question: What is the total?\n"
                                      "expert_time_estimate_hours: 1\nrelevant_experience: sums\n"
                                      "conflicts_of_interest: None\nauthors:\n  - {name: A, email: a@example.org, "
                                      "organization: O, profile: https://example.org/a}\n")
    rep = run(script_task, RunConfig(profile="tbsci", sandbox="host", out_root=tmp_path / "build"))
    assert rep.gate("fixture_check").status == "PASS" and rep.gate("oracle").status == "PASS", [
        (t.title, t.evidence) for t in rep.tickets]
    assert rep.gate("nop").status == "PASS" and rep.gate("verifier_output").status == "PASS"


def test_a_table_with_a_helper_script_keeps_the_table_and_says_so(submission_copy):
    put(submission_copy, "tests/helper.py", "print('x')\n")
    cs = compile_spec(submission_copy, get_profile("sci2env"))
    assert cs.ir.acceptance.mode == "table"
    assert any(f.code == "A48" and "tests/helper.py" in f.message for f in cs.audit)


# ---------------------------------------------------------------- the expert's own test.sh
def test_expert_test_sh_is_used_as_it_is(prose_task, tmp_path):
    put(prose_task, "tests/test.sh", TEST_SH)
    put(prose_task, "tests/judge.py", JUDGE)
    rep = implement(prose_task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]
    assert (prose_task / "tests/test.sh").read_text() == TEST_SH
    assert not [f for f in (GRADE, EMIT_REWARD, TEST_OUTPUTS, ACCEPTANCE) if (prose_task / f).exists()]
    assert "tests/test.sh" in rep.kept
    assert "原样沿用的文件：`tests/test.sh`" in (tmp_path / "build/runs/sum-numbers/verification_report.md").read_text()
    assert not [f for f in run_static_check(prose_task, "sci2env") if f.level == "FAIL"]


def test_expert_test_sh_without_a_reward_goes_to_the_project_team(prose_task, tmp_path):
    put(prose_task, "tests/test.sh", "#!/bin/bash\necho no reward here\n")
    rep = implement(prose_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.written_back == []
    assert any(f.rule_id == "reward-contract" and f.level == "WARN" for f in rep.gate("static_check").findings)


def test_expert_test_sh_reward_outside_0_to_1_is_refused(prose_task, tmp_path):
    put(prose_task, "tests/test.sh", TEST_SH.replace("echo 1 >", "echo 7 >"))
    put(prose_task, "tests/judge.py", JUDGE)
    rep = run(prose_task, cfg(tmp_path))
    assert rep.gate("verifier_output").status == "FAIL"


# ---------------------------------------------------------------- several deliverables
def test_several_deliverables(script_task, tmp_path):
    put(script_task, "instruction.md", INSTRUCTION + "\n另外把最大值写入 `/root/results/max.txt`。\n")
    put(script_task, "solution/solve.py", SOLVE + "(out / 'max.txt').write_text(str(max(xs)))\n")
    put(script_task, "solution/expected/max.txt", "3")
    put(script_task, "tests/test_outputs.py", TEST_OUTPUTS_PY + (
        "\n\ndef test_max():\n    assert Path('/root/results/max.txt').read_text().strip() == '3'\n"))
    for f in ("pass/same", "fail/off-by-one"):  # one folder per hand-in
        src = script_task / f"tests/examples/{f}.json"
        put(script_task, f"tests/examples/{f}/answer.json", src.read_text())
        put(script_task, f"tests/examples/{f}/max.txt", "3")
        src.unlink()
    put(script_task, "tests/examples/fail/no-max/answer.json", json.dumps({"total": 6, "count": 3}))  # max.txt missing
    rep = run(script_task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]
    matrix = {r["id"]: r for r in rep.gate("fixture_check").evidence["matrix"]}
    assert matrix["fail_no_max"]["failed"] == ["contract"] and matrix["fail_no_max"]["reward"] == 0.0


def test_hand_ins_are_matched_to_deliverables_by_name(tmp_path):
    arts = ["/root/results/a.json", "/root/results/b.txt"]
    one = put(tmp_path, "b.txt", "x")
    assert FixtureCase("f", "fail", one).place(arts) == {arts[0]: None, arts[1]: one}
    assert FixtureCase("f", "fail", put(tmp_path, "other.json", "x")).place(arts)[arts[0]] is not None
    assert FixtureCase("f", "fail", None).place(arts) == {arts[0]: None, arts[1]: None}
    folder = tmp_path / "in"
    put(folder, "a.json", "{}")
    assert FixtureCase("f", "fail", folder).place(arts) == {arts[0]: folder / "a.json", arts[1]: None}


# ---------------------------------------------------------------- reading the submission
def test_deliverables_are_read_from_the_instruction():
    text = ("读取/root/data/a.csv，结果写入/root/results/out.json。脚本见 https://example.org/x/y.csv，"
            "不要动 /usr/lib/x.so。图存 `/root/results/fig.png`. 目录 /root/results/ 已建好。")
    assert infer_deliverables(text, ["/root/data/"]) == ["/root/results/out.json", "/root/results/fig.png"]
    assert "/x/y.csv" not in absolute_paths(text)


def test_grader_files_are_found_and_material_is_not_mistaken_for_one(prose_task):
    put(prose_task, "tests/reference/test_data.py", "x = 1\n")
    assert find_grader(prose_task) == (None, [], [])
    put(prose_task, "tests/unit/test_a.py", "")
    put(prose_task, "tests/conftest.py", "")
    put(prose_task, "tests/helpers.py", "")
    assert find_grader(prose_task) == ("pytest", ["tests/unit/test_a.py"], [])
    put(prose_task, "tests/test.sh", TEST_SH)
    assert find_grader(prose_task)[0] == "test_sh"


def test_examples_folder_is_read_without_a_table(prose_task):
    rows = example_dirs(prose_task)
    assert [(r["id"], r["expect"], r["path"]) for r in rows] == [
        ("pass_same", "pass", "tests/examples/pass/same.json"),
        ("fail_off_by_one", "fail", "tests/examples/fail/off-by-one.json")]


def test_requirements_txt_of_the_script_goes_into_the_grading_image(script_task):
    put(script_task, "tests/requirements.txt", "numpy==1.26.4  # arrays\npytest==7.0.0\n")
    cs = compile_spec(script_task, get_profile("sci2env"))
    assert cs.ir.environment.verifier.pip == {"numpy": "1.26.4"}  # node3 adds its own pytest pin
    put(script_task, "tests/requirements.txt", "numpy>=1.26\n")
    with pytest.raises(SpecError) as exc:
        compile_spec(script_task, get_profile("sci2env"))
    assert [f.code for f in exc.value.findings if f.severity == "blocker"] == ["A32"]


def test_proposal_yaml_can_name_the_deliverables(script_task):
    put(script_task, "proposal.yaml", "artifacts: [/root/results/answer.json]\n")
    put(script_task, "instruction.md", INSTRUCTION + "\n参考格式见 /root/results/template.json。\n")
    cs = compile_spec(script_task, get_profile("sci2env"))
    assert [a.path for a in cs.ir.deliverables.artifacts] == ["/root/results/answer.json"]


def test_a_truth_file_named_like_the_deliverable_is_no_leak(script_task, tmp_path):
    truth = script_task / "tests/reference/truth.json"
    put(script_task, "tests/reference/answer.json", truth.read_text())
    truth.unlink()
    put(script_task, "tests/test_outputs.py", TEST_OUTPUTS_PY.replace("truth.json", "answer.json"))
    rep = run(script_task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]


def test_scripts_with_container_paths_run_in_host_mode():
    root = Path("/tmp/fake")
    tops = {"/root", "/tests"}
    assert rebase("open('/root/a.csv'); p = '/tests/x'; u = 'https://h/tests/x'; q = '/rootfs'", root, tops) == \
        "open('/tmp/fake/root/a.csv'); p = '/tmp/fake/tests/x'; u = 'https://h/tests/x'; q = '/rootfs'"
    assert rebase("TASK_ROOT; '/root/a'", root, tops) == "TASK_ROOT; '/root/a'"


# ---------------------------------------------------------------- the runtime itself
@pytest.fixture
def box(tmp_path) -> Path:
    put(tmp_path, ACCEPTANCE, json.dumps({"format": "acceptance/v1", "mode": "script", "reward_mode": "structured",
                                          "artifacts": ["/out/a.txt"], "tests": ["tests/test_a.py"]}))
    put(tmp_path, "out/a.txt", "1")
    return tmp_path


def grade(box: Path, test_code: str | None, *argv: str) -> tuple[int, dict | None]:
    if test_code is not None:
        put(box, "tests/test_a.py", test_code)
    r = subprocess.run([sys.executable, "-B", str(TEMPLATES / "runtime" / "grade_tests.py"), *argv], capture_output=True,
                       text=True, env={"TASK_ROOT": str(box), "PATH": "/usr/bin:/bin"})
    f = box / "logs/verifier/reward-details.json"
    return r.returncode, json.loads(f.read_text()) if f.is_file() else None


def test_grade_tests_all_pass(box):
    rc, det = grade(box, "def test_a(): pass\ndef test_b(): pass\n")
    assert rc == 0 and det["reward"] == 1.0 and det["passed"]
    assert set(det["checks"]) == {"contract", "test_a", "test_b"}


@pytest.mark.parametrize("code", [
    "def test_a(): assert 1 == 2, 'off'\ndef test_b(): pass\n",                           # a failing test
    "import json\nX = json.loads('not json')\ndef test_a(): pass\n",                      # the hand-in breaks the import
    "import pytest\n@pytest.mark.skip\ndef test_a(): pass\ndef test_b(): pass\n",         # a skipped test proves nothing
    "import pytest\n@pytest.fixture\ndef x(): raise ValueError('bad')\ndef test_a(x): pass\n",  # setup fails
])
def test_grade_tests_anything_else_is_zero(box, code):
    rc, det = grade(box, code)
    assert rc == 0 and det["reward"] == 0.0 and not det["passed"] and det["diagnostics"]


def test_grade_tests_missing_deliverable_does_not_run_the_tests(box):
    (box / "out/a.txt").unlink()
    rc, det = grade(box, "raise SystemExit('must not run')\n")
    assert rc == 0 and det["reward"] == 0.0 and set(det["checks"]) == {"contract"}


@pytest.mark.parametrize("code", ["x = 1\n", None])  # no test at all; the test file is missing
def test_grade_tests_a_broken_grader_is_not_a_zero(box, code):
    rc, det = grade(box, code)
    assert rc == 2 and det is None


# points per test: what a grader a model wrote from the criteria comes with
@pytest.fixture
def points_box(box) -> Path:
    acc = json.loads((box / ACCEPTANCE).read_text())
    put(box, ACCEPTANCE, json.dumps({**acc, "weights": {"test_a": 0.25, "test_b": 0.6, "test_c": 0.15}}))
    return box


THREE = "def test_a(): pass\ndef test_b(): assert 1 == 2, 'off'\ndef test_c(): pass\n"


def test_grade_tests_the_reward_is_the_points_of_the_tests_that_pass(points_box):
    rc, det = grade(points_box, THREE)
    assert rc == 0 and det["reward"] == 0.4 and not det["passed"]
    assert {k: (v["passed"], v["weight"]) for k, v in det["checks"].items() if k != "contract"} == {
        "test_a": (True, 0.25), "test_b": (False, 0.6), "test_c": (True, 0.15)}
    assert [d["check_id"] for d in det["diagnostics"]] == ["test_b"]
    rc, det = grade(points_box, THREE.replace("assert 1 == 2, 'off'", "pass"))
    assert det["reward"] == 1.0 and det["passed"]
    rc, det = grade(points_box, THREE.replace("pass", "assert False"))
    assert det["reward"] == 0.0


def test_grade_tests_a_test_that_did_not_run_earned_nothing(points_box):
    rc, det = grade(points_box, "def test_a(): pass\ndef test_b(): pass\n")  # test_c is gone from the file
    assert rc == 0 and det["reward"] == 0.85 and not det["passed"] and det["checks"]["test_c"]["message"] == "did not run"
    rc, det = grade(points_box, "import json\nX = json.loads('not json')\n" + THREE)  # nothing can be imported
    assert rc == 0 and det["reward"] == 0.0


def test_grade_tests_only_a_hand_in_that_passes_everything_gets_one(points_box):
    acc = json.loads((points_box / ACCEPTANCE).read_text())
    put(points_box, ACCEPTANCE, json.dumps({**acc, "weights": {"test_a": 0.5, "test_b": 0.0000004, "test_c": 0.4999996}}))
    rc, det = grade(points_box, THREE)
    assert det["reward"] == 0.999999 and not det["passed"]  # 0.9999996 is not rounded up to a full score


def test_grade_tests_no_hand_in_no_points(points_box):
    (points_box / "out/a.txt").unlink()
    rc, det = grade(points_box, THREE)
    assert rc == 0 and det["reward"] == 0.0 and set(det["checks"]) == {"contract"}


def test_grade_tests_a_zero_or_one_reward_gives_nothing_for_a_part(points_box):
    rc, det = grade(points_box, THREE, "--reward", "binary")
    assert rc == 0 and det["reward"] == 0.0 and det["reward_mode"] == "binary"
    rc, det = grade(points_box, THREE.replace("assert 1 == 2, 'off'", "pass"), "--reward", "binary")
    assert det["reward"] == 1.0


def test_grade_tests_one_parametrized_case_failing_fails_the_whole(box):
    rc, det = grade(box, "import pytest\n@pytest.mark.parametrize('x', [1, 2, 3])\ndef test_a(x): assert x != 2\n")
    assert det["reward"] == 0.0
    assert {k: v["passed"] for k, v in det["checks"].items()} == {"contract": True, "test_a_1": True, "test_a_2": False, "test_a_3": True}
