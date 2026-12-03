"""node3 is Apache-2.0. Code taken from TB-Science comes with its license text and a list of what was taken."""

from __future__ import annotations

import hashlib
import re

import pytest

from conftest import ROOT

NOTICES = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
MARKS = re.compile(r"Vendored from|rewritten from harbor-framework|\bPort of\b")


def test_the_license_text_is_complete():
    text = (ROOT / "LICENSE.tbs").read_text(encoding="utf-8")
    assert "Apache License" in text and "Version 2.0, January 2004" in text
    assert "Copyright 2026 Harbor Framework Team" in text
    upstream = ROOT / ".reference" / "tb-science" / "LICENSE"
    if upstream.is_file():
        assert hashlib.sha256(upstream.read_bytes()).digest() == hashlib.sha256((ROOT / "LICENSE.tbs").read_bytes()).digest()


def test_node3s_own_license_is_the_apache_text_unchanged():
    """https://www.apache.org/licenses/LICENSE-2.0.txt, byte for byte."""
    assert hashlib.sha256((ROOT / "LICENSE").read_bytes()).hexdigest() == \
        "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
    assert "[LICENSE](LICENSE)" in NOTICES and "还没有定" not in NOTICES


def test_every_file_with_upstream_code_is_listed_and_says_so():
    marked = {p.relative_to(ROOT).as_posix() for p in (ROOT / "src").rglob("*.py") if MARKS.search(p.read_text(encoding="utf-8"))}
    listed = set(re.findall(r"`(src/node3/[\w./]+\.py)`", NOTICES))
    assert marked == listed and marked
    for rel in sorted(listed):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "Copyright 2026 Harbor Framework Team" in text and "LICENSE.tbs" in text, rel


def test_the_upstream_files_named_in_the_notice_exist():
    upstream = ROOT / ".reference" / "tb-science"
    if not upstream.is_dir():
        pytest.skip("no TB-Science checkout")
    for rel in re.findall(r"`((?:ci_checks|tools)/[\w./-]+)`", NOTICES):
        assert (upstream / rel).is_file(), rel


def test_the_package_ships_the_license_files():
    import sys

    if sys.version_info < (3, 11):
        pytest.skip("tomllib")
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    files = project["license-files"]
    assert project["license"] == "Apache-2.0"
    assert files == ["LICENSE", "LICENSE.tbs", "THIRD_PARTY_NOTICES.md"] and all((ROOT / f).is_file() for f in files)
