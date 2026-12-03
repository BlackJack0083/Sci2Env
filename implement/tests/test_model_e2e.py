"""A task given in words only (method in solution.md, criteria in verification.md, no code, no examples)
goes through when a backend can write what is missing, and ends as a ticket for the project team when
the backend cannot be reached or what it writes does not hold. The backend here is a script."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from node3.agents import AgentRequest, AgentResponse, ChatBackend, MockBackend, ModelError
from node3.cli import main
from node3.pipeline.names import ACCEPTANCE, CHECKS, EXAMPLES, MANIFEST, SOLVER
from node3.pipeline.orchestrator import RunConfig, implement, run
from node3.pipeline.precheck import precheck
from node3.pipeline.spec_compiler import SpecError, compile_spec, named_deliverables, parse_env_requirements
from node3.pipeline.writeback import markdown, snapshot
from node3.profiles import get_profile

SCI = get_profile("sci2env")
TASK = "tasks/physical-sciences/astronomy/sum-numbers"  # a classification node3's table does not have
INSTRUCTION = "# 求和\n\ndata/numbers.txt 每行一个整数。\n\n交付 answer.json：total 为总和，count 为个数。\n"
CRITERIA = "# 怎么判\n\n全部按交付数值判分。总和等于 6 得 0.6 分，个数等于 3 得 0.4 分。缺失或不是整数的项不得分，其他项照常计分。\n"
METHOD = "# 解法\n\n逐行读入整数，求和并计数。\n"
SOLVER_PY = """import json
import pathlib

xs = [int(x) for x in pathlib.Path('/root/data/numbers.txt').read_text().split()]
pathlib.Path('/root/answer.json').write_text(json.dumps({'total': sum(xs), 'count': len(xs)}))
"""
CHECKS_PY = """import json


def _value(key):
    with open('/root/answer.json') as fh:
        value = json.load(fh).get(key)
    assert isinstance(value, int) and not isinstance(value, bool), key + ' is missing or not an integer'
    return value


def test_total():
    assert _value('total') == 6, 'total is wrong'


def test_count():
    assert _value('count') == 3, 'count is wrong'


WEIGHTS = {"test_total": 0.6, "test_count": 0.4}
"""
HAND_INS = {"perfect": ({"total": 6, "count": 3}, [("total", 0.6), ("count", 0.4)]),
            "total_only": ({"total": 6}, [("total", 0.6)]),
            "count_only": ({"total": 7, "count": 3}, [("count", 0.4)]),
            "text": ({"total": "six", "count": "three"}, [])}


def examples(hand_ins=None) -> dict[str, str]:
    hand_ins = HAND_INS if hand_ins is None else hand_ins
    index = {"full_score": 1.0, "examples": [{"id": i, "note": f"example {i}", "earned": [{"item": k, "points": p} for k, p in earned]}
                                              for i, (_, earned) in hand_ins.items()]}
    return {EXAMPLES: json.dumps(index), **{f"tests/examples/node3_{i}/answer.json": json.dumps(v) for i, (v, _) in hand_ins.items()}}


def scripted(**replies) -> MockBackend:
    """A backend that writes a right solution, a right grader and right examples, unless told otherwise.
    A list is answered in order (and its last entry from then on)."""
    answers = {"environment": AgentResponse(data={"pip": {}, "apt": []}), "track_a": AgentResponse(files={SOLVER: SOLVER_PY}),
               "track_b": AgentResponse(files={CHECKS: CHECKS_PY}), "examples": AgentResponse(files=examples()), **replies}

    def in_order(queue: list):
        return lambda request: queue.pop(0) if len(queue) > 1 else queue[0]

    return MockBackend({role: in_order(list(a)) if isinstance(a, list) else a for role, a in answers.items()})


def put(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


@pytest.fixture
def words_task(tmp_path) -> Path:
    root = tmp_path / "pr" / TASK
    put(root, "instruction.md", INSTRUCTION)
    put(root, "environment/env_requirements.md", "# 环境\n\nCPU、离线运行；Python 3.11 可用。\n")
    put(root, "data/numbers.txt", "1\n2\n3\n")
    put(root, "solution/solution.md", METHOD)
    put(root, "tests/verification.md", CRITERIA)
    return root


def cfg(tmp_path, backend=None, **kw) -> RunConfig:
    return RunConfig(sandbox="docker", out_root=tmp_path / "build", backend=backend, **kw)  # docker is simulated: see conftest


def asked(backend: MockBackend) -> list[str]:
    return [r.role for r in backend.requests]


# ------------------------------------------------------------------ without a model
def test_without_a_model_the_missing_code_is_the_project_teams_job(words_task, tmp_path):
    before = snapshot(words_task)
    assert precheck(words_task, SCI).passed  # nothing only the expert can supply
    rep = implement(words_task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.gates == [] and not rep.model
    assert [t.audience for t in rep.tickets] == ["engineer"]
    assert all(f"[{code}]" in rep.tickets[0].question for code in ("A39", "A09", "A12"))
    assert "配置模型后" in rep.tickets[0].question and snapshot(words_task) == before


def test_what_nobody_said_still_goes_back_to_the_expert(words_task, tmp_path):
    (words_task / "tests/verification.md").unlink()  # no criteria: nothing to write a grader from
    backend = scripted()
    rep = run(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "NEEDS_EXPERT" and "[A36]" in rep.tickets[0].question
    assert "track_b" not in asked(backend) and "examples" not in asked(backend)
    (words_task / "solution/solution.md").unlink()  # no method either
    with pytest.raises(SpecError) as exc:
        compile_spec(words_task, SCI, scripted())
    assert {(f.code, f.owner) for f in exc.value.findings if f.severity == "blocker"} == {("A36", "expert"), ("A12", "expert"), ("A09", "engineer")}


# ------------------------------------------------------------------ with one
def test_a_task_in_words_becomes_a_package(words_task, tmp_path):
    before = snapshot(words_task)
    backend = scripted()
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "VERIFIED", [(t.title, t.question) for t in rep.tickets]
    assert asked(backend) == ["environment", "track_a", "track_b", "examples"]
    wrote = {SOLVER, CHECKS, EXAMPLES, "solution/solve.sh", ACCEPTANCE, *(f"tests/examples/node3_{i}/answer.json" for i in HAND_INS)}
    assert wrote <= set(rep.written_back) and not [f for f in rep.written_back if f.endswith(".md")]
    after = snapshot(words_task)
    assert markdown(after) == markdown(before) and {k: v for k, v in after.items() if k in before} == before
    assert (words_task / SOLVER).read_text() == SOLVER_PY and (words_task / CHECKS).read_text() == CHECKS_PY
    assert json.loads((words_task / ACCEPTANCE).read_text())["weights"] == {"test_total": 0.6, "test_count": 0.4}
    # every example got exactly the reward its writer worked out, from a grader that never saw them
    matrix = {r["id"]: r for r in rep.gate("fixture_check").evidence["matrix"]}
    assert {i: (matrix[f"node3_{i}"]["reward"], matrix[f"node3_{i}"]["ok"]) for i in HAND_INS} == {
        "perfect": (1.0, True), "total_only": (0.6, True), "count_only": (0.4, True), "text": (0.0, True)}
    assert matrix["__nop__"]["reward"] == 0.0 and matrix["__empty__"]["reward"] == 0.0
    assert rep.gate("oracle").evidence["reward"] == 1.0 and rep.gate("nop").evidence["reward"] == 0.0
    # the audit says what was written by whom, and the classification node3 does not know is only noted
    notes = {a.code: a for a in rep.audit}
    assert all(notes[c].severity == "warning" and notes[c].owner == "engineer" for c in ("A39", "A09", "A12", "A57"))
    assert "/root/answer.json" in notes["A56"].message
    report = (tmp_path / "build/runs/sum-numbers/verification_report.md").read_text()
    assert "由模型按 `tests/verification.md` 写的评分脚本判分" in report and "reward = 0.6" in report


def test_code_the_expert_wrote_is_used_and_only_the_rest_is_asked_for(words_task, tmp_path):
    put(words_task, "solution/solve.py", SOLVER_PY)  # the expert's own solution
    put(words_task, "tests/examples/fail/off-by-one.json", json.dumps({"total": 5, "count": 3}))
    backend = scripted()
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "VERIFIED", [(t.title, t.question) for t in rep.tickets]
    assert asked(backend) == ["environment", "track_b", "examples"] and not (words_task / SOLVER).exists()
    assert rep.model["wrote"] == ["track_b", "examples", "environment"]
    assert "off-by-one" in json.dumps(backend.requests[1].model_dump())  # the grader's writer sees the expert's example
    matrix = {r["id"]: r for r in rep.gate("fixture_check").evidence["matrix"]}
    theirs = matrix["fail_off_by_one"]  # the expert's wrong example: its count is right
    assert theirs["ok"] and theirs["reward"] == 0.4 and matrix["node3_total_only"]["reward"] == 0.6


def test_a_grader_the_expert_wrote_is_used_and_checked_with_examples(words_task, tmp_path):
    put(words_task, "tests/test_outputs.py", "import json\n\n\ndef test_all():\n"
                                             "    assert json.load(open('/root/answer.json')) == {'total': 6, 'count': 3}\n")
    backend = scripted()
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "VERIFIED", [(t.title, t.question) for t in rep.tickets]
    assert asked(backend) == ["environment", "track_a", "examples"] and not (words_task / CHECKS).exists()
    assert "weights" not in json.loads((words_task / ACCEPTANCE).read_text())  # the expert's script: all or nothing
    matrix = {r["id"]: r for r in rep.gate("fixture_check").evidence["matrix"]}
    assert {i: (matrix[f"node3_{i}"]["expect"], matrix[f"node3_{i}"]["reward"]) for i in HAND_INS} == {
        "perfect": ("pass", 1.0), "total_only": ("fail", 0.0), "count_only": ("fail", 0.0), "text": ("fail", 0.0)}
    assert all(matrix[f"node3_{i}"].get("want") is None for i in HAND_INS)  # pass or fail only: the points are the script's own


def test_a_second_run_asks_nobody_and_changes_nothing(words_task, tmp_path):
    assert implement(words_task, cfg(tmp_path, scripted())).verdict == "VERIFIED"
    answers = json.loads((words_task / MANIFEST).read_text())["answers"]
    assert sorted(a["role"] for a in answers.values()) == ["environment", "examples", "track_a", "track_b"]
    backend, before = scripted(track_a=AgentResponse(files={SOLVER: "raise SystemExit('never used')\n"})), snapshot(words_task)
    again = implement(words_task, cfg(tmp_path, backend))
    assert again.verdict == "VERIFIED" and again.written_back == [] and backend.requests == []
    assert snapshot(words_task) == before
    # a changed method is another request: the model is asked for the solution, and only for that
    put(words_task, "solution/solution.md", METHOD + "\n先去掉空行。\n")
    backend = scripted()
    assert implement(words_task, cfg(tmp_path, backend)).verdict == "VERIFIED" and asked(backend) == ["track_a"]


def test_a_hand_edited_file_is_not_silently_replaced(words_task, tmp_path):
    assert implement(words_task, cfg(tmp_path, scripted())).verdict == "VERIFIED"
    put(words_task, CHECKS, CHECKS_PY + "# reviewed and changed by hand\n")
    backend = scripted()
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "NEEDS_ENGINEER" and CHECKS in rep.tickets[0].question and backend.requests == []
    assert (words_task / CHECKS).read_text().endswith("by hand\n")


# ------------------------------------------------------------------ when what the model wrote does not hold
def test_a_solution_that_misses_is_written_again_with_what_failed(words_task, tmp_path):
    wrong = SOLVER_PY.replace("'count': len(xs)", "'count': len(xs) + 1")
    backend = scripted(track_a=[AgentResponse(files={SOLVER: wrong}), AgentResponse(files={SOLVER: SOLVER_PY})])
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "VERIFIED", [(t.title, t.question) for t in rep.tickets]
    assert asked(backend) == ["environment", "track_a", "track_b", "examples", "track_a"]
    second = backend.requests[-1]
    assert "len(xs) + 1" in second.context["your last answer"] and "test_count" in second.context["what is wrong with it"]
    shown = json.dumps(second.model_dump(), ensure_ascii=False)
    assert "0.4 分" not in shown and "个数等于 3" not in shown and "node3_checks" not in shown  # no criteria, no grader
    assert [s.detail for s in rep.stages if s.stage == "Regenerate"] == [f"round 1: track_a asked again; changed: {SOLVER}"]
    assert (words_task / SOLVER).read_text() == SOLVER_PY
    # the next run finds the corrected file under the first request and asks nobody
    backend = scripted()
    assert implement(words_task, cfg(tmp_path, backend)).written_back == [] and backend.requests == []


def test_a_solution_that_crashes_is_shown_its_own_output(words_task, tmp_path):
    crash = "raise SystemExit('cannot open the input')\n"
    backend = scripted(track_a=[AgentResponse(files={SOLVER: crash}), AgentResponse(files={SOLVER: SOLVER_PY})])
    assert implement(words_task, cfg(tmp_path, backend)).verdict == "VERIFIED"
    assert "cannot open the input" in backend.requests[-1].context["what is wrong with it"]


def test_grader_and_examples_that_differ_are_both_asked_again(words_task, tmp_path):
    loose = CHECKS_PY.replace("== 6, 'total is wrong'", ">= 6, 'total is wrong'")  # 7 passes as a total
    backend = scripted(track_b=[AgentResponse(files={CHECKS: loose}), AgentResponse(files={CHECKS: CHECKS_PY})])
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "VERIFIED", [(t.title, t.question) for t in rep.tickets]
    assert sorted(asked(backend)[4:]) == ["examples", "track_b"]  # each re-reads the criteria; neither sees the other's file
    to_grader, to_examples = (next(r for r in backend.requests[4:] if r.role == role) for role in ("track_b", "examples"))
    assert "node3_count_only" in to_grader.context["what is wrong with it"] and "reward 0.4" in to_grader.context["what is wrong with it"]
    assert "example count_only" in to_examples.context["what is wrong with it"]
    assert "def test_" not in json.dumps(to_examples.model_dump()) and (words_task / CHECKS).read_text() == CHECKS_PY


def test_what_stays_wrong_is_the_project_teams_to_look_at_not_the_experts(words_task, tmp_path):
    before = snapshot(words_task)
    wrong = [AgentResponse(files={SOLVER: SOLVER_PY.replace("sum(xs)", f"sum(xs) + {n}")}) for n in (1, 2, 3)]
    backend = scripted(track_a=wrong)
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "NEEDS_ENGINEER" and snapshot(words_task) == before
    assert asked(backend).count("track_a") == 3  # the first answer and two more
    assert [t.audience for t in rep.tickets] == ["engineer"] and "参考解和评分脚本是模型写的" in rep.tickets[0].question
    assert rep.gate("oracle").failure_class == "engineering" and rep.gate("oracle").evidence["failed"] == ["test_total"]
    assert rep.model["wrote"] == ["track_a", "track_b", "examples", "environment"]


def test_the_same_wrong_answer_again_ends_the_asking(words_task, tmp_path):
    wrong = SOLVER_PY.replace("sum(xs)", "sum(xs) + 1")
    backend = scripted(track_a=AgentResponse(files={SOLVER: wrong}))
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "NEEDS_ENGINEER" and asked(backend).count("track_a") == 2  # nothing new to gate
    assert [s.detail for s in rep.stages if s.stage == "Regenerate"] == ["round 1: track_a asked again; changed: nothing"]


def test_a_grader_no_example_agrees_with_is_not_blamed_on_the_expert(words_task, tmp_path):
    loose = CHECKS_PY.replace("== 6, 'total is wrong'", ">= 6, 'total is wrong'")
    rep = implement(words_task, cfg(tmp_path, scripted(track_b=AgentResponse(files={CHECKS: loose})), max_regenerations=1))
    assert rep.verdict == "NEEDS_ENGINEER" and [t.audience for t in rep.tickets] == ["engineer"]
    assert "node3_count_only" in rep.tickets[0].question and rep.gate("fixture_check").failure_class == "engineering"


def test_a_reply_node3_cannot_use_twice_is_a_ticket(words_task, tmp_path):
    backend = scripted(track_b=AgentResponse(files={CHECKS: "def test_total(:\n"}))
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.gates == []
    assert rep.tickets[0].title == "模型写的内容不能用" and "not valid Python" in rep.tickets[0].question
    assert asked(backend).count("track_b") == 2


def test_a_model_service_that_fails_is_a_ticket_and_the_key_stays_out_of_the_reports(words_task, tmp_path):
    key = "made-up-key-9f8e7d6c5b4a"
    before = snapshot(words_task)
    backend = ChatBackend("some-model", "https://gateway.example/v1", key, sleep=lambda s: None, log=tmp_path / "calls.jsonl",
                          transport=lambda url, headers, body, timeout: (401, f"invalid api key {key}"))
    rep = implement(words_task, cfg(tmp_path, backend))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.gates == [] and snapshot(words_task) == before
    assert rep.tickets[0].title == "模型服务调用失败" and "HTTP 401" in rep.tickets[0].question
    assert rep.model["name"] == "some-model" and rep.model["calls"] == 1
    for path in [*(tmp_path / "build").rglob("*"), tmp_path / "calls.jsonl"]:
        if path.is_file():
            text = path.read_text(errors="replace")
            assert key not in text and "gateway.example" not in text.replace(str(tmp_path), ""), path


def test_the_cli_takes_the_model_from_the_environment(words_task, tmp_path, monkeypatch, capsys):
    made = {}

    def from_env(cls, env=None, **kwargs):
        made.update(kwargs)
        return scripted()

    monkeypatch.setattr(ChatBackend, "from_env", classmethod(from_env))
    assert main(["implement", str(words_task), "--sandbox", "docker", "-o", str(tmp_path / "build")]) == 0
    assert made["log"] == tmp_path / "build" / "runs" / "sum-numbers" / "model_calls.jsonl"
    assert "written back" in capsys.readouterr().out
    monkeypatch.setattr(ChatBackend, "from_env", classmethod(lambda cls, env=None, **kw: (_ for _ in ()).throw(ModelError("not an http(s) address"))))
    with pytest.raises(SystemExit, match="not an http"):
        main(["implement", str(words_task), "--sandbox", "docker", "-o", str(tmp_path / "build")])


def test_with_a_zero_or_one_reward_a_partly_right_example_is_expected_to_get_zero(words_task, tmp_path):
    known = tmp_path / "tb" / "tasks/mathematical-and-physical-sciences/mechanics/sum-numbers"
    shutil.copytree(words_task, known)
    put(known, "instruction.md", INSTRUCTION.replace("data/numbers.txt", "`/root/data/numbers.txt`").replace("answer.json", "/root/answer.json"))
    put(known, "proposal.yaml", "subfield: arithmetic\ntags: [sums]\nkeywords: [sums]\ndescription: Add numbers.\n"
                                "difficulty: easy to get wrong\nscientific_question: What is the total?\n"
                                "expert_time_estimate_hours: 1\nrelevant_experience: sums\n"
                                "conflicts_of_interest: None\nauthors:\n  - {name: A, email: a@example.org, "
                                "organization: O, profile: https://example.org/a}\n")
    rep = run(known, RunConfig(profile="tbsci", sandbox="host", out_root=tmp_path / "build", backend=scripted()))
    assert rep.gate("fixture_check").status == "PASS" and rep.gate("oracle").status == "PASS", [(t.title, t.question) for t in rep.tickets]
    matrix = {r["id"]: r for r in rep.gate("fixture_check").evidence["matrix"]}
    assert {i: (matrix[f"node3_{i}"]["want"], matrix[f"node3_{i}"]["reward"]) for i in HAND_INS} == {
        "perfect": (1.0, 1.0), "total_only": (0.0, 0.0), "count_only": (0.0, 0.0), "text": (0.0, 0.0)}


def test_a_model_name_without_an_address_is_said_so(words_task, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SCI2ENV_MODEL", "some-model")
    assert main(["implement", str(words_task), "--sandbox", "docker", "-o", str(tmp_path / "build")]) == 1
    assert "SCI2ENV_MODEL_URL is not: no model is used" in capsys.readouterr().err
    assert json.loads((tmp_path / "build/runs/sum-numbers/run.json").read_text())["verdict"] == "NEEDS_ENGINEER"


# ------------------------------------------------------------------ the pieces of the intake that changed
def test_a_file_named_without_a_folder_is_collected_from_the_working_directory():
    assert named_deliverables(INSTRUCTION, {"numbers.txt"}) == ["answer.json"]
    assert named_deliverables("先看 notes.txt。\n把结果保存为result.csv。", set()) == ["result.csv"]  # the line about handing in
    assert named_deliverables("读取 table.csv，然后生成图表。", {"table.csv"}) == []  # an input is no hand-in
    assert named_deliverables("详见 https://example.org/spec.json 。请写出总和。", set()) == []
    assert named_deliverables("把结果写入 /root/results/answer.json。", set()) == []  # a full path is read elsewhere


def test_software_named_in_a_sentence(words_task):
    text = "# 环境\n\nCPU、离线运行；Python 3.12、NumPy 和 SciPy 可用。输入只读。\n"
    assert parse_env_requirements(text)[2] == "python:3.12-slim"
    assert parse_env_requirements("Python 3.10 或 Python 3.12 都可以。")[2] is None  # two versions: nobody chose
    put(words_task, "environment/env_requirements.md", text)
    backend = scripted(environment=AgentResponse(data={"pip": {"numpy": "1.26.4", "scipy": "1.13.1"}, "apt": []}))
    cs = compile_spec(words_task, SCI, backend)
    assert cs.ir.environment.base_image == "python:3.12-slim" and cs.ir.environment.pip == {"numpy": "1.26.4", "scipy": "1.13.1"}
    assert cs.ir.environment.verifier.pip == {"numpy": "1.26.4", "scipy": "1.13.1"}
    note = next(a for a in cs.audit if a.code == "A33")
    assert note.owner == "engineer" and "numpy==1.26.4" in note.message
    assert backend.requests[0].role == "environment" and list(backend.requests[0].context.values()) == [text]
    invented = scripted(environment=AgentResponse(data={"pip": {"numpy": "1.26.4", "pandas": "2.2.2"}, "apt": []}))
    rep = run(words_task, RunConfig(sandbox="docker", out_root=words_task.parents[4] / "b", backend=invented))
    assert rep.verdict == "NEEDS_ENGINEER" and "pandas" in rep.tickets[0].question and rep.tickets[0].title == "模型写的内容不能用"


def test_the_requests_of_a_task_in_words(words_task):
    backend = scripted()
    implement_cfg = RunConfig(sandbox="dry-run", out_root=words_task.parents[4] / "b", backend=backend)
    run(words_task, implement_cfg)
    by_role = {r.role: json.dumps(r.model_dump(), ensure_ascii=False) for r in backend.requests}
    assert "逐行读入整数" in by_role["track_a"] and "/root/data/numbers.txt" in by_role["track_a"] and "/root/answer.json" in by_role["track_a"]
    assert "0.6 分" not in by_role["track_a"] and "怎么判" not in by_role["track_a"]
    for role in ("track_b", "examples"):
        assert "0.6 分" in by_role[role] and "逐行读入整数" not in by_role[role] and "/root/answer.json" in by_role[role]
    assert isinstance(backend.requests[0], AgentRequest)
