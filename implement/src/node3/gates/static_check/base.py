from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from node3.profiles import Profile
from node3.schemas import Finding

RuleFn = Callable[["TaskPackage"], list[Finding]]
RULES: dict[str, RuleFn] = {}


def rule(rule_id: str) -> Callable[[RuleFn], RuleFn]:
    def deco(fn: RuleFn) -> RuleFn:
        RULES[rule_id] = fn
        return fn

    return deco


@dataclass
class TaskPackage:
    root: Path
    profile: Profile
    toml: dict = field(default_factory=dict)
    toml_error: str | None = None

    @classmethod
    def load(cls, root: Path, profile: Profile) -> "TaskPackage":
        pkg = cls(root=root, profile=profile)
        try:
            pkg.toml = tomllib.loads((root / "task.toml").read_text(encoding="utf-8"))
        except FileNotFoundError:
            pkg.toml_error = "task.toml not found"
        except Exception as exc:
            pkg.toml_error = f"task.toml does not parse: {exc}"
        return pkg

    def read(self, rel: str) -> str | None:
        p = self.root / rel
        try:
            return p.read_text(encoding="utf-8") if p.is_file() else None
        except UnicodeDecodeError:
            return None

    def files(self, prefix: str = "") -> list[str]:
        base = self.root / prefix if prefix else self.root
        if not base.exists():
            return []
        return sorted(p.relative_to(self.root).as_posix() for p in base.rglob("*") if p.is_file())

    def dockerfiles(self) -> list[str]:
        return [f for f in self.files() if f.rsplit("/", 1)[-1].startswith("Dockerfile")]

    def table(self, *keys: str) -> dict | None:
        cur = self.toml
        for k in keys:
            if not isinstance(cur, dict) or k not in cur:
                return None
            cur = cur[k]
        return cur if isinstance(cur, dict) else None

    def fail(self, rule_id: str, rel: str, msg: str) -> Finding:
        return Finding(rule_id=rule_id, level="FAIL", path=str(self.root / rel) if rel else str(self.root), message=msg)

    def warn(self, rule_id: str, rel: str, msg: str) -> Finding:
        return Finding(rule_id=rule_id, level="WARN", path=str(self.root / rel) if rel else str(self.root), message=msg)
