"""node3 precheck: the format check that must pass before anything else goes on."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from node3.cli import main
from node3.pipeline import precheck as pc
from node3.pipeline.precheck import precheck
from node3.pipeline.spec_compiler import compile_spec, parse_env_requirements, plain_words
from node3.pipeline.writeback import snapshot
from node3.profiles import get_profile

SCI = get_profile("sci2env")


def codes(result, severity: str = "blocker", owner: str | None = None) -> set[str]:
    return {f.code for f in result.findings if f.severity == severity and owner in (None, f.owner)}


def test_both_examples_pass(example_dir, eyring_dir):
    for task in (example_dir, eyring_dir):
        result = precheck(task, SCI)
        assert result.passed, result.markdown()
        assert "**通过**" in result.markdown()


def test_the_check_changes_nothing(task_copy):
    task = task_copy()
    before = snapshot(task)
    precheck(task, SCI)
    assert snapshot(task) == before


def test_everything_missing_is_reported_at_once(tmp_path):
    root = tmp_path / "tasks" / "mathematical-and-physical-sciences" / "mechanics" / "empty-task"
    root.mkdir(parents=True)
    (root / "instruction.md").write_text("# 题目\n\n算一下。\n")
    result = precheck(root, SCI)
    assert not result.passed
    assert {"A36", "A21"} <= codes(result)
    text = result.markdown()
    assert "**没通过**" in text and "## 必须改（专家）" in text


def test_a_wrong_folder_or_name_is_explained_in_chinese(task_copy):
    task = task_copy()
    bad = task.parent / "My_Task"
    task.rename(bad)
    (bad / "proposal.yaml").unlink(missing_ok=True)
    result = precheck(bad, SCI)
    assert not result.passed and "任务文件夹的名字只能用小写字母" in result.markdown()
    wrong = bad.parent.parent / "not-a-field" / "good-name"
    wrong.parent.mkdir()
    bad.rename(wrong)
    result = precheck(wrong, SCI)  # Sci2Env takes any name in the path: a hint, not a refusal
    assert result.passed and "not-a-field 不在 node3 的学科表里" in result.markdown()
    assert [f.severity for f in result.findings if f.code == "A57"] == ["warning"]
    odd = wrong.parent.parent / "Not_A_Field" / "good-name"
    odd.parent.mkdir()
    wrong.rename(odd)
    assert "没有“Not_A_Field”这个学科" in precheck(odd, SCI).markdown()


def test_symbolic_links_fail_and_are_not_read_through(task_copy, tmp_path):
    task = task_copy()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret\n")
    (task / "data" / "link.txt").symlink_to(secret)
    result = precheck(task, SCI)
    assert codes(result) == {"A52"} and "data/link.txt" in result.markdown()


def test_files_too_large_for_github_fail(task_copy, monkeypatch):
    task = task_copy()
    (task / "data" / "big.bin").write_bytes(b"0" * 2048)
    monkeypatch.setattr(pc, "GITHUB_FILE_LIMIT", 2047)
    (task / "data" / "small.bin").write_bytes(b"0")
    result = precheck(task, SCI)
    assert "A53" in codes(result) and "data/big.bin" in result.markdown() and "small.bin" not in result.markdown()


def test_work_for_the_project_team_does_not_fail_the_expert(task_copy):
    task = task_copy()
    (task / "tests" / "verification.md").write_text(  # words only: no table, no script; examples lie in the folder
        "# 怎么判\n\n每个数的相对误差不超过 1%，标准答案由生成器得到。\n")
    result = precheck(task, SCI)
    assert result.passed, result.markdown()
    assert codes(result, "blocker", "engineer") == {"A39"}
    assert "## 项目组要做的" in result.markdown() and "不影响通过" in result.markdown()


def test_unreadable_files_are_findings_not_crashes(task_copy):
    task = task_copy()
    (task / "proposal.yaml").write_text("a: [1, 2\n")
    ref = next((task / "tests" / "reference").glob("*.csv"))
    ref.write_bytes("样品,参数,值\n甲,a,1\n".encode("gbk"))
    result = precheck(task, SCI)
    assert {"A51", "A20"} <= codes(result)


@pytest.mark.parametrize(("line", "pins", "apt", "unread"), [
    ("- numpy==1.26.4", {"numpy": "1.26.4"}, [], []),
    ("- scipy", {}, [], ["scipy"]),
    ("- numpy=1.26", {}, [], ["numpy=1.26"]),
    ("1. torch 2.1", {}, [], ["torch 2.1"]),
    ("- apt: git，g++、make", {}, ["git", "g++", "make"], []),
    ("- No GPU, no network access needed at run time", {}, [], []),
    ("- 不需要 GPU", {}, [], []),
    ("- None", {}, [], []),
])
def test_software_list_lines(line, pins, apt, unread):
    got = parse_env_requirements("# 环境\n\n" + line + "\n")
    assert (got[0], got[1], got[4]) == (pins, apt, unread)


def test_the_python_version_decides_the_base_image():
    assert parse_env_requirements("- Python 3.10.4\n")[2] == "python:3.10-slim"
    assert parse_env_requirements("- Base image: `python:3.12-slim`\n- Python 3.10\n")[2] == "python:3.12-slim"


def test_unknown_schema_messages_are_shown_as_they_are():
    assert plain_words("Value error, something new") == "something new"


def test_cli_exit_codes(task_copy, capsys):
    task = task_copy()
    assert main(["precheck", str(task)]) == 0
    assert capsys.readouterr().out.startswith("# 格式检查：")
    (task / "instruction.md").unlink()
    assert main(["precheck", str(task)]) == 2
    assert "缺少 instruction.md" in capsys.readouterr().out
    assert main(["precheck", str(task / "nowhere")]) == 2


def test_blockers_and_hints_carry_an_owner(task_copy):
    task = task_copy()
    (task / "data" / "download.md").write_text("big.h5 https://example.org/big.h5\n")
    cs = compile_spec(task, SCI)
    owners = {f.code: f.owner for f in cs.audit}
    assert owners["A47"] == "engineer"
    assert json.loads(json.dumps(owners))  # plain strings


def test_reports_stay_readable_for_a_task_path(tmp_path: Path):
    root = tmp_path / "tasks" / "a" / "b" / "c"
    root.mkdir(parents=True)
    assert "格式检查：c" in precheck(root, SCI).markdown()
