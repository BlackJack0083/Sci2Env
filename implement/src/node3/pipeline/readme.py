"""README.md (public card) for the tbsci export. The sci2env profile writes no Markdown.

The README follows Terminal-Bench-Science's layout exactly: a managed header rendered
deterministically from task.toml (a port of tools/task-readme/generate.py, byte-identical
so ``generate.py --check`` passes), then exactly three authored sections: Difficulty,
Reference solution, Verification. Provenance, data hashes and calibration evidence never go
on the public card, because naming withheld material there points a searching agent at the
answer; they stay in the verification report.

managed_header is rewritten from harbor-framework/terminal-bench-science
(tools/task-readme/generate.py), Copyright 2026 Harbor Framework Team, Apache License 2.0
(LICENSE.tbs, docs/proposal-implement.md).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from node3.pipeline.render import render
from node3.profiles import Profile

TB_MARKER = ("<!-- Managed header -- regenerate with tools/task-readme/generate.py. "
             "Edit task.toml, not these lines. Content below END MANAGED HEADER is authored. -->")
END = "<!-- END MANAGED HEADER -->"
SECTION_CAPS = {"Difficulty": 600, "Reference solution": 300, "Verification": 700}


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _hours(value) -> str | None:
    if value is None:
        return None
    v = float(value)
    if v >= 1:
        return f"{v:g} hour" + ("" if v == 1 else "s")
    return f"{round(v * 60)} minutes"


def _duration(seconds) -> str | None:
    if not seconds:
        return None
    s = int(float(seconds))
    h, m = divmod(s // 60, 60)
    if h and m:
        return f"{h}h {m}m"
    return f"{h} hours" if h else f"{m} minutes"


def _authors_line(md: dict) -> str | None:
    names = [str(n).strip() for n in _as_list(md.get("author_name"))]
    if not names:
        return None
    emails = [str(e).strip() for e in _as_list(md.get("author_email"))]
    orgs = [str(o).strip() for o in _as_list(md.get("author_organization"))]

    def pick(seq, i):
        if i < len(seq):
            return seq[i]
        return seq[0] if len(seq) == 1 else ""

    parts = []
    for i, name in enumerate(names):
        org, email = pick(orgs, i), pick(emails, i)
        bit = name
        if org:
            bit += f" ({org})"
        if email:
            bit += f" — {email}"
        parts.append(bit)
    return "; ".join(parts)


def managed_header(toml_text: str, slug: str, canary: str, marker: str) -> str:
    """Same algorithm and output as TB-Science's tools/task-readme/generate.py::render."""
    data = tomllib.loads(toml_text)
    md, task = data.get("metadata", {}), data.get("task", {})
    rows: list[tuple[str, str]] = []
    author = _authors_line(md)
    if author:
        rows.append(("Author", author))
    vals = [str(v).strip() for v in _as_list(md.get("author_profile")) if str(v).strip()]
    if vals:
        rows.append(("Profile", ", ".join(vals)))
    taxonomy = " / ".join(str(md[k]).strip() for k in ("domain", "field", "subfield")
                          if md.get(k) and str(md[k]).strip())
    if taxonomy:
        rows.append(("Domain", taxonomy))
    tags = [str(t).strip() for t in _as_list(md.get("tags")) if str(t).strip()]
    if tags:
        rows.append(("Tags", " ".join(f"`{t}`" for t in tags)))
    est = _hours(md.get("expert_time_estimate_hours"))
    if est:
        rows.append(("Expert time estimate", est))
    agent = _duration(data.get("agent", {}).get("timeout_sec"))
    if agent:
        rows.append(("Agent budget", agent))
    env = data.get("environment", {})
    res = []
    if env.get("cpus"):
        res.append(f"{env['cpus']} CPU" + ("" if env["cpus"] == 1 else "s"))
    if env.get("memory_mb"):
        res.append(f"{float(env['memory_mb']) / 1024:g} GB RAM")
    if env.get("gpus"):
        gt = ", ".join(_as_list(env.get("gpu_types"))) or "unspecified"
        res.append(f"{env['gpus']}x GPU ({gt})")
    if res:
        rows.append(("Resources", " · ".join(res)))

    out = [f"<!-- {canary} -->", marker, "", f"# {slug}", ""]
    desc = str(task.get("description") or "").strip()
    if desc:
        out += [desc, ""]
    if rows:
        out += ["| | |", "|---|---|"]
        out += [f"| **{k}** | {v} |" for k, v in rows]
        out += [""]
    out += ["See [instruction.md](instruction.md) for the task as the agent receives "
            "it, and [task.toml](task.toml) for the full environment and verifier "
            "configuration.", ""]
    value = str(md.get("relevant_experience") or "").strip()
    if value:
        out += ["## Author's relevant experience", "", value, ""]
    out += [END]
    return "\n".join(out).rstrip() + "\n"


def _strip_heading(md: str) -> str:
    return re.sub(r"\A\s*#\s+[^\n]*\n", "", md or "").strip()


def _demote(md: str) -> str:
    """Authored prose may only use '### ' and deeper below the managed header."""
    return re.sub(r"(?m)^(#{1,2})(\s)", r"###\2", md)


def readme(pkg: Path, profile: Profile, ir, lang: str = "en") -> str:
    slug = pkg.name
    header = managed_header((pkg / "task.toml").read_text(encoding="utf-8"), slug, profile.canary or "", TB_MARKER)
    checks = [{"id": c.id, "kind": c.kind, "description": c.description,
               "tolerance_text": c.tolerance.describe(lang) if c.tolerance else "-",
               "rationale": c.rationale} for c in ir.acceptance.checks]
    body = render("common/README.md.j2",
                  difficulty=_demote(_strip_heading(ir.meta.difficulty_md)) or "(not provided)",
                  solution=_demote(_strip_heading(ir.reference_solution.method_md or ir.reference_solution.summary_md))
                  or "(not provided)",
                  verification=_demote(_strip_heading(ir.acceptance.verification_md)) or "(not provided)",
                  checks=checks, lang=lang)
    return header + "\n" + body.lstrip("\n").rstrip("\n") + "\n"
