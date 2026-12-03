"""Shared rendering helpers (Jinja2 environment, canary injection, hashing)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

TEMPLATES = Path(__file__).resolve().parent.parent / "templates" / "harbor"
CANARY_PLACEHOLDER = "@@CANARY@@"
COMMENT_PREFIX = {".py": "# ", ".sh": "# ", ".toml": "# ", ".yaml": "# ", ".yml": "# ", ".txt": "# ",
                  ".cfg": "# ", ".ini": "; ", ".r": "# ", ".jl": "# ", ".m": "% "}
EXECUTABLE_SURFACE = ("task.toml", "instruction.md", "environment/", "solution/", "tests/")


def _num(v):
    f = float(v)
    return int(f) if f.is_integer() else f


def jinja_env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), undefined=StrictUndefined,
                      keep_trailing_newline=True, trim_blocks=True, lstrip_blocks=True)
    env.filters["toml"] = lambda s: json.dumps(str(s), ensure_ascii=False)
    env.filters["num"] = _num
    return env


def render(template: str, **ctx) -> str:
    return jinja_env().get_template(template).render(**ctx)


def with_canary(name: str, text: str, canary: str | None) -> str:
    """Replace the placeholder, or prepend a comment carrying the canary (after a shebang).
    Without a canary (sci2env) the placeholder line is dropped and nothing is added."""
    if not canary:
        return re.sub(r"(?m)^[^\n]*" + re.escape(CANARY_PLACEHOLDER) + r"[^\n]*\n", "", text)
    if CANARY_PLACEHOLDER in text:
        return text.replace(CANARY_PLACEHOLDER, canary)
    if canary in text:
        return text
    suffix = Path(name).suffix.lower()
    if suffix == ".md":
        return f"<!-- {canary} -->\n{text}"
    prefix = COMMENT_PREFIX.get(suffix)
    if prefix is None:
        return text  # json/csv/binary: no comment syntax
    line = f"{prefix}{canary}\n"
    if text.startswith("#!"):
        first, _, rest = text.partition("\n")
        return f"{first}\n{line}{rest}"
    return line + text


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tree_hashes(root: Path, prefixes: tuple[str, ...] | None = None) -> dict[str, str]:
    out = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if prefixes and not any(rel == pre or rel.startswith(pre) for pre in prefixes):
            continue
        out[rel] = sha256_bytes(p.read_bytes())
    return out


def package_hash(root: Path) -> str:
    hashes = tree_hashes(root, EXECUTABLE_SURFACE)
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


SUFFIX_PARAGRAPH = re.compile(r"^(You have \d+(?:\.\d+)? seconds|你有\s*\d+(?:\.\d+)?\s*秒)")


def instruction_body(text: str) -> str:
    """instruction.md without its trailing time-budget paragraph (the part a repair may rewrite)."""
    paras = text.rstrip("\n").split("\n\n")
    if paras and SUFFIX_PARAGRAPH.match(paras[-1].strip()):
        paras = paras[:-1]
    return "\n\n".join(paras).rstrip() + "\n"


def protected_digest(rel: str, data: bytes) -> str:
    """Digest used for the protected set: instruction.md is compared without its suffix paragraph."""
    if rel == "instruction.md":
        data = instruction_body(data.decode("utf-8", errors="replace")).encode()
    return sha256_bytes(data)
