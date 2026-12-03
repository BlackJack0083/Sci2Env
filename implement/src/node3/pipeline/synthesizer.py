"""Stage 3 - DualTrackSynthesizer: context-isolated generation of solution/ and tests/.

Track A (reference solution) sees: meta, agent-visible data, the deliverable contract and
the reference solution. It never sees ground truth, acceptance criteria or fixtures, so it
cannot echo the answers.
Track B (grader) sees: meta, all data descriptions, the deliverable contract, acceptance
criteria and fixtures. It never sees the reference solution, so the tests are written from
the specification, not fitted to one implementation.

The MVP takes the deterministic path (expert code + template grader runtime); the backend
is still consulted with the isolated context so a real LLM backend can take over the parts
templates cannot cover, and so the isolation is observable in tests.
"""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

from node3.agents import AgentBackend, AgentRequest, MockBackend
from node3.pipeline.env_builder import Generated
from node3.pipeline.names import ACCEPTANCE, EMIT_REWARD, FIXED, GRADE, MANIFEST, TEST_OUTPUTS
from node3.pipeline.render import TEMPLATES, protected_digest, render, sha256_bytes, tree_hashes, with_canary
from node3.pipeline.spec_compiler import CompiledSpec, expert_files
from node3.profiles import Profile
from node3.schemas import TaskSpecIR


def _deliverable_contract(ir: TaskSpecIR) -> dict:
    return {"instruction_md": ir.deliverables.instruction_md,
            "artifacts": [a.model_dump(mode="json") for a in ir.deliverables.artifacts],
            "agent_timeout_sec": ir.deliverables.agent_timeout_sec}


def _meta(ir: TaskSpecIR) -> dict:
    m = ir.meta
    return {"slug": m.slug, "title": m.title, "domain": m.domain, "field": m.field,
            "archetype": m.archetype}


def build_track_a_context(ir: TaskSpecIR) -> dict:
    return {
        "meta": _meta(ir),
        "environment": {"workdir": ir.environment.workdir, "base_image": ir.environment.base_image,
                        "pip": ir.environment.pip,
                        "agent_data": [{"id": d.id, "target": d.target, "description": d.description}
                                       for d in ir.environment.data if d.visibility == "agent"]},
        "deliverables": _deliverable_contract(ir),
        "reference_solution": ir.reference_solution.model_dump(mode="json"),
    }


def build_track_b_context(ir: TaskSpecIR) -> dict:
    return {
        "meta": _meta(ir),
        "environment": {"data": [{"id": d.id, "visibility": d.visibility, "target": d.target,
                                  "description": d.description, "provenance": d.provenance}
                                 for d in ir.environment.data if d.visibility != "authoring"]},
        "deliverables": _deliverable_contract(ir),
        "acceptance": ir.acceptance.model_dump(mode="json"),
    }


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


def compile_script_acceptance(ir: TaskSpecIR, profile: Profile) -> dict:
    """Script grading with pytest: which files must be handed in, which test files decide."""
    return {"format": "acceptance/v1", "mode": "script", "reward_mode": profile.reward_mode,
            "artifacts": [a.path for a in ir.deliverables.artifacts], "tests": list(ir.acceptance.script.files)}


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
               backend: AgentBackend | None = None) -> dict:
    backend = backend or MockBackend()
    ir, canary = cs.ir, profile.canary

    # ---- Track A: reference solution (never sees truth / acceptance / fixtures). The expert's
    # code is already in solution/ (the package is their directory); an expert solve.sh is used
    # as Harbor's entrypoint as it stands, otherwise a wrapper runs their entrypoint.
    ctx_a = build_track_a_context(ir)
    resp_a = backend.run(AgentRequest(role="track_a", task="produce solution/ (solve.sh + helpers)",
                                      context=ctx_a, allowed_outputs=["solution/*"]))
    for rel, content in resp_a.files.items():
        gen.write(rel, with_canary(rel, content, canary))
    if not resp_a.files and ir.reference_solution.entrypoint and ir.reference_solution.entrypoint != "solve.sh":
        gen.write("solution/solve.sh", render("common/solve.sh.j2", canary=canary,
                                              entrypoint=ir.reference_solution.entrypoint), mode=0o755)

    # ---- Track B: grader (never sees the reference solution)
    ctx_b = build_track_b_context(ir)
    resp_b = backend.run(AgentRequest(role="track_b", task="produce tests/ (grader) from the specification",
                                      context=ctx_b, allowed_outputs=["tests/*"]))
    for rel, content in resp_b.files.items():
        if rel == "tests/Dockerfile":
            continue  # owned by EnvBuilder
        gen.write(rel, with_canary(rel, content, canary))
    _write_grader(ir, profile, pkg, gen)

    # ---- manifest: ownership (generated files + hashes), protected set and its digests
    manifest = {"format": "node3-manifest/v1", "profile": profile.name, "ir_hash": cs.ir_hash,
                "markdown_frozen": profile.frozen_markdown, "protected": protected_paths(cs), "generated": {}}
    write_manifest(pkg, manifest, gen.files)
    manifest["protected_digests"] = protected_hashes(pkg)
    write_manifest(pkg, manifest, gen.files)
    return {"track_a_context": ctx_a, "track_b_context": ctx_b}


def _write_grader(ir: TaskSpecIR, profile: Profile, pkg: Path, gen: Generated) -> None:
    """Table grading: node3's grader and the compiled table. Expert pytest files: a runner around them.
    An expert test.sh needs nothing: it writes the reward itself."""
    script = ir.acceptance.script
    if script is not None and script.kind == "test_sh":
        return
    if script is not None:
        acceptance, grader = compile_script_acceptance(ir, profile), "grade_tests.py"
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
