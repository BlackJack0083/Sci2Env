"""What a model's reply has to look like before node3 uses it, how node3 asks again, and what each
track is told when the gates find fault with its file."""

from __future__ import annotations

import hashlib
import json

import pytest

from node3.agents import AgentRequest, AgentResponse, MockBackend
from node3.pipeline.generate import (GenerationError, ask, check_environment, check_examples, check_grader, check_solver,
                                     feedback, normal_examples, quoted_results, read_examples, read_weights, recall,
                                     request_key)
from node3.pipeline.names import CHECKS, EXAMPLES, MANIFEST, SOLVER
from node3.schemas import GateReport, GateResult, TaskSpecIR

GRADER = '''import json


def _answer():
    with open("/root/answer.json") as fh:
        return json.load(fh)


def test_total():
    assert _answer()["total"] == 6


def test_count():
    assert _answer()["count"] == 3


WEIGHTS = {"test_total": 0.6, "test_count": 0.4}
'''


@pytest.fixture
def words_ir(ir_data) -> TaskSpecIR:
    """A task whose solution, grader and examples a model writes."""
    ir_data["deliverables"]["artifacts"] = [{"path": "/root/answer.json", "format": "file"}]
    ir_data["deliverables"]["instruction_md"] = "读取 data/numbers.txt，交付 answer.json：total 和 count。"
    ir_data["environment"]["data"] = [d for d in ir_data["environment"]["data"] if d["visibility"] == "agent"]
    ir_data["acceptance"] = {"mode": "script", "script": {"kind": "pytest", "files": [CHECKS], "generated": True},
                             "examples_generated": True, "verification_md": "总和等于 6 得 0.6 分，个数等于 3 得 0.4 分。"}
    ir_data["reference_solution"] = {"method_md": "逐行相加。复算得到总和 6.0000 与均值 2.71828。", "generated": True,
                                     "entrypoint": "node3_solve.py"}
    return TaskSpecIR.model_validate(ir_data)


# ------------------------------------------------------------------ the grader
def test_the_points_of_a_grader_are_read_as_text():
    assert read_weights(GRADER) == {"test_total": 0.6, "test_count": 0.4}
    assert check_grader(AgentResponse(files={CHECKS: GRADER})) == []


@pytest.mark.parametrize("change, said", [
    (lambda s: s.replace("WEIGHTS = ", "POINTS = "), "assigned exactly once"),
    (lambda s: s + "WEIGHTS = {}\n", "assigned exactly once"),
    (lambda s: s.replace('{"test_total": 0.6, "test_count": 0.4}', "dict(test_total=0.6, test_count=0.4)"), "literal dict"),
    (lambda s: s.replace('"test_count": 0.4', '"test_number": 0.4'), "one entry per test function"),
    (lambda s: s.replace('"test_count": 0.4}', '"test_count": 0.4, "test_more": 0.1}'), "one entry per test function"),
    (lambda s: s.replace("0.4}", "0.3}"), "add up to 1"),
    (lambda s: s.replace("0.6", "0.9999").replace("0.4}", "0.0001}"), "at least 0.001"),
    (lambda s: s.replace("def test_total", "@pytest.mark.skip\ndef test_total"), "no decorators"),
    (lambda s: s + "\n\nclass TestMore:\n    pass\n", "no test classes"),
    (lambda s: s.replace("def test_count():", "def test_count(:"), "not valid Python"),
    (lambda s: s.replace("test_total", "test_总和"), "letters, digits and underscores"),
])
def test_a_grader_that_does_not_keep_the_form_is_sent_back(change, said):
    problems = check_grader(AgentResponse(files={CHECKS: change(GRADER)}))
    assert len(problems) == 1 and said in problems[0], problems


def test_a_grader_reply_holds_exactly_the_grader():
    assert "exactly one file" in check_grader(AgentResponse(files={"tests/test_x.py": GRADER}))[0]
    assert "exactly one file" in check_grader(AgentResponse())[0]
    assert "never sees a solution" in check_grader(AgentResponse(files={CHECKS: GRADER + "\n# see /solution/solve.py\n"}))[0]


# ------------------------------------------------------------------ the solution
def test_numbers_the_method_quotes_as_results(words_ir):
    assert quoted_results("周期约 2.72830 日，零点差 +0.23361 mag，在 [0.125, 2] 上扫描，共 138 次", "频率范围 [0.125, 2]") == ["2.72830", "0.23361"]
    assert quoted_results("取 f0 = 0.36651 开始", "题面给出 f0 = 0.36651") == []  # given to the solver: no result
    check = check_solver(words_ir)
    good = "import json\nxs = [1, 2, 3]\njson.dump({'total': sum(xs), 'count': len(xs)}, open('/root/answer.json', 'w'))\n"
    assert check(AgentResponse(files={SOLVER: good})) == []
    assert "exactly one file" in check(AgentResponse(files={"solution/solve.py": good}))[0]
    assert "not valid Python" in check(AgentResponse(files={SOLVER: "def f(:\n"}))[0]
    assert "compute it from the inputs" in check(AgentResponse(files={SOLVER: good + "MEAN = 2.71828\n"}))[0]
    assert check(AgentResponse(files={SOLVER: good + "# the expert got 2.71828\n"})) == []  # a comment is fine
    assert "a solver has neither" in check(AgentResponse(files={SOLVER: good + "open('/tests/reference/x')\n"}))[0]


# ------------------------------------------------------------------ the examples
def index(*rows, full=1.0) -> str:
    return json.dumps({"full_score": full, "examples": [{"id": i, "note": n, "earned": [{"item": k, "points": p} for k, p in e]}
                                                         for i, n, e in rows]})


ROWS = (("perfect", "all right", [("total", 0.6), ("count", 0.4)]), ("total_only", "count missing", [("total", 0.6)]),
        ("garbage", "text", []))


def files(*rows, **kw) -> dict[str, str]:
    return {EXAMPLES: index(*rows, **kw), **{f"tests/examples/node3_{i}/answer.json": "{}" for i, _, _ in rows}}


def test_what_an_example_earns_is_added_up_by_node3(words_ir):
    assert [(e["id"], e["reward"]) for e in read_examples(index(*ROWS))] == [("perfect", 1.0), ("total_only", 0.6), ("garbage", 0.0)]
    ten = index(("a", "", [("x", 6), ("y", 4)]), ("b", "", [("y", 4)]), full=10)  # points as the criteria give them
    assert [e["reward"] for e in read_examples(ten)] == [1.0, 0.4]
    kept = json.loads(normal_examples(index(*ROWS)))
    assert kept["format"] == "node3-examples/v1" and [e["reward"] for e in kept["examples"]] == [1.0, 0.6, 0.0]
    assert read_examples(normal_examples(index(*ROWS))) == read_examples(index(*ROWS))  # what node3 keeps reads the same
    assert check_examples(words_ir)(AgentResponse(files=files(*ROWS))) == []


@pytest.mark.parametrize("reply, said", [
    ({}, "holds no tests/node3_examples.json"),
    ({EXAMPLES: "{not json"}, "does not have the form"),
    ({EXAMPLES: json.dumps({"examples": []})}, "does not have the form"),
    (files(*ROWS, full=0), "positive total"),
    (files(*ROWS[:2]), "at least three"),
    (files(ROWS[0], ROWS[0], ROWS[2]), "must be unique"),
    (files(("Perfect One", "", [("total", 1.0)]), *ROWS[1:]), "lower-case letters"),
    ({k: v for k, v in files(*ROWS).items() if "garbage" not in k or k == EXAMPLES}, "needs its files"),
    ({**files(*ROWS), "tests/examples/node3_extra/answer.json": "{}"}, "needs its files"),
    ({**files(*ROWS), "tests/examples/node3_perfect/notes.txt": "x"}, "named like the hand-in"),
    (files(("perfect", "", [("total", 0.6), ("count", 0.6)]), *ROWS[1:]), "more than full_score"),
    (files(("perfect", "", [("total", 0.6), ("count", 0.4)]), ("a", "", [("total", 1.0)]), ("b", "", [("x", 1)])), "partly or wholly wrong"),
])
def test_examples_that_do_not_keep_the_form_are_sent_back(words_ir, reply, said):
    problems = check_examples(words_ir)(AgentResponse(files=reply))
    assert any(said in p for p in problems), problems


# ------------------------------------------------------------------ the environment
def test_only_software_the_text_names_is_installed():
    check = check_environment("CPU、离线运行；Python 3.12、NumPy 和 SciPy 可用，另需 scikit-learn。")
    assert check(AgentResponse(data={"pip": {"numpy": "1.26.4", "scipy": "1.13.1", "scikit_learn": "1.5.0"}, "apt": []})) == []
    assert "not named in the text" in check(AgentResponse(data={"pip": {"numpy": "1.26.4", "pandas": "2.2.2"}}))[0]
    assert "not an exact version" in check(AgentResponse(data={"pip": {"numpy": ">=1.26"}}))[0]
    assert "not an exact version" in check(AgentResponse(data={"pip": {"numpy": "latest"}}))[0]
    assert "not named in the text" in check(AgentResponse(data={"pip": {}, "apt": ["gfortran"]}))[0]
    assert "DATA block" in check(AgentResponse(data={"pip": ["numpy"]}))[0]
    assert check(AgentResponse(data={})) == []  # nothing to install is an answer


# ------------------------------------------------------------------ asking
REQUEST = AgentRequest(role="track_b", task="Write the grader.", context={"criteria": "total 0.6, count 0.4"}, allowed_outputs=[CHECKS])


def test_a_reply_that_fails_its_check_is_sent_back_once_with_the_reasons():
    replies = iter([AgentResponse(files={CHECKS: GRADER.replace("0.4}", "0.3}")}), AgentResponse(files={CHECKS: GRADER})])
    backend, answers = MockBackend({"track_b": lambda request: next(replies)}), {}
    assert ask(backend, REQUEST, check_grader, answers).files == {CHECKS: GRADER}
    first, second = backend.requests
    assert first == REQUEST and second.context["criteria"] == REQUEST.context["criteria"]
    assert "0.3}" in second.context["your last answer"] and "<<<FILE tests/node3_checks.py>>>" in second.context["your last answer"]
    assert "add up to 1" in second.context["what is wrong with it"] and "second attempt" in second.task
    assert answers == {request_key(REQUEST): {"role": "track_b", "files": [CHECKS], "data": {}}}  # under the first request


def test_two_unusable_replies_are_a_generation_error():
    backend = MockBackend({"track_b": AgentResponse(files={CHECKS: "def test_x(:\n"})})
    with pytest.raises(GenerationError) as exc:
        ask(backend, REQUEST, check_grader, {})
    assert exc.value.role == "track_b" and "not valid Python" in exc.value.problems[0] and len(backend.requests) == 2


def test_a_file_outside_the_request_is_a_reason_to_ask_again():
    replies = iter([AgentResponse(files={"solution/solve.py": "x = 1\n"}), AgentResponse(files={CHECKS: GRADER})])
    backend = MockBackend({"track_b": lambda request: next(replies)})
    assert ask(backend, REQUEST, check_grader, {}).files == {CHECKS: GRADER}
    assert "outside" in backend.requests[1].context["what is wrong with it"]


def test_an_answer_a_verified_run_left_in_the_task_directory_is_used_again(tmp_path):
    def leave(text: str) -> None:
        (tmp_path / "tests").mkdir(exist_ok=True)
        (tmp_path / CHECKS).write_text(GRADER)
        manifest = {"generated": {CHECKS: hashlib.sha256(text.encode()).hexdigest()},
                    "answers": {request_key(REQUEST): {"role": "track_b", "files": [CHECKS], "data": {}}}}
        (tmp_path / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / MANIFEST).write_text(json.dumps(manifest))

    backend, answers = MockBackend({"track_b": AgentResponse(files={CHECKS: GRADER})}), {}
    assert recall(tmp_path, REQUEST) is None  # nothing there yet
    leave(GRADER)
    assert ask(backend, REQUEST, check_grader, answers, tmp_path).files == {CHECKS: GRADER}
    assert backend.requests == [] and request_key(REQUEST) in answers  # no model was asked
    other = REQUEST.model_copy(update={"context": {"criteria": "total 0.5, count 0.5"}})
    assert recall(tmp_path, other) is None  # the materials changed: another request
    leave(GRADER + "# edited by hand since\n")
    assert recall(tmp_path, REQUEST) is None  # no longer the file node3 wrote
    ask(backend, REQUEST, check_grader, answers, tmp_path)
    assert len(backend.requests) == 1


# ------------------------------------------------------------------ what the gates say, per track
def gate(name: str, status: str = "PASS", **evidence) -> GateResult:
    return GateResult(gate=name, status=status, mode="docker", summary=evidence.pop("summary", ""), evidence=evidence,
                      failure_class="engineering" if status == "FAIL" else None)


def report(*gates: GateResult) -> GateReport:
    return GateReport(task="t", profile="sci2env", sandbox="docker", verdict="NEEDS_ENGINEER", gates=list(gates))


def test_nothing_to_tell_when_every_gate_passed(words_ir):
    assert feedback(report(*(gate(n) for n in ("static_check", "fixture_check", "oracle", "nop", "determinism", "verifier_output"))), words_ir) == {}


def test_the_solution_writer_learns_which_checks_failed_and_no_value(words_ir):
    oracle = gate("oracle", "FAIL", agent_rc=0, reward=0.6, failed=["test_count"], verifier_log_tail="expected 3, got 4",
                  margins={})
    notes = feedback(report(oracle, gate("determinism", "FAIL", summary="x")), words_ir)
    assert set(notes) == {"track_a"}
    said = "\n".join(notes["track_a"])
    assert "test_count" in said and "1 acceptance check(s)" in said and "two runs" in said
    assert "expected 3" not in said and "0.6" not in said  # neither the grader's output nor the reward
    crash = gate("oracle", "FAIL", agent_rc=1, agent_log_tail="Traceback ...\nKeyError: 'site'")
    assert "KeyError: 'site'" in feedback(report(crash), words_ir)["track_a"][0]


def test_grader_and_examples_are_each_told_of_a_reward_that_differs(words_ir):
    row = {"id": "node3_total_only", "ok": False, "expect": "fail", "want": 0.6, "reward": 0.0, "failed": ["test_count", "test_total"],
           "about": "count missing", "note": "reward 0.0 is below the required 0.599999"}
    fine = {"id": "node3_perfect", "ok": True, "expect": "pass", "want": 1.0, "reward": 1.0, "failed": []}
    notes = feedback(report(gate("fixture_check", "FAIL", matrix=[row, fine], grader_repeat_identical=True)), words_ir)
    assert set(notes) == {"track_b", "examples"} and len(notes["track_b"]) == len(notes["examples"]) == 1
    assert "node3_total_only" in notes["track_b"][0] and "reward 0.6" in notes["track_b"][0] and "test_count, test_total" in notes["track_b"][0]
    assert "example total_only" in notes["examples"][0] and "gave reward 0.0" in notes["examples"][0]
    assert "test_count" not in notes["examples"][0]  # the example writer never sees the grader, nor its test names


def test_a_file_the_expert_wrote_is_nobodys_to_rewrite(words_ir):
    theirs = words_ir.model_copy(deep=True)
    theirs.reference_solution.generated = False
    theirs.acceptance.script.generated = False
    theirs.acceptance.examples_generated = False
    failed = report(gate("oracle", "FAIL", agent_rc=1, agent_log_tail="boom"),
                    gate("fixture_check", "FAIL", matrix=[{"id": "fail_x", "ok": False, "expect": "fail", "reward": 1.0, "failed": []}]))
    assert feedback(failed, theirs) == {}
    theirs.acceptance.script.generated = True  # the grader is a model's, the solution the expert's
    low = report(gate("oracle", "FAIL", agent_rc=0, reward=0.6, failed=["test_count"]))
    assert list(feedback(low, theirs)) == ["track_b"] and "the expert's own reference solution got reward 0.6" in feedback(low, theirs)["track_b"][0]
