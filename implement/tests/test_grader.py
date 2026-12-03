"""The stdlib-only verifier runtime (templates/harbor/runtime): parsing, grading, shaping, emitting."""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

RUNTIME = Path(__file__).resolve().parents[1] / "src" / "node3" / "templates" / "harbor" / "runtime"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"rt_{name}", RUNTIME / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


grade = _load("grade")

ART = {"path": "/out/result.csv", "key": ["id", "param"], "value_column": "value",
       "columns": [{"name": "id"}, {"name": "param", "enum": ["a", "b"]}, {"name": "value"}]}


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(grade, "ROOT", str(tmp_path))
    write(tmp_path / "tests/data/truth.csv", "id,param,value\nx,a,1.0\nx,b,10.0\ny,a,2.0\ny,b,20.0\n")
    return tmp_path


def acceptance(**kw):
    acc = {"artifact": ART, "truth_path": "/tests/data/truth.csv", "partial_cap": 0.9,
           "checks": [{"id": "contract", "kind": "contract"}, {"id": "ident", "kind": "key_set"},
                      {"id": "acc_a", "kind": "quantity", "select": {"param": "a"},
                       "tolerance": {"mode": "rel", "value": 0.01}},
                      {"id": "acc_b", "kind": "quantity", "select": {"param": "b"},
                       "tolerance": {"mode": "rel_or_abs", "rel": 0.01, "abs": 0.5}}],
           "baseline_error": {}}
    acc.update(kw)
    return acc


# ---------------------------------------------------------------- read_table
@pytest.mark.parametrize("text,problem", [
    ("id,param\nx,a\n", "header must contain column 'value'"),
    ("id,param,value\nx,a,1\nx,a,2\n", "duplicate"),
    ("id,param,value\nx,a,nan\n", "finite"),
    ("id,param,value\nx,c,1\n", "not one of"),
    ("id,param,value\n", "no data rows"),
    ("id,param,value\nx,a\n", "fields"),
])
def test_read_table_rejects_malformed(root, text, problem):
    write(root / "out/result.csv", text)
    rows, problems = grade.read_table("/out/result.csv", ART)
    assert rows is None and any(problem in p for p in problems), problems


def test_missing_file_is_reported(root):
    rows, problems = grade.read_table("/out/none.csv", ART)
    assert rows is None and problems == ["missing deliverable /out/none.csv"]


def test_read_table_tolerates_bom_case_and_extra_columns(root):
    write(root / "out/result.csv", "\ufeffID , Param,VALUE,comment\nx,a,1.5,hi\n\n")
    rows, problems = grade.read_table("/out/result.csv", ART)
    assert problems == [] and rows == {("x", "a"): 1.5}


# ---------------------------------------------------------------- shaping
def test_shaped_score_properties():
    s = grade.shaped_score
    assert s(0.5, 1.0, 10.0) == 1.0  # inside tolerance
    assert s(10.0, 1.0, 10.0) == 0.0  # trivial-baseline error -> 0
    assert s(math.inf, 1.0, 10.0) == 0.0
    mids = [s(e, 1.0, 10.0) for e in (1.5, 3.0, 6.0)]
    assert mids == sorted(mids, reverse=True) and all(0 < m < 1 for m in mids)
    assert s(10.0, 1.0, None) == 0.0 and 0 < s(3.0, 1.0, None) < 1  # no baseline: decade decay


# ---------------------------------------------------------------- grade()
def test_perfect_answer(root):
    write(root / "out/result.csv", "id,param,value\nx,a,1.0\nx,b,10.0\ny,a,2.0\ny,b,20.0\n")
    out = grade.grade(acceptance(), "structured")
    assert out["passed"] and out["reward"] == 1.0 and not out["diagnostics"]


def test_missing_deliverable_is_zero_and_skips_other_checks(root):
    out = grade.grade(acceptance(), "structured")
    assert out["reward"] == 0.0 and not out["passed"]
    assert out["checks"]["contract"]["passed"] is False
    assert all(not c["evaluated"] for k, c in out["checks"].items() if k != "contract")


def test_partial_credit_is_capped_and_zero_when_binary(root):
    write(root / "out/result.csv", "id,param,value\nx,a,1.0\nx,b,10.0\ny,a,2.5\ny,b,20.0\n")
    partial = grade.grade(acceptance(), "structured")
    assert not partial["passed"] and 0 < partial["reward"] < 0.9
    assert partial["checks"]["acc_a"]["passed"] is False and partial["checks"]["acc_b"]["passed"] is True
    bad = [s for s in partial["sub_metrics"] if not s["passed"]]
    assert len(bad) == 1 and bad[0]["key"] == "y/a" and bad[0]["ratio"] == pytest.approx(25.0)
    assert grade.grade(acceptance(), "binary")["reward"] == 0.0


def test_abs_floor_applies(root):
    # 20 +- 0.4 is outside 1% (0.2) but inside the 0.5 absolute floor
    write(root / "out/result.csv", "id,param,value\nx,a,1.0\nx,b,10.0\ny,a,2.0\ny,b,20.4\n")
    assert grade.grade(acceptance(), "structured")["passed"]


def test_missing_entry_fails_key_set_and_owning_check(root):
    write(root / "out/result.csv", "id,param,value\nx,a,1.0\nx,b,10.0\ny,a,2.0\n")
    out = grade.grade(acceptance(), "structured")
    failed = {k for k, c in out["checks"].items() if not c["passed"]}
    assert failed == {"ident", "acc_b"}


def test_override_tolerance(root):
    acc = acceptance()
    acc["checks"][2]["overrides"] = [{"key": {"id": "y"}, "tolerance": {"mode": "abs", "value": 1.0}}]
    write(root / "out/result.csv", "id,param,value\nx,a,1.0\nx,b,10.0\ny,a,2.5\ny,b,20.0\n")
    assert grade.grade(acc, "structured")["passed"]


def test_invalid_truth_is_an_internal_error(root):
    write(root / "tests/data/truth.csv", "id,param\nx,a\n")
    with pytest.raises(grade.InternalError):
        grade.grade(acceptance(), "structured")


# ---------------------------------------------------------------- the scripts end to end
def _run(script: str, root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", str(RUNTIME / script), *args], capture_output=True, text=True,
                          env={"TASK_ROOT": str(root), "PATH": "/usr/bin:/bin"})


def test_main_writes_details_and_emit_writes_flat_reward(root):
    write(root / "tests/node3_acceptance.json", json.dumps(acceptance()))
    write(root / "out/result.csv", "id,param,value\nx,a,1.0\nx,b,10.0\ny,a,2.5\ny,b,20.0\n")
    assert _run("grade.py", root, "--reward", "structured").returncode == 0
    details = json.loads((root / "logs/verifier/reward-details.json").read_text())
    assert details["format"] == "reward-output/v1"
    assert _run("emit_reward.py", root).returncode == 0
    flat = json.loads((root / "logs/verifier/reward.json").read_text())
    assert flat["reward"] == details["reward"] and flat["chk_acc_a"] == 0.0 and flat["passed"] == 0.0
    assert all(isinstance(v, (int, float)) for v in flat.values())


def test_main_exit_2_and_writes_nothing_on_internal_error(root):
    write(root / "tests/node3_acceptance.json", "{not json")
    r = _run("grade.py", root, "--reward", "structured")
    assert r.returncode == 2 and not (root / "logs/verifier/reward-details.json").exists()


def test_runtime_never_names_harbor_reward_files():
    # keeps tbsci's binary-reward check satisfiable: only test.sh may write reward.txt
    for name in ("grade.py", "test_outputs.py"):
        text = (RUNTIME / name).read_text()
        assert "reward.txt" not in text and "reward.json" not in text


def test_ctrf_layer_has_one_named_test_per_check(tmp_path):
    details = {"checks": {"contract": {"passed": True, "message": ""}, "acc": {"passed": False, "message": "off"}},
               "diagnostics": [{"check_id": "acc", "message": "x/a: error 3 is 3.00x the tolerance"}]}
    write(tmp_path / "logs/verifier/reward-details.json", json.dumps(details))
    r = subprocess.run([sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", "-rA",
                        str(RUNTIME / "test_outputs.py")], capture_output=True, text=True,
                       env={"TASK_ROOT": str(tmp_path), "PATH": "/usr/bin:/bin"}, cwd=tmp_path)
    assert "PASSED" in r.stdout and "test_check_contract" in r.stdout
    assert "FAILED" in r.stdout and "test_check_acc" in r.stdout and "3.00x the tolerance" in r.stdout
    assert r.returncode == 1
