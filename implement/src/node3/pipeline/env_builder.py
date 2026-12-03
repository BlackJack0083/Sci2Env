"""Stage 2 - EnvBuilder: CompiledSpec -> package = the expert's task directory + generated files.

The package starts as a copy of the expert's directory (minus node3's own earlier output),
because Sci2Env validates the PR's task directory in place: the expert material stays where
it is and node3 only adds runtime files. EnvBuilder generates task.toml,
environment/Dockerfile (solving image) and tests/Dockerfile (grading image), and copies
agent-visible data into the environment/ build context (Harbor builds the agent image from
environment/ only). Verifier-only data already inside tests/ stays where it is; anything else
is copied under tests/. Every file it writes is recorded in ``generated``, which becomes the
ownership list of the manifest. Too many copies for Sci2Env's comparison become one tar per folder
(pipeline/archive.py).

frozen_markdown (sci2env): no .md file is created, changed or deleted, so instruction.md
stays exactly as approved and .md files under data/ do not enter the image (audit A45). Nor does
anything whose name starts with ".git" (.gitkeep, .gitignore): Sci2Env refuses to publish such a
path, and it is repository housekeeping, not data (audit A55).
tbsci (an export, never written back): instruction.md gets the canary and the time-budget
sentence, README.md is rendered, root data/ and tools/ are dropped (their copies live in
environment/) and other root files move to authoring/provenance/.
"""

from __future__ import annotations

import posixpath
import shutil
from pathlib import Path

import yaml

from node3.pipeline.archive import file_mode, to_pack, write_tar
from node3.pipeline.names import COMPILED_IR, FIXED, MANIFEST, archive_name
from node3.pipeline.readme import readme
from node3.pipeline.render import render, with_canary
from node3.pipeline.spec_compiler import CompiledSpec, copied, iter_files, load_owned
from node3.profiles import CTRF_PIN, PYTEST_PIN, Profile, instruction_suffix

TEXT_SUFFIXES = {".py", ".sh", ".md", ".txt", ".toml", ".yaml", ".yml", ".r", ".jl", ".cfg", ".ini"}
TBSCI_ROOT = {"instruction.md", "task.toml", "environment", "solution", "tests", "README.md", "authoring"}
CANARY_SCOPE = ("authoring/", "solution/", "tests/")


def package_dir(cs: CompiledSpec, profile: Profile, out_root: Path) -> Path:
    meta = cs.ir.meta
    domain, field = meta.tbsci_pair() if profile.taxonomy == "tbsci" else (meta.domain, meta.field)
    return out_root / "tasks" / domain / field / meta.slug


class Generated:
    """Writes files into the package and remembers which ones node3 owns.

    node3 never replaces expert material. An expert's fixed-name file (names.FIXED) is kept and
    used as it is (``kept``); any other name already taken is a conflict, and the orchestrator
    stops before gating. ``rewrite=True`` is for the export, which rewrites on purpose (tbsci
    instruction.md, README.md, canary)."""

    def __init__(self, pkg: Path):
        self.pkg = pkg
        self.files: set[str] = set()
        self.kept: list[str] = []
        self.conflicts: list[str] = []

    def _claim(self, rel: str, rewrite: bool) -> Path:
        p = self.pkg / rel
        if p.exists() and rel not in self.files and not rewrite:
            self.conflicts.append(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.files.add(rel)
        return p

    def write(self, rel: str, text: str, mode: int | None = None, rewrite: bool = False) -> Path:
        if rel in FIXED and not rewrite and rel not in self.files and (self.pkg / rel).exists():
            self.kept.append(rel)
            return self.pkg / rel
        p = self._claim(rel, rewrite)
        p.write_text(text, encoding="utf-8")
        if mode is not None:
            p.chmod(mode)
        return p

    def copy(self, src: Path, rel: str) -> None:
        dst = self.pkg / rel
        if rel not in self.files and dst.is_file() and dst.read_bytes() == src.read_bytes():
            return  # the expert already put an identical copy there
        dst = self._claim(rel, False)
        shutil.copyfile(src, dst)
        dst.chmod(file_mode(src))  # a tool that can be run stays runnable in the image

    def pack(self, files: dict[str, Path], rel: str) -> None:
        write_tar(self._claim(rel, False), files)


def _copy_expert_tree(src: Path, pkg: Path) -> None:
    skip = set(load_owned(src)) | {MANIFEST}
    for f in iter_files(src):
        rel = f.relative_to(src).as_posix()
        if rel in skip:
            continue
        (pkg / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, pkg / rel)
        shutil.copymode(f, pkg / rel)


def _tbsci_export(pkg: Path, profile: Profile, gen: Generated) -> None:
    """Shape the overlay into a TB-Science package: TB root layout, canary everywhere it is checked."""
    for entry in sorted(pkg.iterdir()):
        if entry.name in TBSCI_ROOT or entry.name.startswith((".git", "LICENSE", "NOTICE")):
            continue
        if entry.name in ("data", "tools"):
            shutil.rmtree(entry)  # copied into environment/
        else:
            dst = pkg / "authoring" / "provenance" / entry.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), dst)
    for f in iter_files(pkg):
        rel = f.relative_to(pkg).as_posix()
        if rel.startswith(CANARY_SCOPE) and f.suffix.lower() in TEXT_SUFFIXES:
            try:
                text = f.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            new = with_canary(rel, text, profile.canary)
            if new != text:
                gen.write(rel, new, rewrite=True)


def build_environment(cs: CompiledSpec, profile: Profile, out_root: Path) -> tuple[Path, Generated]:
    """Returns the package directory and the record of what node3 generated in it."""
    ir, src = cs.ir, cs.source_dir
    pkg = package_dir(cs, profile, out_root)
    if pkg.exists():
        shutil.rmtree(pkg)
    pkg.mkdir(parents=True)
    _copy_expert_tree(src, pkg)
    gen = Generated(pkg)
    canary = profile.canary
    meta, env = ir.meta, ir.environment

    # --- data placement by visibility
    agent = []  # (data item, name under environment/, its files)
    for d in env.data:
        source = src / d.source
        if d.visibility == "agent":
            agent.append((d, posixpath.basename(d.source.rstrip("/")), {
                f.relative_to(source).as_posix(): f for f in iter_files(source)
                if copied(f.relative_to(source), profile)}))  # audits A45 and A55
        elif d.visibility == "verifier":
            rel = d.target.lstrip("/")  # /tests/x -> tests/x (the verifier image is built from tests/)
            files = [source] if source.is_file() else iter_files(source)
            for f in files:  # material already in place (e.g. tests/reference/) is identical and stays as it is
                gen.copy(f, rel if source.is_file() else posixpath.join(rel, f.relative_to(source).as_posix()))
    to_add = {context: sum(not (pkg / "environment" / context / rel).exists() for rel in files)
              for _, context, files in agent}
    packed = to_pack(to_add, pkg / "environment") if profile.frozen_markdown else set()
    agent_data = []
    for d, context, files in agent:
        is_dir = (src / d.source).is_dir()
        if context in packed:
            archive = archive_name(context)
            gen.pack(files, archive)
            agent_data.append({"op": "ADD", "context": posixpath.basename(archive), "target": d.target})
            continue
        for rel, f in files.items():
            gen.copy(f, posixpath.join("environment", context, rel) if is_dir else f"environment/{context}")
        agent_data.append({"op": "COPY", "context": context + ("/" if is_dir else ""), "target": d.target})

    # --- the two images
    res = env.resources
    vres = env.verifier.resources or res
    output_dirs = sorted({posixpath.dirname(a.path) for a in ir.deliverables.artifacts})
    agent_pins = [f"{k}=={v}" for k, v in sorted(env.pip.items())]
    verifier_pins = [f"pytest=={PYTEST_PIN}", f"pytest-json-ctrf=={CTRF_PIN}"] + [
        f"{k}=={v}" for k, v in sorted(env.verifier.pip.items())]
    gen.write("environment/Dockerfile", render(
        "archetype_a/environment/Dockerfile.j2", canary=canary, slug=meta.slug, base_image=env.base_image,
        apt=env.apt, pip=agent_pins, workdir=env.workdir, agent_data=agent_data, output_dirs=output_dirs))
    gen.write("tests/Dockerfile", render(
        "archetype_a/tests/Dockerfile.j2", canary=canary, slug=meta.slug, base_image=env.base_image,
        apt=env.verifier.apt, pip=verifier_pins, artifact_parents=output_dirs))

    # --- task.toml (+ instruction.md and README.md for the tbsci export only)
    domain, field = meta.tbsci_pair() if profile.taxonomy == "tbsci" else (meta.domain, meta.field)
    agent_timeout = profile.fixed_agent_timeout or ir.deliverables.agent_timeout_sec
    gen.write("task.toml", render(
        "common/task.toml.j2", canary=canary, artifacts=[a.path for a in ir.deliverables.artifacts],
        task_name=f"{profile.task_name_prefix}/{meta.slug}", meta=meta, domain=domain, field=field,
        hub=profile.hub_metadata, verifier_timeout=env.verifier.timeout_sec, vres=vres,
        agent_timeout=agent_timeout, res=res,
        agent_network="public" if profile.require_agent_public else env.agent_network))
    if not profile.frozen_markdown:
        body = ir.deliverables.instruction_md.strip()
        gen.write("instruction.md", render(
            "common/instruction.md.j2", canary=canary, body=body,
            suffix=instruction_suffix(agent_timeout) if profile.suffix else "").rstrip("\n") + "\n", rewrite=True)
    if profile.hub_metadata:
        gen.write("README.md", readme(pkg, profile, ir), rewrite=True)

    # --- provenance: the compiled IR (never enters an image)
    stamp = f"# {canary}\n" if canary else ""
    gen.write(COMPILED_IR, stamp + yaml.safe_dump(ir.model_dump(mode="json"), sort_keys=False, allow_unicode=True))
    if profile.name == "tbsci":
        _tbsci_export(pkg, profile, gen)
    return pkg, gen
