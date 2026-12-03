"""Tiered repair (ARCHITECTURE §3.3).

1. A deterministic fixer registered for the failing ``rule_id``; otherwise
2. the ``repair`` role of the AgentBackend, with the context of the track that owns the file
   (solution/ -> Track A context, tests/ -> Track B context). The Mock backend never answers,
   so in the MVP this tier always ends in a NEEDS_ENGINEER ticket.

Every attempt is wrapped in the protected-set guard: digests of the compiled criteria, everything the
expert put into tests/ and the instruction body (and of every .md file when the profile freezes
Markdown) are taken before and after; any change rejects the attempt (files are restored) and
escalates. No fixer that edits Markdown runs under a Markdown-frozen profile.
Budget: at most 2 attempts per failure signature, 5 in total; a signature that comes back
after a fix escalates immediately.
"""

from __future__ import annotations

import re
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from node3.agents import AgentBackend, AgentRequest, OutputScopeError, enforce_scope
from node3.pipeline.render import SUFFIX_PARAGRAPH, sha256_bytes, with_canary
from node3.pipeline.synthesizer import protected_hashes
from node3.profiles import CTRF_PIN, PYTEST_PIN, Profile, instruction_suffix
from node3.schemas import Finding, RepairAttempt

FixerFn = Callable[[Path, Profile, list[Finding]], list[str]]
FIXERS: dict[str, FixerFn] = {}
DEBRIS = {".DS_Store", "__pycache__", ".ipynb_checkpoints", ".pytest_cache"}


def fixer(rule_id: str) -> Callable[[FixerFn], FixerFn]:
    def deco(fn: FixerFn) -> FixerFn:
        FIXERS[rule_id] = fn
        return fn

    return deco


def _rel(pkg: Path, path: str) -> str:
    try:
        return Path(path).resolve().relative_to(pkg.resolve()).as_posix()
    except ValueError:
        return path


@fixer("canary")
def fix_canary(pkg: Path, profile: Profile, findings: list[Finding]) -> list[str]:
    if not profile.canary:
        return []
    changed = []
    for f in findings:
        if "missing canary" not in f.message:
            continue
        rel = _rel(pkg, f.path)
        p = pkg / rel
        text = p.read_text(encoding="utf-8")
        new = with_canary(p.name if not p.name.startswith("Dockerfile") else "x.sh", text, profile.canary)
        if new != text:
            p.write_text(new, encoding="utf-8")
            changed.append(rel)
    return changed


@fixer("separate-verifier")
def fix_separate_verifier(pkg: Path, profile: Profile, findings: list[Finding]) -> list[str]:
    df = pkg / "tests" / "Dockerfile"
    if not df.is_file():
        return []
    text = df.read_text()
    orig = text
    for f in findings:
        m = re.search(r"needs 'RUN mkdir -p (\S+)'", f.message)
        if m:
            line = f"RUN mkdir -p {m.group(1)}\n"
            if re.search(r"(?m)^COPY \. /tests/", text):
                text = re.sub(r"(?m)^(COPY \. /tests/)", line + r"\1", text, count=1)
            else:
                text = text.rstrip("\n") + "\n" + line
        if "must COPY the tests directory" in f.message and "COPY . /tests/" not in text:
            text = text.rstrip("\n") + "\nCOPY . /tests/\n"
    if text != orig:
        df.write_text(text)
        return ["tests/Dockerfile"]
    return []


@fixer("instruction-suffix")
def fix_instruction_suffix(pkg: Path, profile: Profile, findings: list[Finding]) -> list[str]:
    if profile.frozen_markdown or not profile.suffix:
        return []
    p = pkg / "instruction.md"
    text = p.read_text(encoding="utf-8")
    toml = tomllib.loads((pkg / "task.toml").read_text(encoding="utf-8"))
    timeout = float(toml.get("agent", {}).get("timeout_sec", 0))
    paras = text.rstrip("\n").split("\n\n")
    while paras and SUFFIX_PARAGRAPH.match(paras[-1].strip()):
        paras.pop()
    body = "\n\n".join(paras).rstrip()
    new = body + "\n\n" + instruction_suffix(timeout) + "\n"
    if new != text:
        p.write_text(new, encoding="utf-8")
        return ["instruction.md"]
    return []


@fixer("dockerfile-platform")
def fix_platform(pkg: Path, profile: Profile, findings: list[Finding]) -> list[str]:
    changed = []
    for f in findings:
        rel = _rel(pkg, f.path)
        p = pkg / rel
        text = p.read_text()
        new = re.sub(r"(?mi)^(\s*FROM)\s+--platform=\S+", r"\1", text)
        if new != text:
            p.write_text(new)
            changed.append(rel)
    return changed


@fixer("task-structure")
def fix_structure(pkg: Path, profile: Profile, findings: list[Finding]) -> list[str]:
    changed = []
    for f in findings:
        if "debris" not in f.message:
            continue
        rel = _rel(pkg, f.path)
        parts = rel.split("/")
        for i, part in enumerate(parts):
            if part in DEBRIS:
                target = pkg / "/".join(parts[: i + 1])
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                elif target.exists():
                    target.unlink()
                changed.append("/".join(parts[: i + 1]))
                break
        else:
            if rel.endswith(".pyc") and (pkg / rel).exists():
                (pkg / rel).unlink()
                changed.append(rel)
    return sorted(set(changed))


@fixer("pytest-version")
def fix_pytest_version(pkg: Path, profile: Profile, findings: list[Finding]) -> list[str]:
    df = pkg / "tests" / "Dockerfile"
    text = df.read_text()
    new = text
    for pkg_name, pin in (("pytest-json-ctrf", CTRF_PIN), ("pytest", PYTEST_PIN)):
        # bare, ranged or wrongly pinned spellings -> the canonical pin (never inside a longer name)
        new = re.sub(rf"(?<![\w.-]){re.escape(pkg_name)}(?:\s*(?:==|>=|<=|~=|!=|>|<)\s*[\w.*]+)?(?![\w.-])",
                     f"{pkg_name}=={pin}", new)
    for pkg_name, pin in (("pytest", PYTEST_PIN), ("pytest-json-ctrf", CTRF_PIN)):
        if not re.search(rf"(?<![\w-]){re.escape(pkg_name)}=={re.escape(pin)}\b", new):
            new = re.sub(r"(?m)^(RUN pip install --no-cache-dir)", rf"\1 {pkg_name}=={pin}", new, count=1)
    if new != text:
        df.write_text(new)
        return ["tests/Dockerfile"]
    return []


# ------------------------------------------------------------------ the loop
@dataclass
class RepairBudget:
    total: int = 5
    per_signature: int = 2
    used: int = 0
    seen: dict[str, int] = field(default_factory=dict)

    def allow(self, signature: str) -> bool:
        return self.used < self.total and self.seen.get(signature, 0) < self.per_signature

    def spend(self, signature: str) -> None:
        self.used += 1
        self.seen[signature] = self.seen.get(signature, 0) + 1


def signature(gate: str, rule_id: str, paths: list[str]) -> str:
    return f"{gate}:{rule_id}:{','.join(sorted(set(paths)))}"


def digest(path: Path) -> str | None:
    return sha256_bytes(path.read_bytes()) if path.is_file() else None


def _snapshot(pkg: Path, rels: list[str]) -> dict[str, bytes | None]:
    return {r: ((pkg / r).read_bytes() if (pkg / r).is_file() else None) for r in rels}


def guarded(pkg: Path, attempt: int, gate: str, sig: str, name: str, apply: Callable[[], list[str]]) -> RepairAttempt:
    """Run one fix under the protected-set guard; restore protected files if it touched them."""
    before = protected_hashes(pkg)
    backup = _snapshot(pkg, list(before))
    try:
        changed = apply()
    except Exception as exc:  # a crashing fixer is a failed attempt, not a crash of the gate runner
        return RepairAttempt(attempt=attempt, gate=gate, signature=sig, fixer=name, outcome="no_fix",
                             note=f"fixer raised {exc!r}")
    after = protected_hashes(pkg)
    if after != before:
        for rel, data in backup.items():
            if data is not None:
                (pkg / rel).write_bytes(data)
        for rel in set(after) - set(before):
            (pkg / rel).unlink(missing_ok=True)
        touched = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        return RepairAttempt(attempt=attempt, gate=gate, signature=sig, fixer=name, files_changed=changed,
                             protected_set_intact=False, outcome="rejected",
                             note=f"touched the protected set ({', '.join(touched)}); restored")
    if not changed:
        return RepairAttempt(attempt=attempt, gate=gate, signature=sig, fixer=name, outcome="no_fix",
                             note="fixer made no change")
    return RepairAttempt(attempt=attempt, gate=gate, signature=sig, fixer=name, files_changed=changed,
                         digests={rel: digest(pkg / rel) for rel in changed}, outcome="applied")


def backend_repair(pkg: Path, backend: AgentBackend, attempt: int, gate: str, sig: str, owner: str,
                   context: dict, problem: str) -> RepairAttempt:
    """Tier 2: ask the backend for a patch of files owned by one track only."""
    allowed = ["solution/*"] if owner == "solution" else ["tests/*"]

    def apply() -> list[str]:
        req = AgentRequest(role="repair", task=problem, context=context, allowed_outputs=allowed)
        resp = backend.run(req)
        enforce_scope(req, resp)
        for rel, content in resp.files.items():
            if rel == "tests/Dockerfile":
                raise OutputScopeError("tests/Dockerfile is owned by EnvBuilder")
            (pkg / rel).parent.mkdir(parents=True, exist_ok=True)
            (pkg / rel).write_text(content)
        return sorted(resp.files)

    return guarded(pkg, attempt, gate, sig, f"backend:{backend.name}", apply)
