"""Write-back planning in isolation (the end-to-end runs are in test_e2e.py)."""

from __future__ import annotations

import json

from node3.pipeline.render import sha256_bytes
from node3.pipeline.names import MANIFEST
from node3.pipeline.writeback import COMPARE_LIMIT, plan, write_back


def staged(root, files: dict[str, bytes]):
    """A verified package whose manifest owns exactly ``files``."""
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    man = root / MANIFEST
    man.parent.mkdir(parents=True, exist_ok=True)
    man.write_text(json.dumps({"generated": {rel: sha256_bytes(d) for rel, d in files.items()}}))
    return root


def test_a_write_back_github_cannot_compare_is_refused(tmp_path):
    n = COMPARE_LIMIT - 1  # + the manifest = the limit
    pkg = staged(tmp_path / "pkg", {f"environment/data/s{i:03d}.csv": b"%d\n" % i for i in range(n)})
    (task := tmp_path / "task").mkdir()
    p = plan(pkg, task)
    assert len(p.write) == COMPARE_LIMIT and any("300" in m for m in p.problems)


def test_one_file_under_the_limit_is_written(tmp_path):
    files = {f"environment/data/s{i:03d}.csv": b"%d\n" % i for i in range(COMPARE_LIMIT - 2)}
    pkg = staged(tmp_path / "pkg", files)
    (task := tmp_path / "task").mkdir()
    assert not plan(pkg, task).problems
    assert len(write_back(pkg, task)) == COMPARE_LIMIT - 1
    assert write_back(pkg, task) == []  # second time: nothing to commit


def test_markdown_is_never_written(tmp_path):
    pkg = staged(tmp_path / "pkg", {"tests/NOTES.md": b"x\n", "tests/test.sh": b"#!/bin/bash\n"})
    (task := tmp_path / "task").mkdir()
    assert any("never writes Markdown" in m for m in plan(pkg, task).problems)


def test_an_executable_bit_change_alone_is_written(tmp_path):
    pkg = staged(tmp_path / "pkg", {"tests/test.sh": b"#!/bin/bash\nexit 0\n"})
    (pkg / "tests/test.sh").chmod(0o755)
    (task := tmp_path / "task").mkdir()
    write_back(pkg, task)
    (task / "tests/test.sh").chmod(0o644)  # e.g. lost on a filesystem without the bit
    assert write_back(pkg, task) == ["tests/test.sh"]
    assert (task / "tests/test.sh").stat().st_mode & 0o111
