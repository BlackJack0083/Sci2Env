"""End to end (host sandbox): expert task directory -> package -> G1..G7 -> report, failure routing,
and ``node3 implement`` (Sci2Env Node 3): write-back into the task directory with frozen Markdown."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from node3.cli import main
from node3.gates.static_check import run_static_check
from node3.pipeline.orchestrator import RunConfig, implement, run
from node3.pipeline.names import FIXED, MANIFEST
from node3.pipeline.writeback import WriteBackRefused, markdown, snapshot, write_back
from node3.profiles import REQUIRED_FILES

SCI_PKG = "tasks/mathematical-and-physical-sciences/mechanics/ringdown-modal-inversion"
ALL_PASS = {"static_check": "PASS", "fixture_check": "PASS", "build": "SKIPPED", "oracle": "PASS",
            "nop": "PASS", "determinism": "PASS", "verifier_output": "PASS"}


def report_of(out_root: Path, slug: str = "ringdown-modal-inversion") -> Path:
    return out_root / "runs" / slug / "verification_report.md"


@pytest.mark.parametrize("profile", ["sci2env", "tbsci"])
def test_example_passes_every_gate(example_dir, tmp_path, profile):
    rep = run(example_dir, RunConfig(profile=profile, sandbox="host", out_root=tmp_path))
    statuses = {g.gate: g.status for g in rep.gates}
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX", statuses
    assert statuses == ALL_PASS
    assert rep.gate("build").mode == "dry-run" and rep.gate("build").commands
    assert all(g.duration_s > 0 for g in rep.gates if g.status != "SKIPPED")
    matrix = rep.gate("fixture_check").evidence["matrix"]
    assert len(matrix) == 9 and all(r["ok"] for r in matrix)
    pkg = tmp_path / (SCI_PKG if profile == "sci2env" else "tasks/physical-sciences/physics/ringdown-modal-inversion")
    assert rep.package_dir == str(pkg)
    report = report_of(tmp_path).read_text()
    for section in ("## 1. 结论", "## 2. 这道题考什么", "## 3. 怎么判分", "## 4. 证据", "## 5. 需要您决定的问题", "## 6. 工程附录"):
        assert section in report
    assert "不能证明隔离有效" in report  # host results are never presented as isolation-verified
    assert json.loads((tmp_path / "runs/ringdown-modal-inversion/gate_report.json").read_text())["verdict"] == rep.verdict
    assert (tmp_path / "runs" / "ringdown-modal-inversion" / "run.json").is_file()
    assert not (pkg / "authoring" / "evidence" / "verification_report.md").exists()  # reports stay outside


def test_sci2env_package_is_the_task_directory_plus_runtime_files(example_dir, tmp_path):
    run(example_dir, RunConfig(sandbox="host", out_root=tmp_path))
    pkg = tmp_path / SCI_PKG
    src, out = snapshot(example_dir), snapshot(pkg)
    assert {k: v for k, v in out.items() if k in src} == src  # every expert file, byte for byte
    added = sorted(set(out) - set(src))
    assert not [f for f in added if f.lower().endswith(".md")]
    assert set(REQUIRED_FILES) - {"instruction.md"} <= set(added)
    assert "environment/data/index.csv" in added and "tests/node3_acceptance.json" in added


def test_too_tight_tolerance_routes_to_the_expert(submission_copy, tmp_path):
    p = submission_copy / "tests" / "verification.md"
    p.write_text(p.read_text().replace("| rel 0.006 |", "| rel 0.0001 |"))
    rep = run(submission_copy, RunConfig(sandbox="host", out_root=tmp_path))
    assert rep.verdict == "NEEDS_EXPERT"
    assert rep.gate("oracle").status == "FAIL" and rep.gate("oracle").failure_class == "science"
    assert rep.gate("fixture_check").status == "FAIL"  # the expert positive is rejected too
    ticket = next(t for t in rep.tickets if t.title == "参考解没有通过验收")
    assert any(re.search(r"f0_accuracy .*误差是容差的 [\d.]+×", e) for e in ticket.evidence)


def test_too_loose_tolerance_lets_a_negative_escape(submission_copy, tmp_path):
    p = submission_copy / "tests" / "verification.md"
    p.write_text(p.read_text().replace("| rel 0.006 |", "| rel 0.5 |"))
    rep = run(submission_copy, RunConfig(sandbox="host", out_root=tmp_path))
    assert rep.verdict == "NEEDS_EXPERT"
    bad = {r["id"] for r in rep.gate("fixture_check").evidence["matrix"] if not r["ok"]}
    assert {"fd_as_f0"} <= bad


def test_crashing_reference_solution_routes_to_the_engineer(submission_copy, tmp_path):
    p = submission_copy / "solution" / "solve.py"
    p.write_text("import sys\nsys.exit('boom')\n" + p.read_text())
    rep = run(submission_copy, RunConfig(sandbox="host", out_root=tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER"
    assert rep.gate("oracle").failure_class == "engineering"
    assert rep.repairs == [] and not rep.model  # the expert's own code: nobody is asked to rewrite it
    assert [t.audience for t in rep.tickets] == ["engineer"] and "boom" in rep.tickets[0].question


def test_ambiguous_submission_stops_at_the_compiler(submission_copy, tmp_path):
    (submission_copy / "tests" / "verification.md").unlink()
    rep = run(submission_copy, RunConfig(sandbox="host", out_root=tmp_path))
    assert rep.verdict == "NEEDS_EXPERT" and rep.gates == []
    assert report_of(tmp_path, submission_copy.name).is_file()


def test_cli_exit_codes(example_dir, tmp_path, capsys):
    assert main(["run", str(example_dir), "--sandbox", "host", "-o", str(tmp_path)]) == 0
    pkg = tmp_path / SCI_PKG
    assert main(["check", str(pkg)]) == 0
    assert "0 failure(s)" in capsys.readouterr().out
    (pkg / "tests" / "Dockerfile").write_text((pkg / "tests" / "Dockerfile").read_text().replace("pytest==8.4.1", "pytest"))
    assert main(["check", str(pkg)]) == 1
    assert main(["gates", str(pkg), "--sandbox", "dry-run", "-o", str(tmp_path)]) == 0  # G1 repairs the pin
    assert "rule:pytest-version" in report_of(tmp_path).read_text()


def test_dry_run_records_a_plan_and_stays_pending(example_dir, tmp_path):
    rep = run(example_dir, RunConfig(sandbox="dry-run", out_root=tmp_path))
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX"
    assert all(g.status == "SKIPPED" and g.mode == "dry-run" for g in rep.gates if g.gate != "static_check")
    assert any("docker exec" in c for c in rep.gate("oracle").commands)


def test_site_config_never_lands_in_the_reports(example_dir, tmp_path):
    mirror = "http://mirror.example.internal/pypi/simple/"
    cfg = RunConfig(sandbox="dry-run", out_root=tmp_path, build_args={"PIP_INDEX_URL": mirror},
                    run_env={"PIP_INDEX_URL": mirror})
    rep = run(example_dir, cfg)
    assert any(mirror in c for c in rep.gate("build").commands)  # used for the run itself
    ev = tmp_path / "runs" / "ringdown-modal-inversion"
    for name in ("verification_report.md", "gate_report.json"):
        assert mirror not in (ev / name).read_text()
    assert "PIP_INDEX_URL=${PIP_INDEX_URL}" in (ev / "gate_report.json").read_text()
    assert not [f for f in (tmp_path / SCI_PKG).rglob("*") if f.is_file() and mirror in f.read_text(errors="ignore")]


@pytest.mark.parametrize("profile", ["sci2env", "tbsci"])
def test_chinese_submission_passes_every_gate(submission_copy, tmp_path, profile):
    """Experts write in Chinese: the zh path (audits, grading, untouched instruction) must hold end to end."""
    zh = (Path(__file__).parent / "data" / "instruction_zh.md").read_text(encoding="utf-8")
    (submission_copy / "instruction.md").write_text(zh, encoding="utf-8")
    rep = run(submission_copy, RunConfig(profile=profile, sandbox="host", out_root=tmp_path))
    statuses = {g.gate: g.status for g in rep.gates}
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX", (statuses, [t.title for t in rep.tickets])
    pkg = Path(rep.package_dir)
    instr = (pkg / "instruction.md").read_text(encoding="utf-8")
    if profile == "sci2env":
        assert instr == zh  # approved Markdown is never touched
        assert not (pkg / "README.md").exists()
    else:
        assert "无阻尼固有频率" in instr
        tail = instr.rstrip("\n").rsplit("\n\n", 1)[-1]
        assert tail.startswith("You have 28800 seconds"), tail  # TB-Science CI requires the English sentence
        assert "## Difficulty" in (pkg / "README.md").read_text(encoding="utf-8")


def test_second_example_without_proposal_yaml_passes_every_gate(eyring_dir, tmp_path):
    """Written in Chinese for another field, after the pipeline, as a Sci2Env PR would carry it (no
    proposal.yaml): the intake must take it as is, and the exclusive negative must be caught by its
    one check only."""
    rep = run(eyring_dir, RunConfig(sandbox="host", out_root=tmp_path))
    statuses = {g.gate: g.status for g in rep.gates}
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX", (statuses, [t.title for t in rep.tickets])
    assert statuses == ALL_PASS
    matrix = {r["id"]: r for r in rep.gate("fixture_check").evidence["matrix"]}
    assert len(matrix) == 9 and all(r["ok"] for r in matrix.values())
    assert matrix["missing_e"]["failed"] == ["ds_accuracy"]
    pkg = tmp_path / "tasks/chemical-sciences/physical-and-analytical-chemistry/eyring-activation-parameters"
    assert (pkg / "instruction.md").read_bytes() == (eyring_dir / "instruction.md").read_bytes()


# ------------------------------------------------------------------ node3 implement (in place)
def cfg(tmp_path) -> RunConfig:
    return RunConfig(sandbox="docker", out_root=tmp_path / "build")  # simulated: see conftest


def test_implement_writes_runtime_files_into_the_task_and_no_markdown(task_copy, tmp_path):
    task = task_copy()
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [t.title for t in rep.tickets]
    after = snapshot(task)
    assert markdown(after) == markdown(before)  # Sci2Env's same_materials() still holds
    assert {k: v for k, v in after.items() if k in before} == before  # no expert file changed
    written = [f for f in rep.written_back if not f.startswith("-")]
    assert sorted(set(after) - set(before)) == sorted(written)
    assert not [f for f in written if f.lower().endswith(".md")]
    assert all((task / f).is_file() for f in REQUIRED_FILES)  # Sci2Env's required-files step
    assert not [f for f in run_static_check(task, "sci2env") if f.level == "FAIL"]
    assert (task / "tests/test.sh").stat().st_mode & 0o111 and (task / "solution/solve.sh").stat().st_mode & 0o111
    assert rep.stages[-2].stage == "WriteBack" and rep.stages[-2].status == "ok"
    assert "写回" in report_of(tmp_path / "build").read_text()


def test_implement_is_idempotent(task_copy, tmp_path):
    task = task_copy()
    first = implement(task, cfg(tmp_path))
    once = snapshot(task)
    second = implement(task, cfg(tmp_path))
    assert second.verdict == first.verdict == "VERIFIED"
    assert snapshot(task) == once  # a re-run on unchanged materials produces no diff to push
    assert first.written_back and second.written_back == []
    assert second.stages[-2].detail == "task directory already up to date"


def test_implement_never_overwrites_expert_material(task_copy, tmp_path):
    """A copy under environment/ that differs from data/: node3 cannot know which one is right."""
    task = task_copy()
    (task / "environment" / "data").mkdir()
    (task / "environment" / "data" / "index.csv").write_text("something else\n")
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.gates == []
    assert rep.tickets[0].evidence == ["environment/data/index.csv"]
    assert snapshot(task) == before


def test_expert_names_never_clash_with_node3s(task_copy, tmp_path):
    """node3's own files carry a prefix, so whatever the expert calls theirs, there is no clash."""
    task = task_copy()
    for name in ("grade.py", "emit_reward.py", "acceptance.json"):
        (task / "tests" / name).write_text("# the expert's own notes\n")
    (task / "authoring" / "provenance").mkdir(parents=True, exist_ok=True)
    (task / "authoring" / "provenance" / "manifest.json").write_text("{}\n")
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]
    after = snapshot(task)
    assert {k: v for k, v in after.items() if k in before} == before
    free = [f for f in rep.written_back if f not in FIXED and not f.startswith("environment/")]
    assert free and all(f.rsplit("/", 1)[-1].startswith("node3_") for f in free)


def test_the_experts_fixed_name_files_are_used_as_they_are(task_copy, tmp_path):
    """Harbor fixes these names, so there is no other name to give them: the expert's file wins."""
    task = task_copy()
    dockerfile = ("FROM python:3.11-slim\nRUN pip install --no-cache-dir numpy==1.26.4 scipy==1.11.4\nWORKDIR /root\n"
                  "COPY data/ /root/data/\nRUN mkdir -p /root/results\n# tuned by the expert\n")
    (task / "environment" / "Dockerfile").write_text(dockerfile)
    (task / "environment" / "data").mkdir()
    for f in (task / "data").rglob("*"):  # an identical copy is no conflict either
        if f.is_file() and f.suffix != ".md":
            dst = task / "environment" / "data" / f.relative_to(task / "data")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(f.read_bytes())
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]
    assert (task / "environment/Dockerfile").read_text() == dockerfile
    assert rep.kept == ["environment/Dockerfile"]
    assert not [f for f in rep.written_back if f.startswith("environment/")]
    man = json.loads((task / MANIFEST).read_text())
    assert "environment/Dockerfile" in man["protected_digests"]  # no repair may change it
    assert "原样沿用的文件：`environment/Dockerfile`" in report_of(tmp_path / "build").read_text()


def test_hand_edited_output_is_kept_and_reported(task_copy, tmp_path):
    task = task_copy()
    implement(task, cfg(tmp_path))
    (task / "tests" / "Dockerfile").write_text((task / "tests" / "Dockerfile").read_text() + "# tuned by hand\n")
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.tickets[0].evidence == ["tests/Dockerfile"]
    assert snapshot(task) == before


def test_outputs_node3_no_longer_produces_are_removed(task_copy, tmp_path):
    task = task_copy()
    (task / "data" / "notes.txt").write_text("sensor notes\n")
    implement(task, cfg(tmp_path))
    assert (task / "environment/data/notes.txt").is_file()
    (task / "data" / "notes.txt").unlink()
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED"
    assert "-environment/data/notes.txt" in rep.written_back and MANIFEST in rep.written_back
    assert not [f for f in rep.written_back if f.startswith("environment/")]  # the Dockerfile copies data/ whole
    assert not (task / "environment/data/notes.txt").exists()


def test_write_back_refuses_a_package_that_differs_from_the_task(task_copy, tmp_path):
    task = task_copy()
    rep = run(task, cfg(tmp_path))
    staging = Path(rep.package_dir)
    solve = staging / "solution" / "solve.py"
    solve.write_text(solve.read_text() + "\n# patched in the staging copy\n")  # e.g. a repair of expert code
    before = snapshot(task)
    with pytest.raises(WriteBackRefused) as exc:
        write_back(staging, task)
    assert "solution/solve.py" in str(exc.value)
    assert snapshot(task) == before


def test_generated_files_changed_during_gating_are_not_trusted(task_copy, tmp_path, monkeypatch):
    """Only an applied repair may change node3's files while the gates run; anything else (e.g. code
    under test writing into the package in host mode) stops the run instead of reaching the PR."""
    from node3.gates.runner import GateRunner

    original = GateRunner.g4_oracle

    def tampering_oracle(self):
        grade = self.pkg / "tests" / "node3_grade.py"
        grade.write_text(grade.read_text() + "\n# tampered during the oracle run\n")
        return original(self)

    monkeypatch.setattr(GateRunner, "g4_oracle", tampering_oracle)
    task = task_copy()
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER"
    assert any(t.title == "门禁运行期间生成文件被改动" and t.evidence == ["tests/node3_grade.py"] for t in rep.tickets)
    assert snapshot(task) == before  # nothing written back


def test_a_repaired_file_that_changes_again_is_not_trusted(task_copy, tmp_path, monkeypatch):
    from node3.gates.runner import GateRunner
    from node3.pipeline import orchestrator

    build, g4 = orchestrator.build_environment, GateRunner.g4_oracle

    def broken_build(*args):
        pkg, gen = build(*args)
        df = pkg / "tests" / "Dockerfile"  # a mechanical fault that G1 repairs
        df.write_text(df.read_text().replace("pytest==8.4.1", "pytest==8.3.2"))
        return pkg, gen

    def tampering_oracle(self):
        df = self.pkg / "tests" / "Dockerfile"
        df.write_text(df.read_text() + "# changed again after the repair\n")
        return g4(self)

    monkeypatch.setattr(orchestrator, "build_environment", broken_build)
    assert implement(task_copy(), cfg(tmp_path / "a")).verdict == "VERIFIED"  # the repair alone is fine
    monkeypatch.setattr(GateRunner, "g4_oracle", tampering_oracle)
    rep = implement(task_copy(), cfg(tmp_path / "b"))
    assert rep.verdict == "NEEDS_ENGINEER"
    assert any(t.title == "门禁运行期间生成文件被改动" and t.evidence == ["tests/Dockerfile"] for t in rep.tickets)


def test_a_failed_check_after_writing_says_the_directory_changed(task_copy, tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace

    from node3.pipeline import writeback

    def flaky_copy(src, dst):
        shutil.copyfile(src, dst)
        if str(dst).endswith("task.toml"):
            Path(dst).write_text(Path(dst).read_text() + "# lost a race\n")

    monkeypatch.setattr(writeback, "shutil", SimpleNamespace(copyfile=flaky_copy, copymode=shutil.copymode))
    rep = implement(task_copy(), cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER"
    assert [t.title for t in rep.tickets] == ["写回后核对不一致，任务目录已有改动"]


def test_cli_implement(task_copy, tmp_path, capsys):
    task = task_copy()
    assert main(["implement", str(task), "--sandbox", "docker", "-o", str(tmp_path / "build")]) == 0
    out = capsys.readouterr().out
    assert "written back" in out and str(report_of(tmp_path / "build")) in out
    assert main(["implement", str(task), "--profile", "tbsci", "-o", str(tmp_path / "build")]) == 2


# ------------------------------------------------------------------ nothing is written unless verified in Docker
def run_json(out_root: Path, slug: str = "ringdown-modal-inversion") -> dict:
    return json.loads((out_root / "runs" / slug / "run.json").read_text())


@pytest.mark.parametrize("sandbox", ["host", "dry-run", "auto"])
def test_implement_writes_nothing_unless_every_gate_passed_in_docker(task_copy, tmp_path, capsys, sandbox):
    """A host run or a dry-run proves nothing about isolation: the task directory stays as it was, the
    command does not report success, and the report is there to read."""
    task = task_copy()
    before = snapshot(task)
    assert main(["implement", str(task), "--sandbox", sandbox, "-o", str(tmp_path / "build")]) == 3
    assert snapshot(task) == before
    out = capsys.readouterr().out
    assert "not written back" in out and "written back to" not in out
    rep = run_json(tmp_path / "build")
    assert rep["verdict"] == "VERIFIED_PENDING_SANDBOX" and rep["written_back"] == []
    assert [s["status"] for s in rep["stages"] if s["stage"] == "WriteBack"] == ["skipped"]
    assert "未写回" in report_of(tmp_path / "build").read_text()
    # the same directory, verified, is written
    assert main(["implement", str(task), "--sandbox", "docker", "-o", str(tmp_path / "build")]) == 0
    assert snapshot(task) != before and run_json(tmp_path / "build")["verdict"] == "VERIFIED"


def test_without_docker_there_is_a_report_and_nothing_is_written(task_copy, tmp_path, capsys, monkeypatch, simulated_docker):
    from node3.pipeline import orchestrator

    monkeypatch.setattr(orchestrator, "make_executor", simulated_docker)  # the real one
    monkeypatch.setattr(orchestrator, "docker_available", lambda runner=None: False)
    task = task_copy()
    before = snapshot(task)
    assert main(["implement", str(task), "--sandbox", "docker", "-o", str(tmp_path / "build")]) == 1
    assert snapshot(task) == before
    rep = run_json(tmp_path / "build")
    assert rep["verdict"] == "NEEDS_ENGINEER" and rep["written_back"] == []
    assert {g["gate"]: g["status"] for g in rep["gates"]} == {**ALL_PASS, **dict.fromkeys(
        ("fixture_check", "build", "oracle", "nop", "determinism", "verifier_output"), "SKIPPED")}
    assert [(t["audience"], "Docker" in t["title"], "Docker" in t["question"]) for t in rep["tickets"]] == [("engineer", True, True)]
    assert "没有可用的 Docker" in report_of(tmp_path / "build").read_text()
    assert "没有可用的 Docker" in capsys.readouterr().out


def test_verified_needs_all_seven_gates_passed_in_docker():
    from node3.gates.runner import GATE_NAMES
    from node3.pipeline.orchestrator import decide
    from node3.schemas import GateReport, GateResult

    def verdict(**changed) -> str:
        gates = {name: GateResult(gate=name, status="PASS", mode="static" if name == "static_check" else "docker")
                 for name in GATE_NAMES.values()}
        for name, g in changed.items():
            gates.pop(name) if g is None else gates.update({name: GateResult(gate=name, **g)})
        return decide(GateReport(task="t", profile="sci2env", sandbox="docker", verdict="VERIFIED_PENDING_SANDBOX",
                                 gates=list(gates.values())))

    assert verdict() == "VERIFIED"
    assert verdict(fixture_check={"status": "WARN", "mode": "docker"}) == "VERIFIED"
    assert verdict(determinism={"status": "SKIPPED", "mode": "docker"}) == "VERIFIED_PENDING_SANDBOX"
    assert verdict(oracle={"status": "PASS", "mode": "host"}) == "VERIFIED_PENDING_SANDBOX"
    assert verdict(build={"status": "SKIPPED", "mode": "dry-run"}) == "VERIFIED_PENDING_SANDBOX"
    assert verdict(nop=None) == "VERIFIED_PENDING_SANDBOX"  # a gate that never ran
    assert verdict(nop={"status": "FAIL", "mode": "docker", "failure_class": "contract"}) == "NEEDS_EXPERT"


def test_a_ticket_says_in_its_question_what_is_wrong(task_copy, tmp_path):
    """Sci2Env's workflow shows a ticket's audience, title and question, and nothing else."""
    task = task_copy()
    (task / "environment" / "data").mkdir()
    (task / "environment" / "data" / "index.csv").write_text("something else\n")
    rep = implement(task, cfg(tmp_path))
    ticket = rep.tickets[0]
    assert ticket.evidence == ["environment/data/index.csv"] and "- environment/data/index.csv" in ticket.question
    report = report_of(tmp_path / "build").read_text()
    assert report.count("environment/data/index.csv") == 1  # once, in the question


def test_site_settings_do_not_travel_with_run_json(task_copy, tmp_path):
    mirror = "https://mirror.internal.example/simple"
    config = RunConfig(sandbox="dry-run", out_root=tmp_path / "build", build_args={"PIP_INDEX_URL": mirror},
                       run_env={"PIP_INDEX_URL": mirror})
    rep = implement(task_copy(), config)
    assert any(mirror in c for c in rep.gate("build").commands) and any(mirror in c for c in rep.gate("oracle").commands)
    for name in ("run.json", "gate_report.json", "verification_report.md"):
        text = (tmp_path / "build" / "runs" / rep.task / name).read_text()
        assert mirror not in text and "${PIP_INDEX_URL}" in text, name


def test_git_housekeeping_files_are_not_copied(task_copy, tmp_path):
    """Sci2Env refuses to publish a path with a part that starts with ".git"."""
    task = task_copy()
    (task / "data" / ".gitkeep").write_text("")
    (task / "data" / "raw").mkdir()
    (task / "data" / "raw" / ".gitignore").write_text("*.tmp\n")
    (task / "data" / "raw" / "extra.csv").write_text("a,b\n1,2\n")
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED", [(t.title, t.evidence) for t in rep.tickets]
    assert "environment/data/raw/extra.csv" in rep.written_back
    assert not [f for f in rep.written_back if any(part.startswith(".git") for part in f.split("/"))]
    assert not (task / "environment" / "data" / ".gitkeep").exists()
    a55 = [a.message for a in rep.audit if a.code == "A55"]
    assert len(a55) == 1 and "data/.gitkeep" in a55[0] and "data/raw/.gitignore" in a55[0]
    assert implement(task, cfg(tmp_path)).written_back == []
