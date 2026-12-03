"""Stage 3 - DualTrackSynthesizer: solution/ and tests/, each written without sight of the other.

Track A (reference solution) sees the statement, the expert's method and the input files. It never sees
the criteria, reference values or examples, so it cannot echo the answers.
Track B (grader) sees the statement, the criteria, the reference files and the expert's examples. It
never sees the solution, so the tests come from the criteria and are not fitted to one program.

What the expert wrote is used as it is: their solution code, their grading script, their examples.
A backend writes only what is missing and what the IR says may be written (pipeline/generate.py):
solution/node3_solve.py from the method in solution.md (Track A), tests/node3_checks.py from the
criteria in verification.md (Track B), and hand-ins to try the grader on. Each request holds only what
its track may see. ``regenerate`` asks again for the files the gates found fault with.
"""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

from node3.agents import AgentBackend, MockBackend
from node3.pipeline.env_builder import Generated
from node3.pipeline.generate import (FAILED, again, ask, check_examples, check_grader, check_solver, examples_request,
                                     grader_request, normal_examples, read_weights, request_key, solver_request)
from node3.pipeline.names import ACCEPTANCE, CHECKS, EMIT_REWARD, EXAMPLES, FIXED, GRADE, MANIFEST, SOLVER, TEST_OUTPUTS
from node3.pipeline.render import TEMPLATES, protected_digest, render, sha256_bytes, tree_hashes, with_canary
from node3.pipeline.spec_compiler import CompiledSpec, expert_files
from node3.profiles import Profile
from node3.schemas import TaskSpecIR


def read_table(path: Path, ir: TaskSpecIR) -> dict[tuple, float]:
    art = ir.artifact
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    return {tuple(r[k].strip() for k in art.key): float(r[art.value_column]) for r in rows}


def median_baseline(ir: TaskSpecIR, truth: dict[tuple, float]) -> dict[tuple, float]:
    """Trivial baseline: every value replaced by the median of its parameter group."""
    art = ir.artifact
    group_cols = [i for i, k in enumerate(art.key) if art.column(k).enum]
    groups: dict[tuple, list[float]] = {}
    for key, v in truth.items():
        groups.setdefault(tuple(key[i] for i in group_cols), []).append(v)
    med = {g: statistics.median(vs) for g, vs in groups.items()}
    return {key: med[tuple(key[i] for i in group_cols)] for key in truth}


def compile_acceptance(ir: TaskSpecIR, profile: Profile, truth: dict[tuple, float]) -> dict:
    art = ir.artifact
    baseline = median_baseline(ir, truth)
    checks, baseline_error = [], {}
    for c in ir.acceptance.checks:
        entry = {"id": c.id, "kind": c.kind, "weight": c.weight}
        if c.kind == "quantity":
            entry.update({"select": c.select, "tolerance": c.tolerance.model_dump(exclude_none=True),
                          "overrides": [{"key": o.key, "tolerance": o.tolerance.model_dump(exclude_none=True)}
                                        for o in c.overrides]})
            named = lambda key: dict(zip(art.key, key))  # noqa: E731
            baseline_error[c.id] = {"/".join(k): abs(baseline[k] - v) for k, v in sorted(truth.items())
                                    if all(named(k).get(col) == val for col, val in c.select.items())}
        checks.append(entry)
    truth_item = ir.data_item(ir.acceptance.truth)
    return {
        "format": "acceptance/v1",
        "reward_mode": profile.reward_mode,
        "truth_path": truth_item.target,
        "artifact": {"path": art.path, "key": art.key, "value_column": art.value_column,
                     "columns": [{"name": c.name, **({"enum": c.enum} if c.enum else {})} for c in art.columns]},
        "checks": checks,
        "partial_cap": ir.acceptance.partial_cap,
        "baseline_error": baseline_error,
    }


def compile_script_acceptance(ir: TaskSpecIR, profile: Profile, pkg: Path) -> dict:
    """Script grading with pytest: which files must be handed in, which test files decide, and, for a
    grader a model wrote, the points of each test (read from its WEIGHTS as text)."""
    out = {"format": "acceptance/v1", "mode": "script", "reward_mode": profile.reward_mode,
           "artifacts": [a.path for a in ir.deliverables.artifacts], "tests": list(ir.acceptance.script.files)}
    if ir.acceptance.script.generated:
        out["weights"] = read_weights((pkg / CHECKS).read_text(encoding="utf-8"))
    return out


def protected_paths(cs: CompiledSpec) -> list[str]:
    """What no repair may change: the compiled criteria, the instruction, everything the expert put into
    tests/ (truth, examples, scripts) and the expert's own fixed-name files (plus every .md file when the
    profile freezes Markdown; see protected_hashes)."""
    ir, src = cs.ir, cs.source_dir
    paths = [ACCEPTANCE, "instruction.md"]
    paths += [d.target.lstrip("/") for d in ir.environment.data
              if d.visibility == "verifier" and (src / d.source).is_file()]
    mine = [p.relative_to(src).as_posix() for p in expert_files(src)]
    paths += [rel for rel in mine if rel.startswith("tests/") or rel in FIXED]
    return sorted(set(paths))


def synthesize(cs: CompiledSpec, profile: Profile, pkg: Path, gen: Generated,
               backend: AgentBackend | None = None) -> None:
    backend = backend or MockBackend()
    ir, canary, src = cs.ir, profile.canary, cs.source_dir
    answers = dict(cs.answers)

    # ---- Track A: reference solution (never sees criteria, reference values or examples). The expert's
    # code is already in solution/ (the package is their directory); an expert solve.sh is used as
    # Harbor's entrypoint as it stands, otherwise a wrapper runs the entrypoint.
    rs = ir.reference_solution
    if rs.generated:
        answer = ask(backend, solver_request(ir, src), check_solver(ir), answers, src)
        gen.write(SOLVER, with_canary(SOLVER, answer.files[SOLVER], canary))
    if rs.entrypoint and rs.entrypoint != "solve.sh":
        gen.write("solution/solve.sh", render("common/solve.sh.j2", canary=canary, entrypoint=rs.entrypoint), mode=0o755)

    # ---- Track B: grader (never sees the solution), and hand-ins to try it on (their writer sees neither)
    script = ir.acceptance.script
    if script is not None and script.generated:
        answer = ask(backend, grader_request(ir, src), check_grader, answers, src)
        gen.write(CHECKS, with_canary(CHECKS, answer.files[CHECKS], canary))
    if ir.acceptance.examples_generated:
        _write_examples(gen, ask(backend, examples_request(ir, src), check_examples(ir), answers, src).files)
    _write_grader(ir, profile, pkg, gen)

    # ---- manifest: ownership (generated files + hashes), protected set and its digests, and which
    # request each generated file answers (so that a later run can use it again)
    manifest = {"format": "node3-manifest/v1", "profile": profile.name, "ir_hash": cs.ir_hash,
                "markdown_frozen": profile.frozen_markdown, "protected": protected_paths(cs), "generated": {}}
    if answers:
        manifest["answers"] = answers
    write_manifest(pkg, manifest, gen.files)
    manifest["protected_digests"] = protected_hashes(pkg)
    write_manifest(pkg, manifest, gen.files)


def _write_examples(gen: Generated, files: dict[str, str]) -> None:
    for rel, text in files.items():
        gen.write(rel, normal_examples(text) if rel == EXAMPLES else text)


def regenerate(cs: CompiledSpec, profile: Profile, pkg: Path, backend: AgentBackend, notes: dict[str, list[str]]) -> list[str]:
    """Ask again for what the gates found fault with: each role gets its last answer and its own notes
    (generate.feedback), nothing of the other tracks. -> the files that changed."""
    ir, src, man = cs.ir, cs.source_dir, read_manifest(pkg)
    answers = man.setdefault("answers", {})
    gen = Generated(pkg)
    gen.files = set(man.get("generated", {}))
    plans = {"track_a": (solver_request, check_solver(ir)), "track_b": (grader_request, check_grader),
             "examples": (examples_request, check_examples(ir))}
    changed = []
    for role in sorted(notes):
        build, check = plans[role]
        first = build(ir, src)
        last = {rel: (pkg / rel).read_text(encoding="utf-8") for rel in answers[request_key(first)]["files"]}
        new = ask(backend, again(first, last, notes[role], FAILED), check, answers, first=first).files
        for rel in sorted(set(last) - set(new)):
            (pkg / rel).unlink()
            gen.files.discard(rel)
            changed.append(rel)
        new = {rel: (normal_examples(text) if rel == EXAMPLES else
                     with_canary(rel, text, profile.canary) if rel in (SOLVER, CHECKS) else text) for rel, text in new.items()}
        for rel, text in sorted(new.items()):
            if last.get(rel) != text:
                gen.write(rel, text)
                changed.append(rel)
    if CHECKS in changed:
        gen.write(ACCEPTANCE, json.dumps(compile_script_acceptance(ir, profile, pkg), indent=2, sort_keys=True) + "\n")
    write_manifest(pkg, man, gen.files)
    return changed


def _write_grader(ir: TaskSpecIR, profile: Profile, pkg: Path, gen: Generated) -> None:
    """Table grading: node3's grader and the compiled table. Expert pytest files: a runner around them.
    An expert test.sh needs nothing: it writes the reward itself."""
    script = ir.acceptance.script
    if script is not None and script.kind == "test_sh":
        return
    if script is not None:
        acceptance, grader = compile_script_acceptance(ir, profile, pkg), "grade_tests.py"
    else:
        truth = read_table(pkg / ir.data_item(ir.acceptance.truth).target.lstrip("/"), ir)
        acceptance, grader = compile_acceptance(ir, profile, truth), "grade.py"
    gen.write(ACCEPTANCE, json.dumps(acceptance, indent=2, sort_keys=True) + "\n")
    runtime = {GRADE: grader, TEST_OUTPUTS: "test_outputs.py"}
    if profile.reward_mode == "structured":
        runtime[EMIT_REWARD] = "emit_reward.py"
    for rel, name in runtime.items():
        gen.write(rel, with_canary(name, (TEMPLATES / "runtime" / name).read_text(), profile.canary))
    gen.write("tests/test.sh", render(f"archetype_a/tests/test.sh.{profile.reward_mode}.j2", canary=profile.canary),
              mode=0o755)


def write_manifest(pkg: Path, manifest: dict, generated) -> dict:
    """(Re)write the manifest with the current hash of every generated file that still exists."""
    manifest["generated"] = {rel: sha256_bytes((pkg / rel).read_bytes()) for rel in sorted(generated)
                             if (pkg / rel).is_file()}
    (pkg / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    (pkg / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                encoding="utf-8")
    return manifest


def read_manifest(pkg: Path) -> dict:
    try:
        return json.loads((pkg / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def protected_hashes(pkg: Path) -> dict[str, str]:
    """Digests of the protected set recorded in the manifest (instruction.md compared without its
    suffix paragraph); with markdown_frozen, every .md file in the package is protected too."""
    man = read_manifest(pkg)
    listed = man.get("protected", [])
    out = {}
    for rel in tree_hashes(pkg):
        if rel in listed or (man.get("markdown_frozen") and rel.lower().endswith(".md")):
            out[rel] = protected_digest(rel, (pkg / rel).read_bytes())
    return out
