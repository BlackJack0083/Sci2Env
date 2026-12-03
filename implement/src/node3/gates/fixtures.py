"""G2 inputs: the expert's examples plus automatic ones.

Table grading, derived from the truth table:
* ``__nop__``          no deliverable at all            -> contract fails, reward exactly 0
* ``__truth__``        the truth written as a deliverable -> passes with reward 1
* ``__missing_key__``  truth minus one entry           -> caught by key_set (+ the quantity check owning it)
* ``__median__``       every value replaced by its group median (trivial baseline)
                                                          -> must not pass; free entries are reported
Script grading (the expert's script decides; node3 cannot read the deliverable's format):
* ``__nop__``          no deliverable at all            -> reward exactly 0
* ``__empty__``        empty files                      -> must not pass, and the script must still give a reward
* ``__garbage__``      files with meaningless text      -> the same
* ``__expected__``     the expert's reference output (solution/expected/), if it fits -> passes with reward 1
Hand-ins a model wrote from the criteria (tests/node3_examples.json), with either kind of grading:
* ``node3_<id>``       passes if it earns the full score, else fails; if the grader was also written by a
                       model, the reward must be the one the example's writer worked out
"""

from __future__ import annotations

import csv
import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from node3.pipeline.generate import read_examples
from node3.pipeline.names import ACCEPTANCE, EXAMPLES, EXAMPLES_DIR
from node3.schemas import TaskSpecIR


@dataclass
class FixtureCase:
    id: str
    expect: str  # pass | fail
    source: Path | None  # a file, a folder with one file per deliverable, or None (nothing handed in)
    caught_by: set[str] = field(default_factory=set)
    exclusive: bool = True
    max_reward: float | None = None
    min_reward: float | None = None
    auto: bool = False
    note: str = ""
    want: float | None = None  # the exact reward expected (examples and grader both written from the criteria)

    def place(self, artifacts: list[str]) -> dict[str, Path | None]:
        """deliverable path -> file to put there. In a folder the files are matched by name."""
        out: dict[str, Path | None] = dict.fromkeys(artifacts)
        if self.source is None:
            return out
        if self.source.is_dir():
            for a in artifacts:
                f = self.source / a.rsplit("/", 1)[-1]
                out[a] = f if f.is_file() else None
            return out
        named = [a for a in artifacts if a.rsplit("/", 1)[-1] == self.source.name]
        out[(named or artifacts)[0]] = self.source
        return out


def _truth_rows(ir: TaskSpecIR, truth_file: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(truth_file, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        rows = [{k.strip(): (v or "").strip() for k, v in r.items()} for r in reader]
    cols = [c.name for c in ir.artifact.columns]
    return cols, rows


def _write(path: Path, cols: list[str], rows: list[dict[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(cols)
        for r in rows:
            w.writerow([r.get(c, "") for c in cols])
    return path


def _owning_checks(ir: TaskSpecIR, row: dict[str, str]) -> set[str]:
    return {c.id for c in ir.acceptance.checks if c.kind == "quantity"
            and all(row.get(k) == v for k, v in c.select.items())}


def _model_cases(ir: TaskSpecIR, pkg: Path) -> list[FixtureCase]:
    index = pkg / EXAMPLES
    if not index.is_file():
        return []
    exact = ir.acceptance.script is not None and ir.acceptance.script.generated
    binary = json.loads((pkg / ACCEPTANCE).read_text(encoding="utf-8")).get("reward_mode") == "binary"
    out = []
    for e in read_examples(index.read_text(encoding="utf-8")):
        r = e["reward"] if not binary or e["reward"] == 1.0 else 0.0  # a 0-or-1 reward gives nothing for a part
        out.append(FixtureCase(f"node3_{e['id']}", "pass" if r == 1.0 else "fail", pkg / EXAMPLES_DIR / f"node3_{e['id']}",
                               exclusive=False, auto=True, note=e["note"] or "written by the model", want=r if exact else None,
                               max_reward=r + 1e-6 if exact else None, min_reward=r - 1e-6 if exact else None))
    return out


def _script_cases(ir: TaskSpecIR, pkg: Path, work: Path) -> list[FixtureCase]:
    names = [a.path.rsplit("/", 1)[-1] for a in ir.deliverables.artifacts]
    by_test = ir.acceptance.script.kind == "pytest"  # an expert test.sh only tells the total, not which test failed
    cases = [FixtureCase(f.id, f.expect, pkg / f.path, set(f.caught_by) if by_test else set(), False, f.max_reward,
                         note=f.note or ("expert positive" if f.expect == "pass" else "expert negative"))
             for f in ir.acceptance.fixtures if f.path]
    cases.append(FixtureCase("__nop__", "fail", None, {"contract"} if by_test else set(), by_test, max_reward=0.0,
                             auto=True, note="no deliverable"))
    for cid, text in (("__empty__", ""), ("__garbage__", "this is not a valid answer\n")):
        d = work / "fixtures" / cid.strip("_")
        d.mkdir(parents=True, exist_ok=True)
        for n in names:
            (d / n).write_text(text)
        cases.append(FixtureCase(cid, "fail", d, set(), False, auto=True,
                                 note="empty files" if not text else "files with meaningless text"))
    expected = pkg / "solution" / "expected"
    files = sorted(f for f in expected.iterdir() if f.is_file()) if expected.is_dir() else []
    if {f.name for f in files} >= set(names):
        cases.append(FixtureCase("__expected__", "pass", expected, auto=True, min_reward=1.0,
                                 note="the expert's reference output"))
    elif len(names) == len(files) == 1:
        cases.append(FixtureCase("__expected__", "pass", files[0], auto=True, min_reward=1.0,
                                 note="the expert's reference output"))
    return cases + _model_cases(ir, pkg)


def build_cases(ir: TaskSpecIR, pkg: Path, work: Path) -> list[FixtureCase]:
    if ir.acceptance.mode == "script":
        return _script_cases(ir, pkg, work)
    art = ir.artifact
    truth_file = pkg / ir.data_item(ir.acceptance.truth).target.lstrip("/")
    cols, rows = _truth_rows(ir, truth_file)
    key_set = {c.id for c in ir.acceptance.checks if c.kind == "key_set"}
    contract = {c.id for c in ir.acceptance.checks if c.kind == "contract"}
    fx = work / "fixtures"
    cases: list[FixtureCase] = []

    for f in ir.acceptance.fixtures:
        src = pkg / f.path if f.path else None  # the expert's file, where the expert put it
        cases.append(FixtureCase(f.id, f.expect, src, set(f.caught_by), f.exclusive, f.max_reward,
                                 note=f.note or ("expert positive" if f.expect == "pass" else "expert negative")))

    cases += _model_cases(ir, pkg)
    cases.append(FixtureCase("__nop__", "fail", None, contract, True, max_reward=0.0, auto=True,
                             note="no deliverable"))
    cases.append(FixtureCase("__truth__", "pass", _write(fx / "truth" / "artifact.csv", cols, rows), auto=True,
                             min_reward=1.0, note="ground truth in the deliverable format"))
    if len(rows) > 1:
        dropped = rows[-1]
        cases.append(FixtureCase("__missing_key__", "fail", _write(fx / "missing_key" / "artifact.csv", cols, rows[:-1]),
                                 key_set | _owning_checks(ir, dropped), True, auto=True,
                                 note="one entry missing: " + "/".join(dropped[k] for k in art.key)))
    group_cols = [k for k in art.key if art.column(k).enum]
    groups: dict[tuple, list[float]] = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in group_cols), []).append(float(r[art.value_column]))
    med = {g: statistics.median(v) for g, v in groups.items()}
    median_rows = [{**r, art.value_column: repr(med[tuple(r[k] for k in group_cols)])} for r in rows]
    # The constant predictor must not pass. Entries it gets right anyway (e.g. the middle entry of an
    # odd-sized group) are reported as non-discriminating instances by the gate, not failed here.
    cases.append(FixtureCase("__median__", "fail", _write(fx / "median" / "artifact.csv", cols, median_rows),
                             set(), False, auto=True,
                             note="trivial baseline: every value replaced by its group median"))
    return cases


def judge(case: FixtureCase, details: dict) -> tuple[bool, str, set[str]]:
    """Compare one grading result with the fixture's expectation -> (ok, explanation, failed set)."""
    checks = details.get("checks", {})
    failed = {cid for cid, o in checks.items() if not o.get("passed") and o.get("evaluated", True)}
    reward, passed = details.get("reward"), details.get("passed")
    problems = []
    if case.expect == "pass":
        if not passed:
            problems.append(f"expected to pass, but failed {sorted(failed)}")
    else:
        if passed:
            problems.append("expected to fail, but passed every check")
        elif case.exclusive and failed != case.caught_by:
            problems.append(f"expected to be caught by exactly {sorted(case.caught_by)}, failed {sorted(failed)}")
        elif not case.exclusive and not case.caught_by & set(checks) <= failed:  # only checks the grader has
            problems.append(f"expected {sorted(case.caught_by)} among the failures, failed {sorted(failed)}")
    if case.max_reward is not None and (reward is None or reward > case.max_reward + 1e-12):
        problems.append(f"reward {reward} exceeds the allowed {case.max_reward}")
    if case.min_reward is not None and (reward is None or reward < case.min_reward - 1e-12):
        problems.append(f"reward {reward} is below the required {case.min_reward}")
    return (not problems), "; ".join(problems), failed


def free_instances(details: dict) -> list[str]:
    """Entries a trivial baseline gets right (instances that do not discriminate)."""
    return sorted(f"{s['check_id']}:{s['key']}" for s in details.get("sub_metrics", []) if s.get("passed"))
