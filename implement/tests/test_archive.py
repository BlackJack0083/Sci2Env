"""Too many data files for Sci2Env's comparison: one tar per folder instead of hundreds of copies."""

from __future__ import annotations

import io
import os
import shutil
import tarfile
from pathlib import Path

import pytest

from node3.gates.sandbox import HostExecutor
from node3.gates.static_check import run_static_check
from node3.pipeline import precheck as pc
from node3.pipeline import writeback as wb
from node3.pipeline.archive import COMPARE_LIMIT, NODE3_FILES, read_tar, to_pack, too_many, unpack, write_tar
from node3.pipeline.env_builder import build_environment
from node3.pipeline.names import MANIFEST, archive_name, is_archive
from node3.pipeline.orchestrator import RunConfig, implement
from node3.pipeline.precheck import precheck
from node3.pipeline.spec_compiler import compile_spec
from node3.pipeline.synthesizer import synthesize
from node3.pipeline.writeback import markdown, snapshot
from node3.profiles import get_profile

SCI = get_profile("sci2env")
TAR = "environment/node3_data.tar"
MOST_COPIES = COMPARE_LIMIT - NODE3_FILES - 1  # 287: the most that is still copied one by one


def visible(folder: Path) -> dict[str, bytes]:
    return {f.relative_to(folder).as_posix(): f.read_bytes() for f in sorted(folder.rglob("*"))
            if f.is_file() and f.suffix != ".md"}


def fill(task: Path, total: int) -> None:
    """Give data/ exactly ``total`` files that go into the image (Chinese names and subfolders among them)."""
    for i in range(total - len(visible(task / "data"))):
        f = task / "data" / f"图像 {i % 7}" / f"样本_{i:03d}.dat"
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(b"%d\n" % i)
    assert len(visible(task / "data")) == total


def build(task: Path, out: Path, profile: str = "sci2env"):
    p = get_profile(profile)
    cs = compile_spec(task, p)
    pkg, gen = build_environment(cs, p, out)
    synthesize(cs, p, pkg, gen)
    return pkg, gen


def cfg(tmp_path: Path) -> RunConfig:
    return RunConfig(sandbox="host", out_root=tmp_path / "build")


def in_environment(task: Path) -> set[str]:
    return {f for f in snapshot(task) if f.startswith(("environment/data/", "environment/node3_"))}


# ------------------------------------------------------------------ when
def test_the_limit_counts_node3s_own_files():
    assert not too_many(MOST_COPIES) and too_many(MOST_COPIES + 1)


def test_the_experts_own_way_into_the_image_is_never_replaced(tmp_path):
    env = tmp_path / "environment"
    env.mkdir()
    counts = {"data": 290, "tools": 5}
    assert to_pack(counts, env) == {"data", "tools"}
    assert to_pack({"data": 100, "tools": 5}, env) == set()
    assert to_pack({"data": 290, "readme.csv": 1}, env) == {"data"}  # a single file is copied
    (env / "data").mkdir()  # the expert's own copy of the folder
    assert to_pack(counts, env) == {"tools"}
    (env / "Dockerfile").write_text("FROM python:3.11-slim\nCOPY data/ /root/data/\n")
    assert to_pack(counts, env) == set()


def test_the_archive_name_can_not_be_an_experts_copy():
    assert is_archive(archive_name("data")) and archive_name("data") == TAR
    assert not is_archive("environment/data/node3_data.tar") and not is_archive("environment/data.tar")


# ------------------------------------------------------------------ the tar itself
def test_the_tar_has_the_same_bytes_whatever_the_machine(tmp_path):
    made = []
    for n, umask in enumerate((0o022, 0o077)):
        src = tmp_path / f"src{n}"
        old = os.umask(umask)
        try:
            (src / "子目录").mkdir(parents=True)
            (src / "子目录" / ("长" * 60 + ".csv")).write_text("a\n")
            (src / "b.txt").write_text("b\n")
            (src / "run.sh").write_text("#!/bin/sh\n")
        finally:
            os.umask(old)
        (src / "run.sh").chmod(0o700)
        os.utime(src / "b.txt", (1000000 * (n + 1), 1000000 * (n + 1)))
        files = {f.relative_to(src).as_posix(): f for f in src.rglob("*") if f.is_file()}
        write_tar(tmp_path / f"{n}.tar", dict(sorted(files.items(), reverse=bool(n))))
        made.append((tmp_path / f"{n}.tar").read_bytes())
        assert read_tar(tmp_path / f"{n}.tar") == visible(src)
    assert made[0] == made[1]
    with tarfile.open(fileobj=io.BytesIO(made[0])) as tar:
        assert {(m.name, oct(m.mode)) for m in tar} == {
            ("子目录", "0o755"), ("子目录/" + "长" * 60 + ".csv", "0o644"), ("b.txt", "0o644"), ("run.sh", "0o755")}
        assert {(m.uid, m.gid, m.uname, m.gname) for m in tar} == {(0, 0, "", "")}


def test_unpacking_keeps_contents_and_the_executable_bit(tmp_path):
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "run.sh").write_text("#!/bin/sh\n")
    (src / "sub" / "run.sh").chmod(0o755)
    (src / "a.txt").write_text("a\n")
    write_tar(tmp_path / "x.tar", {"a.txt": src / "a.txt", "sub/run.sh": src / "sub" / "run.sh"})
    unpack(tmp_path / "x.tar", tmp_path / "out")
    assert visible(tmp_path / "out") == visible(src)
    assert os.access(tmp_path / "out" / "sub" / "run.sh", os.X_OK) and not os.access(tmp_path / "out" / "a.txt", os.X_OK)


@pytest.mark.parametrize("name", ["../outside.txt", "/outside.txt", "a/../../outside.txt"])
def test_unpacking_stays_inside_the_folder(tmp_path, name):
    with tarfile.open(tmp_path / "x.tar", "w") as tar:
        tar.addfile(tarfile.TarInfo(name))
    with pytest.raises(ValueError, match="points outside"):
        unpack(tmp_path / "x.tar", tmp_path / "out")
    assert not (tmp_path / "outside.txt").exists()


# ------------------------------------------------------------------ end to end
def test_at_the_limit_data_are_packed_and_the_task_goes_through(task_copy, tmp_path):
    task = task_copy()
    fill(task, 320)
    (task / "data" / "notes.md").write_text("Markdown never enters the image\n")
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX", [(t.title, t.evidence) for t in rep.tickets]
    assert {g.status for g in rep.gates if g.gate in ("static_check", "fixture_check", "oracle", "nop")} == {"PASS"}
    assert len(rep.written_back) <= NODE3_FILES and TAR in rep.written_back
    assert in_environment(task) == {TAR}
    assert read_tar(task / TAR) == visible(task / "data")
    dockerfile = (task / "environment" / "Dockerfile").read_text()
    assert "ADD node3_data.tar /root/data/\n" in dockerfile and "COPY data/" not in dockerfile
    after = snapshot(task)
    assert {k: v for k, v in after.items() if k in before} == before and markdown(after) == markdown(before)
    assert rep.packed == [TAR]
    assert f"`{TAR}`" in (tmp_path / "build/runs" / task.name / "verification_report.md").read_text()
    assert implement(task, cfg(tmp_path)).written_back == []  # a second run has nothing to change


def test_below_the_limit_nothing_changes(task_copy, tmp_path):
    task = task_copy()
    fill(task, MOST_COPIES)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX" and rep.packed == []
    assert len(rep.written_back) < COMPARE_LIMIT
    assert len(in_environment(task)) == MOST_COPIES and not (task / TAR).exists()


def test_crossing_the_limit_in_either_direction_leaves_nothing_behind(task_copy, tmp_path):
    task = task_copy()
    fill(task, MOST_COPIES)
    implement(task, cfg(tmp_path))
    extra = task / "data" / "one_more.dat"
    extra.write_text("x")
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX" and in_environment(task) == {TAR}
    assert len(rep.written_back) < COMPARE_LIMIT  # 287 copies removed, one tar added
    extra.unlink()
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX" and f"-{TAR}" in rep.written_back
    assert len(in_environment(task)) == MOST_COPIES and not (task / TAR).exists()


def test_the_solver_sees_the_same_files_either_way(task_copy, tmp_path, monkeypatch):
    task = task_copy()
    fill(task, 300)
    tool = task / "tools" / "convert.sh"
    tool.parent.mkdir(exist_ok=True)
    tool.write_text("#!/bin/sh\necho ok\n")
    tool.chmod(0o755)
    (task / "tools" / "table.csv").write_text("a,b\n")
    roots = []
    for name, limit in (("packed", COMPARE_LIMIT), ("copied", 10 ** 6)):
        monkeypatch.setattr("node3.pipeline.archive.COMPARE_LIMIT", limit)
        pkg, gen = build(task, tmp_path / name)
        assert (TAR in gen.files) == (name == "packed") and not gen.conflicts
        root = tmp_path / f"root-{name}"
        HostExecutor(pkg, tmp_path / f"work-{name}")._agent_root(root)
        roots.append({f.relative_to(root).as_posix(): (f.read_bytes(), os.access(f, os.X_OK))
                      for f in root.rglob("*") if f.is_file()})
    assert roots[0] == roots[1] and len(roots[0]) == 302
    assert roots[0]["root/tools/convert.sh"][1]  # a tool that can be run stays runnable


def test_the_experts_dockerfile_still_gets_single_copies(task_copy, tmp_path):
    task = task_copy()
    fill(task, 320)
    (task / "environment" / "Dockerfile").write_text(
        "FROM python:3.11-slim\nRUN pip install --no-cache-dir numpy==1.26.4 scipy==1.11.4\nWORKDIR /root\n"
        "COPY data/ /root/data/\nRUN mkdir -p /root/results\n")
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and any("300" in e for e in rep.tickets[0].evidence)
    assert snapshot(task) == before


def test_the_tbsci_export_is_never_packed(task_copy, tmp_path):
    task = task_copy()
    fill(task, 320)
    pkg, gen = build(task, tmp_path / "out", "tbsci")
    assert not [f for f in gen.files if is_archive(f)] and len(visible(pkg / "environment" / "data")) >= 320


def test_an_expert_file_with_the_tars_name_is_a_conflict(task_copy, tmp_path):
    task = task_copy()
    fill(task, 320)
    (task / TAR).write_bytes(b"the expert's own file")
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and rep.tickets[0].evidence == [TAR]
    assert snapshot(task) == before


# ------------------------------------------------------------------ the checks see into the tar
@pytest.fixture
def packed(task_copy, tmp_path) -> Path:
    task = task_copy()
    fill(task, 300)
    pkg, _ = build(task, tmp_path / "out")
    assert run_static_check(pkg, "sci2env") == []
    return pkg


def fails(pkg: Path) -> set[str]:
    return {f.rule_id for f in run_static_check(pkg, "sci2env") if f.level == "FAIL"}


def repack(pkg: Path, change) -> None:
    """Rewrite the tar after ``change(folder)`` edited an unpacked copy of it."""
    work = pkg.parent / "repack"
    unpack(pkg / TAR, work)
    change(work)
    write_tar(pkg / TAR, {f.relative_to(work).as_posix(): f for f in work.rglob("*") if f.is_file()})
    shutil.rmtree(work)


@pytest.mark.parametrize("change", [
    lambda d: (d / "index.csv").write_text("changed\n"),
    lambda d: (d / "index.csv").unlink(),
    lambda d: (d / "extra.csv").write_text("not in data/\n"),
], ids=["changed", "missing", "extra"])
def test_a_tar_that_differs_from_its_folder_is_reported(packed, change):
    repack(packed, change)
    assert fails(packed) == {"data-archive"}


def test_a_folder_that_changed_after_packing_is_reported(packed):
    (packed / "data" / "index.csv").write_text("changed\n")
    assert fails(packed) == {"data-archive"}


def test_a_link_inside_the_tar_is_reported(packed):
    with tarfile.open(packed / TAR, "a") as tar:
        link = tarfile.TarInfo("shortcut.csv")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    assert fails(packed) == {"data-archive"}


def test_a_broken_tar_is_reported_not_a_crash(packed):
    (packed / TAR).write_bytes((packed / TAR).read_bytes()[:3000])
    assert fails(packed) == {"data-archive"}


def test_the_answer_inside_the_tar_is_a_leak(packed):
    shutil.copyfile(packed / "tests/reference/truth.csv", packed / "data" / "innocent.csv")
    repack(packed, lambda d: shutil.copyfile(packed / "data" / "innocent.csv", d / "innocent.csv"))
    found = [f for f in run_static_check(packed, "sci2env") if f.level == "FAIL"]
    assert {f.rule_id for f in found} == {"truth-leak"}
    assert any(f.path.endswith(f"{TAR}/innocent.csv") for f in found)
    (packed / "data" / "innocent.csv").rename(packed / "data" / "truth.csv")  # by its name, too
    (packed / "data" / "truth.csv").write_text("other content\n")
    repack(packed, lambda d: ((d / "innocent.csv").unlink(), (d / "truth.csv").write_text("other content\n")))
    assert fails(packed) == {"truth-leak"}


# ------------------------------------------------------------------ size
def test_a_file_github_does_not_accept_is_not_written(task_copy, tmp_path, monkeypatch):
    task = task_copy()
    fill(task, 320)
    monkeypatch.setattr(wb, "GITHUB_FILE_LIMIT", 200_000)
    before = snapshot(task)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "NEEDS_ENGINEER" and any(TAR in e and "100 MB" in e for e in rep.tickets[0].evidence)
    assert snapshot(task) == before


# ------------------------------------------------------------------ what the format check says
def hints(task: Path) -> list[str]:
    return [f.message for f in precheck(task, SCI).findings if f.code == "A54"]


def test_the_format_check_is_silent_when_packing_solves_it(task_copy):
    task = task_copy()
    fill(task, 320)
    assert precheck(task, SCI).passed and hints(task) == []


def test_the_format_check_warns_when_node3_may_not_pack(task_copy):
    task = task_copy()
    fill(task, 320)
    (task / "environment" / "Dockerfile").write_text("FROM python:3.11-slim\nCOPY data/ /root/data/\n")
    result = precheck(task, SCI)
    assert result.passed and len(hints(task)) == 1 and "environment/Dockerfile" in hints(task)[0]
    assert "项目组处理" in result.markdown()


def test_copies_already_in_place_do_not_count(task_copy):
    task = task_copy()
    fill(task, 320)
    shutil.copytree(task / "data", task / "environment" / "data", ignore=shutil.ignore_patterns("*.md"))
    assert hints(task) == []


def test_the_format_check_warns_when_the_tar_would_be_too_large(task_copy, monkeypatch):
    task = task_copy()
    fill(task, 320)
    biggest = max(len(b) for b in visible(task / "data").values())
    monkeypatch.setattr(pc, "GITHUB_FILE_LIMIT", max(biggest, 300_000))
    result = precheck(task, SCI)
    assert result.passed and len(hints(task)) == 1 and hints(task)[0].startswith("data/ 有 320 个文件")


def test_nothing_is_said_about_a_folder_node3_already_wrote_to(task_copy, tmp_path):
    task = task_copy()
    fill(task, 320)
    implement(task, cfg(tmp_path))
    assert (task / MANIFEST).is_file() and hints(task) == []


# ------------------------------------------------------------------ copies keep the executable bit, too
def test_a_copied_tool_stays_runnable(task_copy, tmp_path):
    task = task_copy()
    tool = task / "tools" / "convert.sh"
    tool.parent.mkdir(exist_ok=True)
    tool.write_text("#!/bin/sh\necho ok\n")
    tool.chmod(0o755)
    rep = implement(task, cfg(tmp_path))
    assert rep.verdict == "VERIFIED_PENDING_SANDBOX"
    assert os.access(task / "environment/tools/convert.sh", os.X_OK)
    assert not os.access(task / "environment/data/index.csv", os.X_OK)
