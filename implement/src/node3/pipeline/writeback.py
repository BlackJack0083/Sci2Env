"""``node3 implement``: write a verified package back into the expert's task directory.

Sci2Env validates the PR's own task directory, and voids the proposal approval if any .md
file under it is added, changed, renamed or deleted. So the write-back copies only the
files node3 generated (all non-Markdown, listed with their hashes in the manifest) and
refuses, writing nothing, when

* a generated path is a .md file, or already exists in the task directory as something other
  than node3's own unmodified output (expert material is never overwritten);
* a file node3 generated earlier and no longer produces has been edited since (not deleted);
* the task directory plus the generated files would differ from the package that passed the
  gates (for example a repair touched an expert file), so what lands in the PR is exactly
  what was verified;
* the write-back would change 300 files or more: Sci2Env compares the approved commit with
  the PR head through GitHub's compare API, which lists at most 300 files, and treats a list
  that long as unverifiable, so the approval would be dropped and validation would never run
  (node3 packs the data to stay below that, see pipeline/archive.py; this is the safety net);
* a file it would write is larger than 100 MB, which GitHub does not accept.

After writing it checks that every .md file is byte-identical to before and that the task
directory now equals the verified package. Generated files that node3 no longer produces are
removed when unmodified, which keeps re-runs idempotent: a re-run on unchanged materials
changes nothing, so there is nothing to commit.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import NamedTuple

from node3.pipeline.archive import COMPARE_LIMIT, GITHUB_FILE_LIMIT
from node3.pipeline.names import MANIFEST
from node3.pipeline.render import sha256_bytes
from node3.pipeline.spec_compiler import IGNORED_NAMES, load_owned
from node3.pipeline.synthesizer import read_manifest


class WriteBackRefused(Exception):
    def __init__(self, problems: list[str], written: bool = False):
        super().__init__("; ".join(problems))
        self.problems = problems
        self.written = written  # files were already written when the problem showed


def snapshot(root: Path) -> dict[str, str]:
    """relpath -> sha256 of every file, skipping editor/runtime debris (never copied into a package)."""
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if p.is_file() and not any(part in IGNORED_NAMES for part in rel.parts):
            out[rel.as_posix()] = sha256_bytes(p.read_bytes())
    return out


def markdown(snap: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in snap.items() if k.lower().endswith(".md")}


def _exec_bits(p: Path) -> int:
    return p.stat().st_mode & 0o111 if p.is_file() else -1


class Plan(NamedTuple):
    write: list[str]         # node3's files to add or update (content or executable bit), manifest included
    remove: list[str]        # node3's earlier files it no longer produces
    problems: list[str]      # any problem refuses the whole write-back
    current: dict[str, str]  # snapshot of the task directory before writing
    staged: dict[str, str]   # snapshot of the verified package


def plan(staging: Path, task_dir: Path) -> Plan:
    gen = dict(read_manifest(staging).get("generated", {}))
    old = load_owned(task_dir)
    current, staged = snapshot(task_dir), snapshot(staging)
    problems = []
    for rel in sorted(gen):
        if rel.lower().endswith(".md"):
            problems.append(f"{rel}: node3 never writes Markdown into the task directory")
        elif (task_dir / rel).exists() and (rel not in old or current.get(rel) != old[rel]):
            problems.append(f"{rel}: already in the task directory and not node3's unmodified output")
    remove = sorted(rel for rel in old if rel not in gen and rel in current)
    problems += [f"{rel}: generated earlier but edited since; not removing it" for rel in remove if current[rel] != old[rel]]
    planned = {k: v for k, v in current.items() if k not in remove and k != MANIFEST}
    planned.update(gen)
    planned[MANIFEST] = staged.get(MANIFEST, "")
    diff = sorted(k for k in set(planned) | set(staged) if planned.get(k) != staged.get(k))
    if diff:
        problems.append("the verified package and the task directory differ outside node3's files: "
                        + ", ".join(diff[:12]) + (" ..." if len(diff) > 12 else ""))
    write = [rel for rel in sorted(gen) + [MANIFEST]
             if current.get(rel) != staged.get(rel) or _exec_bits(staging / rel) != _exec_bits(task_dir / rel)]
    if len(write) + len(remove) >= COMPARE_LIMIT:
        problems.append(f"the write-back would change {len(write) + len(remove)} files; Sci2Env cannot compare "
                        f"{COMPARE_LIMIT} or more against the approved commit and would drop the approval")
    problems += [f"{rel}: {size / 1048576:.0f} MB, GitHub does not accept files over 100 MB" for rel in write
                 if rel in staged and (size := (staging / rel).stat().st_size) > GITHUB_FILE_LIMIT]
    return Plan(write, remove, problems, current, staged)


def write_back(staging: Path, task_dir: Path) -> list[str]:
    """Copy node3's files from the verified package into task_dir. Returns what changed there:
    files added or updated, and removed ones prefixed with '-'. An empty list means the task
    directory already held the verified files. Raises WriteBackRefused, writing nothing, when
    the plan has problems."""
    staging, task_dir = staging.resolve(), task_dir.resolve()
    p = plan(staging, task_dir)
    if p.problems:
        raise WriteBackRefused(p.problems)
    for rel in p.write:
        dst = task_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(staging / rel, dst)
        shutil.copymode(staging / rel, dst)
    for rel in p.remove:
        (task_dir / rel).unlink()
        parent = (task_dir / rel).parent
        while parent != task_dir and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    after = snapshot(task_dir)
    if markdown(after) != markdown(p.current):  # cannot happen by construction; checked because it voids the approval
        raise AssertionError("write-back changed a Markdown file")
    if after != p.staged:
        raise WriteBackRefused(["after writing, the task directory differs from the verified package"], written=True)
    return [*p.write, *(f"-{rel}" for rel in p.remove)]
