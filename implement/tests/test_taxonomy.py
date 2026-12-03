"""The field list is Sci2Env's: a task's folder names decide who reviews it."""

from __future__ import annotations

import re

import pytest
import yaml

from conftest import ROOT
from node3.taxonomy import TAXONOMY

POOL = ROOT.parent / ".github" / "reviewer-pool.yml"


def test_eight_domains_and_fifty_fields():
    fields = [f for _, group in TAXONOMY.values() for f in group]
    assert len(TAXONOMY) == 8 and len(fields) == len(set(fields)) == 50
    assert all(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug) for slug in [*TAXONOMY, *fields])


@pytest.mark.skipif(not POOL.is_file(), reason="not inside a Sci2Env checkout")
def test_the_fields_are_those_of_the_reviewer_pool():
    pool = yaml.safe_load(POOL.read_text(encoding="utf-8"))["reviewers_by_field"]
    assert set(pool) == {f for _, group in TAXONOMY.values() for f in group}
