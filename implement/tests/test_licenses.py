"""node3 is Apache-2.0. Code taken from TB-Science comes with its license text and a list of what was taken."""

from __future__ import annotations

import hashlib
import re

import pytest

from conftest import ROOT

REPOSITORY = ROOT.parent
NOTICES = (REPOSITORY / "docs" / "proposal-implement.md").read_text(encoding="utf-8").split("## 许可证和来源", 1)[1]
MARKS = re.compile(r"Vendored from|rewritten from harbor-framework|\bPort of\b")


def test_the_license_text_is_complete():
    assert "实现模块（`implement/src/node3/`）以 Apache License 2.0 发布" in NOTICES
    assert "](../LICENSE.tbs)" in NOTICES
    text = (REPOSITORY / "LICENSE.tbs").read_text(encoding="utf-8")
    assert "Apache License" in text and "Version 2.0, January 2004" in text
    assert "Copyright 2026 Harbor Framework Team" in text
    upstream = ROOT / ".reference" / "tb-science" / "LICENSE"
    if upstream.is_file():
        assert hashlib.sha256(upstream.read_bytes()).digest() == hashlib.sha256((REPOSITORY / "LICENSE.tbs").read_bytes()).digest()


def test_every_file_with_upstream_code_is_listed_and_says_so():
    marked = {p.relative_to(REPOSITORY).as_posix() for p in (ROOT / "src").rglob("*.py") if MARKS.search(p.read_text(encoding="utf-8"))}
    listed = set(re.findall(r"`(implement/src/node3/[\w./]+\.py)`", NOTICES))
    assert marked == listed and marked
    for rel in sorted(listed):
        text = (REPOSITORY / rel).read_text(encoding="utf-8")
        assert "Copyright 2026 Harbor Framework Team" in text and "LICENSE.tbs" in text, rel


def test_the_upstream_files_named_in_the_notice_exist():
    upstream = ROOT / ".reference" / "tb-science"
    if not upstream.is_dir():
        pytest.skip("no TB-Science checkout")
    for rel in re.findall(r"`((?:ci_checks|tools)/[\w./-]+)`", NOTICES):
        assert (upstream / rel).is_file(), rel
