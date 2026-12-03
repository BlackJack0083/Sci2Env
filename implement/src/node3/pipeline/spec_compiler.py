"""Stage 1 - SpecCompiler: expert task directory (or task_spec.yaml) -> CompiledSpec + ambiguity audit.

Accepted inputs
  * an expert task directory in the layout of the data-collection brief and of Sci2Env
    (``tasks/<domain>/<field>/<task>/`` with instruction.md, environment/env_requirements.md,
    data/, tools/, solution/{solution.md, solve.py, expected/}, tests/{verification.md,
    reference/, examples/}, authoring/). Classification comes from the path, title and
    description from instruction.md, authors from ``## Author Information``; an optional
    proposal.yaml completes or overrides the metadata. Structured fields are extracted
    deterministically; anything that needs language understanding goes through the
    AgentBackend (``spec_extract``), and a missing answer becomes a blocker for a human.
    Files node3 generated on an earlier run (listed in the manifest) are not inputs;
  * a task_spec.yaml that already is a Task Spec IR.

How a hand-in is judged, in this order: the expert's own script (tests/test.sh, else
tests/test_*.py), else the tolerance table in verification.md, else nothing yet, and then it is
the project team that has to write the script (finding A39, owner "engineer"), not the expert.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError

from node3 import taxonomy
from node3.agents import AgentBackend, AgentRequest, MockBackend, can
from node3.pipeline.generate import ask, check_environment, environment_request
from node3.pipeline.names import CHECKS, MANIFEST, SOLVER
from node3.profiles import Profile, has_cjk
from node3.schemas import AuditFinding, TaskSpecIR

IGNORED_NAMES = {"__pycache__", ".DS_Store", ".ipynb_checkpoints", ".pytest_cache"}
GRADER_VOICE = re.compile(r"\b(reward|grader|pytest|unit tests?|test cases?)\b|评分器", re.I)
# ASCII only: Chinese text often touches a path without a space ("写入/root/results/a.csv，其中…")
ABS_PATH_RE = re.compile(r"(?<![\w.~}])(/(?:[\w.<>\-]+/)*[\w.<>\-]+/?)", re.ASCII)
URL_RE = re.compile(r"\bhttps?://[^\s)>\"'`，。；）]+")
SYSTEM_PATHS = ("/usr/", "/bin/", "/sbin/", "/etc/", "/dev/", "/proc/", "/sys/", "/lib/", "/lib64/", "/opt/",
                "/var/", "/tests/", "/solution/", "/logs/")
# a file name on its own (no folder in front), of a kind a solver hands in
FILE_NAME = re.compile(r"(?<![\w/.\-])([A-Za-z0-9][\w\-]*\.(?:json|csv|tsv|txt|npy|npz|ya?ml|h5|hdf5|parquet|dat|fits|xml|nc))(?![\w/])",
                       re.ASCII)
HAND_IN = re.compile(r"交付|提交|输出|写入|写到|保存|生成|产出|deliver|submit|hand in|output|write|save|produce", re.I)
CODE_SUFFIXES = (".py", ".sh", ".r", ".jl")
MATERIAL_DIRS = ("reference", "examples", "expected", "data")  # folders of tests/ that hold material, not graders
DELIVERABLE_CODE = (".py", ".sh", ".r", ".jl", ".ipynb", ".c", ".cpp", ".f90", ".m", ".so")


class SpecError(Exception):
    """The submission cannot be turned into a valid IR (findings explain why)."""

    def __init__(self, findings: list[AuditFinding]):
        super().__init__("; ".join(f.message for f in findings))
        self.findings = findings


@dataclass
class CompiledSpec:
    ir: TaskSpecIR
    source_dir: Path
    audit: list[AuditFinding] = field(default_factory=list)
    ir_hash: str = ""
    answers: dict = field(default_factory=dict)  # what a model was asked for this task (pipeline/generate.py)

    @property
    def blockers(self) -> list[AuditFinding]:
        return [f for f in self.audit if f.severity == "blocker"]


# ------------------------------------------------------------------ helpers
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copied(rel: Path, profile: Profile) -> bool:
    """Does this file of data/ or tools/ get a copy in the solver's image? Not a .md file when Markdown is
    frozen (a new .md would void the approval), and never a name that starts with ".git"."""
    if any(part.startswith(".git") for part in rel.parts):
        return False
    return not (profile.frozen_markdown and rel.suffix.lower() == ".md")


def iter_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and not any(part in IGNORED_NAMES for part in p.relative_to(root).parts):
            out.append(p)
    return out


def md_tables(text: str) -> dict[str, list[dict[str, str]]]:
    """Map '## heading' -> rows of the first pipe table under it."""
    tables: dict[str, list[dict[str, str]]] = {}
    heading, lines = None, text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if m:
            heading = m.group(1).strip()
        elif line.strip().startswith("|") and heading and heading not in tables:
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            cells = [[c.strip() for c in row.strip("|").split("|")] for row in block]
            if len(cells) >= 2:
                head = [h.lower() for h in cells[0]]
                body = [r for r in cells[1:] if not all(re.fullmatch(r":?-{2,}:?", c) for c in r if c)]
                tables[heading] = [dict(zip(head, r)) for r in body]
            continue
        i += 1
    return tables


def find_table(tables: dict[str, list[dict[str, str]]], *keywords: str) -> list[dict[str, str]] | None:
    for heading, rows in tables.items():
        if any(k.lower() in heading.lower() for k in keywords):
            return rows
    return None


def parse_number(text: str) -> float:
    text = text.strip()
    if text.endswith("%"):
        return float(text[:-1]) / 100.0
    return float(text)


def parse_tolerance(text: str) -> dict:
    """'rel 0.006' | 'abs 0.01' | 'rel 0.05 or abs 0.0003' | '<1%' -> Tolerance dict."""
    t = text.strip().lower().replace("≤", "").replace("<=", "").replace("<", "")
    m = re.fullmatch(r"rel\s+([\d.eE+-]+%?)\s+or\s+abs\s+([\d.eE+-]+%?)", t)
    if m:
        return {"mode": "rel_or_abs", "rel": parse_number(m.group(1)), "abs": parse_number(m.group(2))}
    m = re.fullmatch(r"(rel|abs)\s+([\d.eE+-]+%?)", t)
    if m:
        return {"mode": m.group(1), "value": parse_number(m.group(2))}
    m = re.fullmatch(r"([\d.eE+-]+)%", t)
    if m:
        return {"mode": "rel", "value": float(m.group(1)) / 100.0}
    raise ValueError(f"cannot parse tolerance {text!r} (expected 'rel X', 'abs X' or 'rel X or abs Y')")


# a list item that can only be meant as a package: a bare name, or a name and a version not written name==version
BARE_PACKAGE = re.compile(r"^(?!(?:none|n/?a|no|yes)$)[A-Za-z0-9][\w.\-\[\]]*(?:\s*[=:：@(（]?\s*v?\d[\w.]*[)）]?)?$", re.I | re.ASCII)


def parse_env_requirements(text: str) -> tuple[dict[str, str], list[str], str | None, list[str], list[str]]:
    """-> exact pins, apt packages, base image, packages without an exact version, packages nobody could read."""
    pins, apt, base, unpinned, unread = {}, [], None, [], []
    for line in text.splitlines():
        s = line.strip().strip("-*").strip().strip("`")
        m = re.match(r"(?i)^(?:base image|基础镜像)\s*[:：]\s*`?([\w./:@-]+)`?", s)
        if m:
            base = m.group(1)
            continue
        m = re.match(r"(?i)^python\s*[:：=]*\s*(3\.\d+)(?:\.\d+)?$", s)
        if m:
            base = base or f"python:{m.group(1)}-slim"
            continue
        m = re.match(r"(?i)^apt\s*[:：]\s*(.+)$", s)
        if m:
            apt.extend(p for p in re.split(r"[\s,，、]+", m.group(1)) if p)
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._\-\[\]]*)\s*==\s*([\w.+!-]+)$", s)
        if m:
            pins[m.group(1)] = m.group(2)
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._\-]*)\s*(>=|<=|~=|>|<)\s*[\w.]+$", s)
        if m:
            unpinned.append(m.group(1))
        elif re.match(r"^\s*([-*+]|\d+[.)])\s+\S", line) and BARE_PACKAGE.match(re.sub(r"^\d+[.)]\s+", "", s)):
            unread.append(re.sub(r"^\d+[.)]\s+", "", s))
    if base is None:  # "Python 3.12" somewhere in a sentence, and only one version in the whole text
        versions = set(re.findall(r"(?i)\bpython\s*[:：=]?\s*v?(3\.\d{1,2})(?![\d])", text))
        if len(versions) == 1:
            base = f"python:{versions.pop()}-slim"
    return pins, apt, base, unpinned, unread


_CJK_OR_FULLWIDTH = "\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef"
_FOLD_SPACE = re.compile(rf"(?<=[{_CJK_OR_FULLWIDTH}]) (?=[{_CJK_OR_FULLWIDTH}])")


_TOL_WORDS = re.compile(r"误差|容差|精度|偏差|以内|之内|不超过|不大于|允许|门限|阈值|±|\+/-|"
                        r"toleran|within|accura|error|precision|deviat|threshold", re.I)


def mentions_threshold(instr: str, value: float) -> bool:
    """A tolerance value counts as disclosed only where it is a number of its own, next to words about
    error or tolerance: the 1 in ``1.380649e-23`` or in "transmission coefficient 1" is no leak."""
    for text in (f"{value:g}", f"{value * 100:g}%"):
        for m in re.finditer(rf"(?<![A-Za-z0-9_.]){re.escape(text)}(?!\d|\.\d|[eE][-+]?\d)", instr):
            if _TOL_WORDS.search(instr[max(0, m.start() - 40): m.end() + 40]):
                return True
    return False


def unfold_cjk(value):
    """YAML folded scalars (>-) join wrapped lines with a space, which is right for English and wrong
    for Chinese: drop a single space that sits between two CJK characters or full-width marks, in
    every string of a parsed YAML value (authors' entries are nested)."""
    if isinstance(value, str):
        return _FOLD_SPACE.sub("", value)
    if isinstance(value, list):
        return [unfold_cjk(v) for v in value]
    if isinstance(value, dict):
        return {k: unfold_cjk(v) for k, v in value.items()}
    return value


def absolute_paths(text: str) -> list[str]:
    """Absolute paths named in a text. URLs are not paths, and the full stop of a sentence is not part of one."""
    return [m.rstrip(".") for m in ABS_PATH_RE.findall(URL_RE.sub(" ", text))]


def infer_deliverables(instruction: str, inputs: list[str]) -> list[str]:
    """Files the solver must hand in, as the instruction names them: absolute paths with a file extension
    that are neither inputs nor system paths (script grading: any format, one or more files)."""
    out: list[str] = []
    for p in absolute_paths(instruction):
        name = p.rsplit("/", 1)[-1]
        if not re.fullmatch(r"[\w\-.]*[\w\-]\.[A-Za-z]\w*", name) or "<" in p or p in out:
            continue
        if not p.startswith(SYSTEM_PATHS) and not any(p.startswith(t) for t in inputs):
            out.append(p)
    return out


def named_deliverables(instruction: str, input_names: set[str]) -> list[str]:
    """File names the instruction asks for without saying where (``交付 result.json``): first in the lines
    about handing in, else anywhere. Names of input files are not hand-ins."""
    lines = URL_RE.sub(" ", instruction).splitlines()
    for scope in ([ln for ln in lines if HAND_IN.search(ln)], lines):
        names = [m.group(1) for ln in scope for m in FILE_NAME.finditer(ln)]
        names = [n for n in dict.fromkeys(names) if n not in input_names]
        if names:
            return names
    return []


def find_grader(root: Path) -> tuple[str | None, list[str], list[str]]:
    """The expert's own grading script: (kind, files to run, other scripts that nothing would run).
    tests/test.sh is used as it stands; otherwise pytest runs test_*.py / *_test.py."""
    scripts = [f for f in (p.relative_to(root).as_posix() for p in expert_files(root, "tests"))
               if f.lower().endswith(CODE_SUFFIXES) and f.split("/")[1] not in MATERIAL_DIRS]
    if "tests/test.sh" in scripts:
        return "test_sh", ["tests/test.sh"], []
    tests = [f for f in scripts if re.fullmatch(r"(test_.*|.*_test)\.py", f.rsplit("/", 1)[-1])]
    if tests:
        return "pytest", tests, []
    return None, [], [f for f in scripts if f.rsplit("/", 1)[-1] not in ("conftest.py", "__init__.py")]


def example_dirs(root: Path) -> list[dict]:
    """tests/examples/pass/* and fail/* (or positive/* and negative/*): one hand-in each (a file, or a folder
    when the task has several deliverables). Script grading accepts these instead of the examples table."""
    out = []
    for folder, expect in (("pass", "pass"), ("positive", "pass"), ("fail", "fail"), ("negative", "fail")):
        base = root / "tests" / "examples" / folder
        for p in sorted(base.iterdir()) if base.is_dir() else []:
            if p.name in IGNORED_NAMES or (p.is_file() and p.suffix.lower() == ".md"):
                continue
            out.append({"id": f"{expect}_{re.sub(r'[^A-Za-z0-9]+', '_', p.stem).strip('_').lower() or 'x'}",
                        "path": p.relative_to(root).as_posix(), "expect": expect})
    seen: dict[str, int] = {}
    for row in out:  # two names that differ only in punctuation still need two ids
        seen[row["id"]] = seen.get(row["id"], 0) + 1
        if seen[row["id"]] > 1:
            row["id"] += f"_{seen[row['id']]}"
    return out


def read_csv_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [r for r in csv.reader(fh) if any(c.strip() for c in r)]
    return [c.strip() for c in rows[0]], rows[1:]


def no_deliverable(found: list[str]) -> AuditFinding:
    seen = f"现在找到 {len(found)} 个：{', '.join(found)}" if found else "现在一个也没找到"
    return AuditFinding(code="A21", severity="blocker", field="instruction.md",
                        message=f"题面里看不出要交哪个文件：请写出它的完整路径，例如 /root/results/answer.csv（{seen}）")


def infer_artifact(truth_path: Path, instruction: str, expected_name: str | None,
                   data_targets: list[str]) -> tuple[dict | None, list[AuditFinding]]:
    findings: list[AuditFinding] = []
    header, rows = read_csv_rows(truth_path)

    def numeric(col: int) -> bool:
        try:
            for r in rows:
                float(r[col])
            return bool(rows)
        except (ValueError, IndexError):
            return False

    # A long table has string/integer keys and one measured value. Several columns with decimals mean a
    # wide table (sample_id, f0_hz, zeta): taking the last one as "the value" would turn the others into
    # exact-match keys and fail every submission, so say what is wrong instead.
    float_cols = [header[i] for i in range(len(header))
                  if numeric(i) and any(not float(r[i]).is_integer() for r in rows)]
    if len(float_cols) > 1:
        return None, [AuditFinding(code="A41", severity="blocker", field="tests/reference",
                                   message=f"标准答案表有好几个带小数的列（{', '.join(float_cols)}）。"
                                           "目前只支持一行一个数的表：几列说明“是哪一个”，一列是数值"
                                           "（例如 sample_id, parameter, value）")]
    value_idx = max((i for i in range(len(header)) if numeric(i)), default=None)
    if value_idx is None:
        return None, [AuditFinding(code="A20", severity="blocker", field="tests/reference",
                                   message="标准答案表里没有数值列，看不出要比较哪个数")]
    key = [h for i, h in enumerate(header) if i != value_idx]
    columns = []
    for i, h in enumerate(header):
        col: dict = {"name": h, "dtype": "float" if i == value_idx else "str"}
        values = sorted({r[i].strip() for r in rows})
        if i != value_idx and i != 0 and len(values) <= 30:
            col["enum"] = values
        columns.append(col)
    candidates = [p for p in absolute_paths(instruction)
                  if p.endswith(".csv") and not any(p.startswith(t) for t in data_targets)]
    if expected_name:
        named = [p for p in candidates if p.rsplit("/", 1)[-1] == expected_name]
        candidates = named or candidates
    candidates = sorted(set(candidates))
    if len(candidates) != 1:
        findings.append(no_deliverable(candidates))
        return None, findings
    return {"path": candidates[0], "format": "csv", "columns": columns, "key": key,
            "value_column": header[value_idx]}, findings


def detect_provenance(text: str, root: Path | None = None, declared: str | None = None) -> str | None:
    """Declared in proposal.yaml (truth_provenance) > stated in verification.md > a generator script."""
    if declared:
        return declared
    low = text.lower()
    if "oracle" in low or "参考解输出" in text:
        return "oracle_derived_disclosed"
    if "generator" in low or "生成器" in text:
        return "generator"
    if "measured" in low or "external" in low or "实测" in text:
        return "external"
    if "annotat" in low or "标注" in text:
        return "expert_annotation"
    prov = root / "authoring" / "provenance" if root is not None else None
    if prov is not None and prov.is_dir() and any(
            p.name.startswith(("generate", "gen_", "make_data")) for p in iter_files(prov)):
        return "generator"
    return None


# ------------------------------------------------------------------ intake
AUTHOR_SECTION = re.compile(r"(?im)^## Author Information.*?(?=^##|\Z)", re.S)  # Sci2Env's own pattern
AUTHOR_KEYS = {"name": ("name", "姓名", "作者"), "email": ("email", "e-mail", "邮箱"),
               "organization": ("organization", "organisation", "affiliation", "institution", "单位", "机构"),
               "profile": ("profile", "homepage", "url", "主页", "个人主页")}


def load_owned(root: Path) -> dict[str, str]:
    """Files node3 generated in this directory on an earlier run (relpath -> sha256 at write time)."""
    try:
        return dict(json.loads((root / MANIFEST).read_text(encoding="utf-8")).get("generated", {}))
    except (OSError, ValueError, AttributeError):
        return {}


def expert_files(root: Path, sub: str = "") -> list[Path]:
    """iter_files minus node3's own output (the manifest and every file it lists as generated)."""
    base = root / sub if sub else root
    if not base.exists():
        return []
    skip = set(load_owned(root)) | {MANIFEST}
    return [p for p in iter_files(base) if p.relative_to(root).as_posix() not in skip]


def _resolved(domain, field_) -> tuple[str, str]:
    try:
        d = taxonomy.resolve_domain(str(domain))
        return d, taxonomy.resolve_field(d, str(field_))
    except ValueError:
        return str(domain), str(field_)


def path_classification(root: Path) -> tuple[str, str] | None:
    """Sci2Env reads the classification from the path: tasks/<domain>/<field>/<task>."""
    parts = root.resolve().parts
    return (parts[-3], parts[-2]) if len(parts) >= 4 and parts[-4] == "tasks" else None


def parse_authors(text: str) -> list[dict[str, str]]:
    """``## Author Information`` (free-form in Sci2Env) -> author dicts; best effort."""
    m = AUTHOR_SECTION.search(text)
    if not m:
        return []
    authors: list[dict[str, str]] = []
    loose: list[str] = []
    for raw in m.group(0).splitlines()[1:]:
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s*", "", raw).replace("**", "").strip()
        if not line:
            continue
        kv = re.match(r"^([^:：]{1,40}?)\s*[:：]\s*(.*)$", line)
        key = kv.group(1).strip().lower() if kv else ""
        field_name = next((k for k, names in AUTHOR_KEYS.items() if key in names), None)
        if field_name is None:
            loose.append(line)
            continue
        if field_name == "name" or not authors:
            authors.append({})
        authors[-1][field_name] = kv.group(2).strip()
    if not authors and loose:
        authors = [{"name": loose[0]}]
    return [a for a in authors if a.get("name")]


def first_paragraph(text: str, limit: int = 300) -> str:
    for para in re.split(r"\n\s*\n", re.sub(r"<!--.*?-->", "", text, flags=re.S)):
        p = para.strip()
        if not p or p.startswith(("#", "|", "```", "~~~", "-", "*", ">")):
            continue
        p = re.sub(r"\s+", " ", p)
        return p if len(p) <= limit else p[: limit - 1].rstrip() + "…"
    return ""


def intake_submission(root: Path, backend: AgentBackend, answers: dict | None = None,
                      *, reviewed_markdown: bool = False) -> tuple[dict, list[AuditFinding]]:
    """Expert task directory (Sci2Env / data-collection layout) -> IR dict (+ findings).

    Metadata comes from the path (tasks/<domain>/<field>/<task>), instruction.md and the
    ``## Author Information`` section of the proposal Markdown; an optional proposal.yaml
    (not Markdown, so it can be added after approval) overrides or completes it.

    Where the expert said what is wanted and only code is missing (a grader for the criteria in
    verification.md, a program for the method in solution.md, wrong examples), a backend that can write
    it is noted in the IR and the task goes on; without one, that is a job for the project team."""
    f: list[AuditFinding] = []
    answers = {} if answers is None else answers

    def blocker(code: str, msg: str, fld: str = "", owner: str = "expert") -> None:
        f.append(AuditFinding(code=code, severity="blocker", message=msg, field=fld, owner=owner))

    def warning(code: str, msg: str, fld: str = "", owner: str = "expert") -> None:
        f.append(AuditFinding(code=code, severity="warning", message=msg, field=fld, owner=owner))

    def read(rel: str) -> str:
        path = root / rel
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    try:
        proposal = {} if reviewed_markdown else unfold_cjk(yaml.safe_load(read("proposal.yaml")) or {})
        if not isinstance(proposal, dict):
            raise ValueError("应为“字段: 内容”的形式")
    except (yaml.YAMLError, ValueError) as exc:
        blocker("A51", f"proposal.yaml 读不懂：{str(exc)[:200]}", "proposal.yaml")
        proposal = {}
    instruction = read("instruction.md")
    if not instruction.strip():
        blocker("A31", "缺少 instruction.md（题面）", "instruction.md")

    # ① meta: path first (Sci2Env's source of truth), proposal.yaml may complete it
    where = path_classification(root)
    domain, field_ = proposal.get("domain", ""), proposal.get("field", "")
    if where:
        if (domain or field_) and _resolved(domain, field_) != where:
            blocker("A46", f"proposal.yaml 写的学科 {domain}/{field_} 和任务路径 {where[0]}/{where[1]} 不一致"
                           "（以路径为准）", "proposal.yaml")
        domain, field_ = where
        if proposal.get("task_name") and proposal["task_name"] != root.name:
            blocker("A46", f"proposal.yaml 的 task_name {proposal['task_name']!r} 和文件夹名 {root.name!r} 不一致", "proposal.yaml")
    elif not (domain and field_):
        blocker("A30", "看不出学科：任务文件夹应放在 tasks/大类/学科/题名/ 下，或在 proposal.yaml 里写 domain 和 field",
                "path")
    docs = [instruction] + [p.read_text(encoding="utf-8", errors="replace") for p in expert_files(root)
                            if p.suffix.lower() == ".md" and p != root / "instruction.md"]
    authors = proposal.get("authors") or next((a for a in map(parse_authors, docs) if a), [])
    if AUTHOR_SECTION.search(instruction):
        warning("A44", "instruction.md 里有 ## Author Information：做题的 AI 会读到作者信息。"
                       "建议移到别的 .md 文件（改 Markdown 需要重新送审）", "instruction.md")
    title = proposal.get("title") or next((m.group(1).strip() for m in [re.search(r"(?m)^#\s+(.+)$", instruction)] if m),
                                          root.name)

    # ② environment
    env_text = read("environment/env_requirements.md")
    pins, apt, base, unpinned, unread = parse_env_requirements(env_text)
    for pkg in unpinned:
        blocker("A32", f"env_requirements.md 里 {pkg} 没写准确版本，请写成 {pkg}==版本号", "environment")
    if env_text.strip() and not pins and not apt:
        if can(backend, "environment"):
            answer = ask(backend, environment_request(env_text), check_environment(env_text), answers, root).data
            pins, apt = dict(answer.get("pip", {})), list(answer.get("apt", []))
            if pins or apt:
                chosen = "、".join([f"{k}=={v}" for k, v in sorted(pins.items())] + [f"apt: {a}" for a in apt])
                warning("A33", f"env_requirements.md 没有写准确版本：按模型从文字里读出的装（{chosen}）。"
                               "版本不合适的话，请写成 包名==版本号", "environment", owner="engineer")
        if not pins and not apt:
            warning("A33", "env_requirements.md 里没认出任何要装的软件（Python 包请写成 包名==版本号，系统软件请写成 apt: 名字）",
                    "environment")
    elif unread:
        warning("A33", "env_requirements.md 里这几项没写准确版本，不会装进环境：" + "、".join(unread[:8])
                + ("……" if len(unread) > 8 else "") + "（Python 包请写成 包名==版本号，系统软件请写成 apt: 名字）", "environment")
    workdir = "/root"
    data: list[dict] = []
    data_target = workdir + "/data/"
    if (root / "data").is_dir():
        rels = [p.relative_to(root / "data").as_posix() for p in iter_files(root / "data")]
        dirs = {p[: -len(r)] for p in absolute_paths(instruction) for r in rels if p.endswith("/" + r)}
        if dirs:
            data_target = min(dirs, key=lambda d: (len(d), d))
        data.append({"id": "inputs", "source": "data", "visibility": "agent", "target": data_target,
                     "description": "task inputs (data/)"})
    if (root / "tools").is_dir() and iter_files(root / "tools"):
        data.append({"id": "tools", "source": "tools", "visibility": "agent", "target": workdir + "/tools/",
                     "description": "solver-facing tools (tools/)"})
    inputs = [d["target"] for d in data]

    # ⑤ reference solution (an expert solve.sh is Harbor's entrypoint as it stands)
    sol_dir = root / "solution"
    method_md = read("solution/solution.md")
    code = [p for p in expert_files(root, "solution") if p.suffix in (".py", ".sh", ".R", ".jl")
            and "expected" not in p.relative_to(sol_dir).parts]
    top = {p.relative_to(sol_dir).as_posix() for p in code}
    entry = "solve.sh" if "solve.sh" in top else ("solve.py" if "solve.py" in top else None)
    write_solver = entry is None and bool(method_md.strip()) and can(backend, "track_a")
    expected_name = None
    if (sol_dir / "expected").is_dir() and iter_files(sol_dir / "expected"):
        data.append({"id": "expected", "source": "solution/expected", "visibility": "authoring",
                     "description": "expert reference outputs (solution/expected/)"})
        expected_name = iter_files(sol_dir / "expected")[0].name
    summary = method_md.strip().split("\n\n")
    summary_md = next((p for p in summary if p.strip() and not p.lstrip().startswith("#")), "")

    # ④ acceptance (tests/): the expert's own script, else the tolerance table, else nobody has said how yet
    ver_text = read("tests/verification.md")
    tables = md_tables(ver_text)
    metric_rows = find_table(tables, "验收指标", "acceptance", "metrics")
    example_rows = find_table(tables, "正反例", "examples", "fixtures") or []
    kind, grader_files, loose = find_grader(root)
    verifier: dict = {"pip": {}, "apt": []}
    artifacts: list[dict] = []
    prose = re.split(r"\n#{1,6}\s+(?:验收指标|正反例)", ver_text)[0]
    acceptance: dict = {"fixtures": [], "verification_md": re.sub(r"^#\s+.*\n", "", prose.strip()).strip()}

    if not kind and metric_rows is None and ver_text.strip() and can(backend, "spec_extract"):
        answer = backend.run(AgentRequest(role="spec_extract", task="extract quantity checks from verification.md",
                                          context={"verification_md": ver_text, "instruction_md": instruction})).data
        metric_rows = answer.get("metrics") or None
    write_grader = False
    if kind or metric_rows is None:
        if not kind and ver_text.strip() and not loose and can(backend, "track_b"):
            kind, grader_files, write_grader = "pytest", [CHECKS], True
            warning("A39", f"没有评分脚本：由模型按 verification.md 的文字写一个（{CHECKS}），再用样例核对它",
                    "tests/verification.md", owner="engineer")
        elif not kind:  # a blocker; the rest is still compiled, so that every other problem is reported with it
            _no_grader(blocker, ver_text, loose)
            kind, grader_files = "pytest", ["tests/test_outputs.py"]
        elif metric_rows is not None:
            warning("A48", f"tests/ 里有评分脚本（{', '.join(grader_files)}），verification.md 里也有“验收指标”表："
                           "以脚本为准，表不参与判分", "tests")
        input_names = {p.name for folder in ("data", "tools") for p in iter_files(root / folder)}
        artifacts, af = _script_artifacts(proposal, instruction, inputs, workdir, input_names)
        f.extend(af)
        verifier, vf = _script_environment(read("tests/requirements.txt"), pins, apt)
        f.extend(vf)
        if (root / "tests" / "reference").is_dir() and iter_files(root / "tests" / "reference"):
            data.append({"id": "reference", "source": "tests/reference", "visibility": "verifier",
                         "target": "/tests/reference/", "description": "reference answers (tests/reference/)",
                         "provenance": detect_provenance(ver_text, root, proposal.get("truth_provenance"))})
        acceptance.update({"mode": "script", "script": {"kind": kind, "files": grader_files, "generated": write_grader}})
        rows = [r for r in map(_example_row, example_rows) if r["path"] != "tests/"]
        acceptance["fixtures"] = [{**r, "exclusive": False} for r in rows or example_dirs(root)]
    else:
        if loose:
            warning("A48", f"tests/ 里的 {', '.join(loose)} 不会被运行：只有 tests/test.sh 和 test_*.py 会。"
                           "现在按“验收指标”表判分；想用脚本判分，请改成这两种名字之一", "tests")
        checks, artifact, af = _table_acceptance(root, instruction, metric_rows, ver_text, expected_name, inputs,
                                                 proposal, data)
        f.extend(af)
        artifacts = [artifact] if artifact else []
        acceptance.update({"mode": "table", "truth": "truth", "checks": checks,
                           "fixtures": [_example_row(r) for r in example_rows]})
    # hand-ins to try the grader on: a model writes them when the expert gave no wrong one, and always for a
    # grader a model wrote (two independent readings of the same criteria have to agree)
    no_wrong_one = not any(fx.get("expect") == "fail" for fx in acceptance["fixtures"])
    acceptance["examples_generated"] = bool(ver_text.strip()) and (no_wrong_one or write_grader) and can(backend, "examples")

    ir = {
        "ir_version": "0.1",
        "meta": {
            "slug": root.name if where else proposal.get("task_name", root.name),
            "title": str(title).strip(),
            "description": (proposal.get("description") or proposal.get("scientific_question")
                            or first_paragraph(instruction) or str(title)).strip(),
            "domain": domain,
            "field": field_,
            "subfield": proposal.get("subfield", ""),
            "keywords": proposal.get("keywords", []),
            "tags": proposal.get("tags", []),
            "authors": [{k: str(v) for k, v in a.items()} for a in authors],
            "expert_time_estimate_hours": proposal.get("expert_time_estimate_hours"),
            "relevant_experience": proposal.get("relevant_experience", ""),
            "conflicts_of_interest": str(proposal.get("conflicts_of_interest", "None")),
            "archetype": proposal.get("archetype", "static_artifact"),
            "difficulty_md": (proposal.get("difficulty") or "").strip(),
            "provenance": {"source": "expert_submission", "metadata": "proposal.yaml" if proposal else "path+markdown"},
        },
        "environment": {"workdir": workdir, "base_image": base or "python:3.11-slim", "apt": apt, "pip": pins,
                        "verifier": verifier, "data": data},
        "deliverables": {"instruction_md": instruction.strip(), "artifacts": artifacts},
        "acceptance": acceptance,
        "reference_solution": {"summary_md": summary_md.strip(), "method_md": method_md,
                               "files": [p.relative_to(root).as_posix() for p in code],
                               "entrypoint": SOLVER.rsplit("/", 1)[-1] if write_solver else entry, "generated": write_solver,
                               "expected": "expected" if expected_name else None},
    }
    return ir, f


def _example_row(row: dict[str, str]) -> dict:
    """One row of the examples table (正反例)."""
    path = row.get("file", "").strip()
    return {"id": Path(path).stem, "path": f"tests/{path}", "expect": row.get("expect", "").strip(),
            "caught_by": [c.strip() for c in re.split(r"[,;]", row.get("caught_by", "")) if c.strip()],
            "note": row.get("note", "")}


def _no_grader(blocker, ver_text: str, loose: list[str]) -> None:
    """Neither a script nor a table. If the expert said in words how to judge (or left a script under a name
    node3 does not run), the project team finishes the job; only if nothing was said does it go back."""
    if loose:
        blocker("A39", f"tests/ 里的 {', '.join(loose)} 不叫 test.sh 或 test_*.py，不知道怎么运行，也没有“验收指标”表："
                       "由项目组写一个 tests/test_outputs.py 来调用它", "tests", owner="engineer")
    elif ver_text.strip():
        blocker("A39", "没有评分脚本，也没有“验收指标”表：配置模型后 node3 会按 verification.md 的文字生成；"
                       "没有模型时由项目组写（tests/test_outputs.py，不是 Markdown，不影响批准）",
                "tests/verification.md", owner="engineer")
    else:
        blocker("A36", "没说怎么判对错：请写 tests/verification.md（比什么、允许多大误差、怎样算通过），"
                       "或附评分脚本（tests/test.sh 或 tests/test_*.py）", "tests")


def _script_artifacts(proposal: dict, instruction: str, inputs: list[str], workdir: str,
                      input_names: set[str]) -> tuple[list[dict], list[AuditFinding]]:
    """Script grading: what to collect from the solver (proposal.yaml may say so; else the instruction does).
    A file the instruction names without a folder is collected from the directory the solver works in."""
    declared = proposal.get("artifacts") or []
    paths = [str(p) for p in ([declared] if isinstance(declared, str) else declared)]
    paths = paths or infer_deliverables(instruction, inputs)
    found = []
    if not paths:
        names = named_deliverables(instruction, input_names)
        paths = [f"{workdir}/{name}" for name in names]
        found = [AuditFinding(code="A56", severity="warning", field="instruction.md",
                              message=f"题面只写了交付文件的名字（{'、'.join(names)}），没写放在哪：按做题目录收取，"
                                      f"也就是 {'、'.join(paths)}。想换地方，请在题面里写完整路径")] if paths else []
    return [{"path": p, "format": "file"} for p in paths], found if paths else [no_deliverable([])]


def _script_environment(requirements: str, pins: dict[str, str], apt: list[str]) -> tuple[dict, list[AuditFinding]]:
    """Script grading: the grading image gets what the task needs (the expert's script usually imports the
    same packages) plus tests/requirements.txt. pytest itself is always added by node3."""
    out, found = dict(pins), []
    for raw in requirements.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._\-]*(?:\[[A-Za-z0-9,._\-]+\])?)\s*==\s*([\w.+!-]+)", line)
        if m:
            out[m.group(1)] = m.group(2)
        else:
            found.append(AuditFinding(code="A32", severity="blocker", field="tests/requirements.txt",
                                      message=f"tests/requirements.txt 里 {line!r} 没写准确版本，请写成 包名==版本号"))
    for name in ("pytest", "pytest-json-ctrf"):
        out.pop(name, None)
    return {"pip": out, "apt": list(apt)}, found


def _table_acceptance(root: Path, instruction: str, metric_rows: list[dict], ver_text: str, expected_name: str | None,
                      inputs: list[str], proposal: dict, data: list[dict]
                      ) -> tuple[list[dict], dict | None, list[AuditFinding]]:
    """Table grading: the truth table, the csv deliverable inferred from it, and one check per table row.
    The truth stays where the expert put it, inside the grading image's build folder."""
    f: list[AuditFinding] = []
    refs = iter_files(root / "tests" / "reference") if (root / "tests" / "reference").is_dir() else []
    ref_csv = [p for p in refs if p.suffix == ".csv"]
    truth_src = None
    if len(ref_csv) == 1:
        truth_src = ref_csv[0].relative_to(root).as_posix()
        data.append({"id": "truth", "source": truth_src, "visibility": "verifier", "target": "/" + truth_src,
                     "provenance": detect_provenance(ver_text, root, proposal.get("truth_provenance")),
                     "description": "reference answers (tests/reference/)"})
    elif not ref_csv and expected_name:
        truth_src = f"solution/expected/{expected_name}"
        data.append({"id": "truth", "source": truth_src, "visibility": "verifier",
                     "target": "/tests/data/" + expected_name, "provenance": "oracle_derived_disclosed",
                     "description": "reference answers derived from the expert's reference outputs"})
        f.append(AuditFinding(code="A37", severity="warning", field="tests",
                              message="没有 tests/reference/：标准答案取自参考解的输出，评审时要说明允许误差不依赖这份参考解"))
    else:
        f.append(AuditFinding(code="A38", severity="blocker", field="tests",
                              message=f"tests/reference/ 里应恰好有一个 CSV 标准答案表（现在有 {len(ref_csv)} 个）"))
    zh = has_cjk(instruction)
    checks: list[dict] = [
        {"id": "contract", "kind": "contract",
         "description": "交付文件存在且符合输出格式" if zh else "deliverable exists and satisfies the output format"},
        {"id": "identification", "kind": "key_set",
         "description": "报告的条目集合与参考集合完全一致" if zh else "reported entries match the reference set exactly"}]
    for row in metric_rows:
        try:
            select = dict(kv.split("=", 1) for kv in re.split(r"[;,]\s*", row.get("select", "")) if "=" in kv)
            checks.append({"id": row["id"], "kind": "quantity", "select": {k.strip(): v.strip() for k, v in select.items()},
                           "tolerance": parse_tolerance(row["tolerance"]), "rationale": row.get("rationale", ""),
                           "description": ("、".join(f"{k}={v}" for k, v in select.items()) + " 的数值精度") if zh
                           else "accuracy of " + ", ".join(f"{k}={v}" for k, v in select.items())})
        except (KeyError, ValueError) as exc:
            f.append(AuditFinding(code="A40", severity="blocker", field="tests/verification.md",
                                  message=f"“验收指标”表里有一行读不懂：{row}（{exc}）"))
    artifact = None
    if truth_src:
        try:
            artifact, af = infer_artifact(root / truth_src, instruction, expected_name, inputs)
            f.extend(af)
        except (UnicodeDecodeError, csv.Error, IndexError) as exc:
            f.append(AuditFinding(code="A20", severity="blocker", field=truth_src,
                                  message=f"标准答案表读不了，请存成 UTF-8 编码、每行列数相同的 CSV（{exc}）"))
    return checks, artifact, f


# ------------------------------------------------------------------ audit
def audit_ir(ir: TaskSpecIR, src: Path, profile: Profile) -> list[AuditFinding]:
    out: list[AuditFinding] = []

    def add(code: str, sev: str, msg: str, fld: str = "", owner: str = "expert") -> None:
        out.append(AuditFinding(code=code, severity=sev, message=msg, field=fld, owner=owner))

    instr = ir.deliverables.instruction_md
    acc, arts = ir.acceptance, ir.deliverables.artifacts
    # ---- metadata
    if profile.hub_metadata and len(ir.meta.slug.split("-")) > 3:
        add("A03", "blocker", f"题名 '{ir.meta.slug}' 用连字符分开后超过 3 段（TB-Science 的命名规则）", "meta.slug")
    if not ir.meta.authors:
        add("A42", "blocker" if profile.hub_metadata else "warning",
            "没有作者信息（写在 proposal.yaml 的 authors，或任一 .md 文件的 ## Author Information 一节）", "meta.authors")
    if profile.hub_metadata and ir.meta.expert_time_estimate_hours is None:
        add("A43", "blocker", "tbsci 档需要 expert_time_estimate_hours（在 proposal.yaml 里写）", "meta")
    if not taxonomy.is_pair(ir.meta.domain, ir.meta.field):
        if profile.taxonomy != "tbsci":
            add("A57", "warning", f"学科 {ir.meta.domain}/{ir.meta.field} 不在 node3 的学科表里：按任务路径照用", "meta", owner="engineer")
        elif not ir.meta.tbsci_domain:
            add("A57", "blocker", f"学科 {ir.meta.domain}/{ir.meta.field} 不在 node3 的学科表里，不知道对应 TB-Science 的哪个学科："
                                  "请在 proposal.yaml 里写 tbsci_domain 和 tbsci_field", "meta")
    # ---- data
    for d in ir.environment.data:
        listing = src / d.source / "download.md"
        if d.visibility == "agent" and listing.is_file():
            add("A47", "warning", f"{listing.relative_to(src).as_posix()} 里列的大文件现在不会进入做题环境：node3 还不会按链接下载。"
                                  "需要项目组接入（固定文件版本、核对 sha256），否则用到这些文件的参考解会跑不通",
                f"data.{d.id}", owner="engineer")
    if profile.frozen_markdown:
        for d in ir.environment.data:
            if d.visibility == "agent" and (src / d.source).is_dir():
                skipped = [p.relative_to(src).as_posix() for p in iter_files(src / d.source)
                           if p.suffix.lower() == ".md" and p.name != "download.md"]
                if skipped:
                    add("A45", "warning", f"{', '.join(skipped)} 不会进入做题环境：批准后不能新增 .md 文件，所以 node3 不复制它。"
                                          "做题的 AI 如果要看这些说明，请在送审前改成 .txt", f"data.{d.id}")
    for d in ir.environment.data:
        if d.visibility == "agent" and (src / d.source).is_dir():
            skipped = [p.relative_to(src).as_posix() for p in iter_files(src / d.source)
                       if any(part.startswith(".git") for part in p.relative_to(src / d.source).parts)]
            if skipped:
                add("A55", "warning", f"{', '.join(skipped[:6])}{' 等' if len(skipped) > 6 else ''} 不会进入做题环境："
                                      "名字以 .git 开头的文件是给代码仓库用的，Sci2Env 也不接受写回这样的文件。"
                                      "做题确实要用的话，请改个名字", f"data.{d.id}")
    if not any(d.visibility == "agent" for d in ir.environment.data):
        add("A13", "warning", "没有 data/：做题环境里没有任何输入数据", "environment.data")
    # ---- the instruction names what is handed in and graded
    for art in arts:
        folder, _, name = art.path.rpartition("/")
        if art.path not in instr and not (folder == ir.environment.workdir and FILE_NAME.search(instr) and name in instr):
            add("A04", "blocker", f"题面没有写出交付文件的完整路径 {art.path}", "deliverables")
        for col in art.columns:
            if col.name.lower() not in instr.lower():
                add("A05", "blocker", f"题面没有提到交付列 '{col.name}'", "deliverables")
            for v in col.enum or []:
                if v not in instr:
                    add("A05", "blocker", f"题面没有提到要评分的取值 {col.name}={v}", "deliverables")
        if art.path.lower().endswith(DELIVERABLE_CODE):
            add("A50", "warning", f"交付物 {art.path} 是程序：评分时如果运行它，要防止它改写评分结果（限时、换低权限用户）",
                "deliverables", owner="engineer")
    for c in acc.checks:
        if c.kind != "quantity":
            continue
        if not c.rationale.strip():
            add("A08", "blocker", f"检查 {c.id} 的允许误差没写理由（rationale）", f"acceptance.{c.id}")
        if not acc.disclose_thresholds and c.tolerance:
            for v in (c.tolerance.value, c.tolerance.rel, c.tolerance.abs):
                if v is not None and mentions_threshold(instr, v):
                    add("A06", "warning", f"题面里出现了检查 {c.id} 的允许误差 {v:g}（默认不公开）", "instruction")
    if GRADER_VOICE.search(instr):
        add("A07", "warning", f"题面里有评分用语（{GRADER_VOICE.search(instr).group(0)}）：请只写任务要求", "instruction")
    if "/tests" in instr or "/solution" in instr:
        add("A14", "blocker", "题面提到了 /tests 或 /solution：做题的 AI 看不到这些文件夹", "instruction")
    delivered = {a.path.rsplit("/", 1)[-1] for a in arts}
    for d in ir.environment.data:
        if d.visibility != "verifier":
            continue
        for name in sorted({p.name for p in iter_files(src / d.source)} - delivered if (src / d.source).exists() else ()):
            if name in instr:
                add("A14", "blocker", f"题面提到了标准答案的文件名 {name}", "instruction")
        if d.provenance is None:
            add("A11", "blocker" if acc.mode == "table" else "warning",
                "没说明标准答案从哪来（generator 数据生成器 / external 实测或外部数据 / expert_annotation 人工标注 / "
                "oracle_derived_disclosed 参考解的输出）", f"data.{d.id}")
    # ---- examples
    negatives = [fx for fx in acc.fixtures if fx.expect == "fail"]
    positives = [fx for fx in acc.fixtures if fx.expect == "pass"]
    if not negatives and acc.examples_generated:
        add("A09", "warning", "没有做错的样例：由模型按验收标准造几份交付物（tests/examples/node3_*），用来核对评分",
            "acceptance.fixtures", owner="engineer")
    elif not negatives:
        add("A09", "blocker", "没有做错的样例（用错误或粗心的方法得到、必须判不通过的答案）：配置模型后 node3 会按验收标准生成；"
                              "没有模型时由项目组补一份", "acceptance.fixtures", owner="engineer")
    covered = {cid for fx in negatives for cid in fx.caught_by}
    for c in acc.checks:
        if c.kind == "quantity" and c.id not in covered:
            add("A09", "warning", f"没有做错的样例专门用来试检查 {c.id}：不知道它能不能拦住错误答案", "acceptance.fixtures")
    if not positives:
        add("A10", "warning", "没有做对的样例（换一种合理方法得到的答案）：不知道允许误差会不会误伤正确答案", "acceptance.fixtures")
    for fx in acc.fixtures:
        if fx.path and not (src / fx.path).exists():
            add("A16", "blocker", f"样例文件不存在：{fx.path}", "acceptance.fixtures")
        elif fx.path and acc.mode == "table" and not (src / fx.path).is_file():
            add("A16", "blocker", f"样例应是一个文件：{fx.path}", "acceptance.fixtures")
    # ---- reference solution
    rs = ir.reference_solution
    if rs.generated:
        add("A12", "warning", f"参考解只有文字步骤（solution.md）：由模型按步骤写成 {SOLVER}，再用验收标准核对它",
            "reference_solution", owner="engineer")
    elif not rs.files or not rs.entrypoint:
        if rs.method_md.strip():
            add("A12", "blocker", "参考解只有文字步骤（solution.md），没有代码：配置模型后 node3 会按步骤生成；"
                                  "没有模型时由项目组写成 solution/solve.py 或 solve.sh（不是 Markdown，不影响批准）",
                "reference_solution", owner="engineer")
        else:
            add("A12", "blocker", "没有参考解：请给 solution/solve.py 或 solve.sh，实在没有代码就在 solution/solution.md 里写清步骤",
                "reference_solution")
    for p in rs.files:
        if not (src / p).is_file():
            add("A12", "blocker", f"参考解代码文件不存在：{p}", "reference_solution")
    if not rs.expected:
        add("A17", "warning", "没有 solution/expected/（参考解的输出）：没法核对参考解有没有重现专家的结果", "reference_solution")
    # ---- tbsci export only
    if profile.name == "tbsci" and has_cjk(instr):
        add("A18", "warning", "tbsci 档的题面建议用英文（结尾的时限句固定是英文）", "instruction")
    if profile.name == "tbsci" and ir.environment.agent_network != "public":
        add("A19", "blocker", "tbsci 档要求做题时能上网（network_mode = public）", "environment.agent_network")
    return out


# ------------------------------------------------------------------ entry
def _hash_data(ir: TaskSpecIR, src: Path) -> list[AuditFinding]:
    out = []
    for d in ir.environment.data:
        base = src / d.source
        if not base.exists():
            out.append(AuditFinding(code="A02", severity="blocker", field=f"data.{d.id}", message=f"数据源不存在：{d.source}"))
            continue
        hashes = {}
        for p in iter_files(base):
            rel = p.relative_to(base).as_posix() if base.is_dir() else p.name
            hashes[rel] = sha256_file(p)
        if d.sha256 and d.sha256 != hashes:
            out.append(AuditFinding(code="A02", severity="blocker", field=f"data.{d.id}",
                                    message=f"数据 {d.id} 的 sha256 与清单不一致（数据被改动或清单过期）"))
        d.sha256 = hashes
    return out


def ir_hash(ir: TaskSpecIR) -> str:
    return hashlib.sha256(json.dumps(ir.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()


PLAIN_WORDS = [  # schema errors an expert can cause, in the expert's words
    (r"slug must be kebab-case.*?: (.+)", r"任务文件夹的名字只能用小写字母、数字和连字符：\1"),
    (r"unknown domain '(.*?)'.*", r"没有“\1”这个大类，请用 Sci2Env 的 8 个大类之一"),
    (r"unknown field '(.*?)' in domain '(.*?)'.*", r"大类 \2 下面没有“\1”这个学科"),
    (r"check id must be snake_case.*?: (.+?); for example (.+)", r"验收指标的 id 只能用小写字母、数字和下划线：\1（可以改成 \2）"),
    (r"negative fixture (\S+) must name .*", r"做错的样例 \1 要写明该被哪一项检查拦下（caught_by）"),
    (r"fixture (\S+): caught_by names unknown checks (.+)", r"样例 \1 的 caught_by 写了不存在的检查：\2"),
    (r"positive fixture (\S+) cannot have caught_by", r"做对的样例 \1 不用填 caught_by"),
    (r"fixture ids must be unique", r"有两个样例重名"),
    (r"check ids must be unique", r"有两项验收指标的 id 相同"),
    (r"apt package (\S+): .*", r"系统软件 \1 的写法不对：只写名字，不写版本"),
    (r"(\S+): version must be an exact pin .*", r"\1 要写准确版本（包名==版本号）"),
    (r"invalid package name (.+)", r"软件包的名字不对：\1"),
    (r"artifact (\S+) lies inside agent input (\S+)", r"交付文件 \1 放在了输入数据的文件夹 \2 里，请换一个地方"),
    (r"check (\S+): select may only filter key columns, not (\S+)", r"验收指标 \1 的 select 只能用标准答案表里“说明是哪一个”的列，不能用 \2"),
    (r"Input should be 'pass' or 'fail'", r"样例的 expect 只能填 pass 或 fail"),
]


def plain_words(message: str) -> str:
    text = message.removeprefix("Value error, ")
    for pattern, words in PLAIN_WORDS:
        m = re.fullmatch(pattern, text, re.S)
        if m:
            return m.expand(words)
    return text


def compile_spec(source: Path, profile: Profile, backend: AgentBackend | None = None,
                 *, reviewed_markdown: bool = False) -> CompiledSpec:
    backend = backend or MockBackend()
    source = Path(source).resolve()
    findings: list[AuditFinding] = []
    answers: dict = {}
    if not reviewed_markdown and source.is_file():
        src_dir, raw = source.parent, yaml.safe_load(source.read_text(encoding="utf-8"))
    elif not reviewed_markdown and (source / "task_spec.yaml").is_file():
        src_dir, raw = source, yaml.safe_load((source / "task_spec.yaml").read_text(encoding="utf-8"))
    else:
        src_dir = source
        raw, findings = intake_submission(source, backend, answers, reviewed_markdown=reviewed_markdown)
    blocked = any(f.severity == "blocker" for f in findings)
    try:
        ir = TaskSpecIR.model_validate(raw)
    except ValidationError as exc:
        if not blocked:  # otherwise these only repeat, in other words, what is already missing
            findings += [AuditFinding(code="A01", severity="blocker", field=".".join(map(str, e["loc"])),
                                      message=plain_words(e["msg"])) for e in exc.errors()]
        raise SpecError(findings) from None
    findings += _hash_data(ir, src_dir)
    findings += audit_ir(ir, src_dir, profile)
    if blocked:
        raise SpecError(findings)
    return CompiledSpec(ir=ir, source_dir=src_dir, audit=findings, ir_hash=ir_hash(ir), answers=answers)
