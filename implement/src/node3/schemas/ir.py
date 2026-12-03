"""Task Spec IR: the single input boundary of Node 3.

Five field groups:
  meta                -> metadata & archetype routing
  environment         -> data & environment manifest (every data item declares its visibility)
  deliverables        -> deliverables & execution contract (instruction + artifact schema)
  acceptance          -> acceptance criteria with positive/negative examples
  reference_solution  -> reference solution (visible to Track A only)

``extra="forbid"`` everywhere: unlike Harbor's silent ``extra="ignore"``, a misspelled
field is an error here.
"""

from __future__ import annotations

import posixpath
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from node3 import taxonomy

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
PIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+!_-]*$")  # an exact version: no operators, no wildcards
PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?$")

Visibility = Literal["agent", "verifier", "authoring"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _abs_path(v: str, what: str) -> str:
    if not v.startswith("/"):
        raise ValueError(f"{what} must be an absolute container path, got {v!r}")
    if ".." in v.split("/"):
        raise ValueError(f"{what} must not contain '..': {v!r}")
    return v


def _rel_path(v: str, what: str) -> str:
    if v.startswith("/") or ".." in v.replace("\\", "/").split("/"):
        raise ValueError(f"{what} must be a relative path inside the submission, got {v!r}")
    return v


# ---------------------------------------------------------------- ① meta
class Author(StrictModel):
    name: str = Field(min_length=1)
    email: str = ""
    organization: str = ""
    profile: str = ""


class Meta(StrictModel):
    slug: str
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    domain: str  # Sci2Env domain (slug or Chinese name), normalized to slug: tasks/<domain>/<field>/<slug>
    field: str  # Sci2Env field (slug or Chinese name), normalized to slug
    subfield: str = ""
    keywords: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    authors: list[Author] = Field(default_factory=list)  # tbsci requires at least one (audit A19)
    expert_time_estimate_hours: float | None = Field(default=None, gt=0)  # unknown -> omitted, never invented
    relevant_experience: str = ""
    conflicts_of_interest: str = "None"
    archetype: Literal["static_artifact", "executable_code"] = "static_artifact"
    difficulty_md: str = ""
    provenance: dict[str, str] = Field(default_factory=dict)
    tbsci_domain: str | None = None  # override for the tbsci export; default from taxonomy mapping
    tbsci_field: str | None = None

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not SLUG_RE.match(v):
            raise ValueError(f"slug must be kebab-case (lowercase letters, digits, single hyphens): {v!r}")
        return v

    @model_validator(mode="after")
    def _taxonomy(self) -> "Meta":
        try:
            self.domain = taxonomy.resolve_domain(self.domain)
            self.field = taxonomy.resolve_field(self.domain, self.field)
        except ValueError:
            # Sci2Env reads the classification from the path and takes any names there. node3's table is
            # what it knows how to map to TB-Science; a name it does not know passes if it can be a path part.
            if not (SLUG_RE.match(self.domain) and SLUG_RE.match(self.field)):
                raise
        if (self.tbsci_domain is None) != (self.tbsci_field is None):
            raise ValueError("tbsci_domain and tbsci_field must be given together")
        if self.tbsci_domain and not taxonomy.is_tbsci_pair(self.tbsci_domain, self.tbsci_field or ""):
            raise ValueError(f"unknown TB-Science domain/field {self.tbsci_domain}/{self.tbsci_field}")
        return self

    def tbsci_pair(self) -> tuple[str, str]:
        if self.tbsci_domain and self.tbsci_field:
            return self.tbsci_domain, self.tbsci_field
        return taxonomy.tbsci_mapping(self.domain, self.field)


# ---------------------------------------------------------------- ② environment
class Resources(StrictModel):
    cpus: float = Field(default=1, gt=0)
    memory_mb: int = Field(default=2048, gt=0)
    storage_mb: int = Field(default=10240, gt=0)
    gpus: int = Field(default=0, ge=0)


def _check_pins(pins: dict[str, str]) -> dict[str, str]:
    for pkg, ver in pins.items():
        if not PKG_RE.match(pkg):
            raise ValueError(f"invalid package name {pkg!r}")
        if not PIN_RE.match(ver):
            raise ValueError(f"{pkg}: version must be an exact pin (rendered as =={ver}), got {ver!r}")
    return pins


class DataItem(StrictModel):
    id: str
    source: str  # file or directory, relative to the submission root
    visibility: Visibility
    target: str | None = None  # absolute path in the container that sees it
    description: str = ""
    provenance: Literal["generator", "external", "expert_annotation", "oracle_derived_disclosed"] | None = None
    sha256: dict[str, str] = Field(default_factory=dict)  # relpath -> sha256, filled by SpecCompiler

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            hint = re.sub(r"[^a-z0-9_]+", "_", v.lower()).strip("_")
            raise ValueError(f"data id must be snake_case (lowercase letters, digits, _): {v!r}; "
                             f"for example {hint!r}")
        return v

    @model_validator(mode="after")
    def _paths(self) -> "DataItem":
        _rel_path(self.source, f"data[{self.id}].source")
        if self.visibility == "agent":
            if not self.target:
                raise ValueError(f"data[{self.id}]: agent-visible data needs a target path")
            _abs_path(self.target, f"data[{self.id}].target")
            if self.target.rstrip("/").startswith(("/tests", "/solution", "/logs")):
                raise ValueError(f"data[{self.id}]: agent data may not live under /tests, /solution or /logs")
        elif self.visibility == "verifier":
            if self.target is None:
                self.target = "/tests/data/" + posixpath.basename(self.source.rstrip("/"))
            _abs_path(self.target, f"data[{self.id}].target")
            if not self.target.startswith("/tests/"):
                raise ValueError(f"data[{self.id}]: verifier-only data must live under /tests/")
        return self


def _check_apt(pkgs: list[str]) -> list[str]:
    for pkg in pkgs:
        if "=" in pkg or not re.match(r"^[a-z0-9][a-z0-9.+-]*$", pkg):
            raise ValueError(f"apt package {pkg!r}: plain package names only (TB-Science forbids apt pins)")
    return pkgs


class VerifierEnv(StrictModel):
    pip: dict[str, str] = Field(default_factory=dict)
    apt: list[str] = Field(default_factory=list)
    resources: Resources | None = None  # None -> same as the agent (still declared explicitly)
    timeout_sec: float = Field(default=600, gt=0, le=28800)

    _pins = field_validator("pip")(lambda cls, v: _check_pins(v))
    _apt = field_validator("apt")(lambda cls, v: _check_apt(v))


class Environment(StrictModel):
    workdir: str = "/root"
    base_image: str = "python:3.11-slim"
    apt: list[str] = Field(default_factory=list)
    pip: dict[str, str] = Field(default_factory=dict)
    resources: Resources = Field(default_factory=Resources)
    agent_network: Literal["public", "no-network"] = "public"
    verifier: VerifierEnv = Field(default_factory=VerifierEnv)
    data: list[DataItem] = Field(default_factory=list)

    _pins = field_validator("pip")(lambda cls, v: _check_pins(v))
    _apt = field_validator("apt")(lambda cls, v: _check_apt(v))

    @field_validator("workdir")
    @classmethod
    def _workdir(cls, v: str) -> str:
        return _abs_path(v, "workdir")


# ---------------------------------------------------------------- ③ deliverables
class ColumnSpec(StrictModel):
    name: str = Field(min_length=1)
    dtype: Literal["str", "float", "int"] = "str"
    enum: list[str] | None = None
    unit: str | None = None
    description: str = ""


class ArtifactSpec(StrictModel):
    """One file the solver must hand in. ``csv``: node3's own grader reads it, so its columns are declared.
    ``file``: any format; only the expert's grading script looks inside."""

    path: str
    format: Literal["csv", "file"] = "csv"
    columns: list[ColumnSpec] = Field(default_factory=list)
    key: list[str] = Field(default_factory=list)
    value_column: str | None = None
    description: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> "ArtifactSpec":
        _abs_path(self.path, "artifact path")
        if self.path.endswith("/"):
            raise ValueError("artifacts are files (no trailing slash)")
        if self.format == "file":
            if self.columns or self.key or self.value_column:
                raise ValueError("a 'file' artifact declares no columns, key or value_column")
            return self
        if not (self.columns and self.key and self.value_column):
            raise ValueError("a csv artifact needs columns, key and value_column")
        names = [c.name for c in self.columns]
        if len(set(n.lower() for n in names)) != len(names):
            raise ValueError("artifact column names must be unique (case-insensitive)")
        for k in self.key:
            if k not in names:
                raise ValueError(f"key column {k!r} is not a declared column")
        if self.value_column not in names or self.value_column in self.key:
            raise ValueError("value_column must be a declared, non-key column")
        if self.column(self.value_column).dtype == "str":
            raise ValueError("value_column must be numeric (float or int)")
        return self

    def column(self, name: str) -> ColumnSpec:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)


class ExecutionSpec(StrictModel):
    """Archetype B execution contract (template reserved; not exercised by the MVP example)."""

    entrypoint: str
    interface: str
    allowed_imports: list[str] = Field(default_factory=list)
    cpu_sec_per_case: float = Field(default=20, gt=0)
    hidden_inputs: str = ""


class Deliverables(StrictModel):
    agent_timeout_sec: float = Field(default=28800, gt=0, le=28800)
    instruction_md: str = Field(min_length=1)
    artifacts: list[ArtifactSpec] = Field(min_length=1)
    execution: ExecutionSpec | None = None


# ---------------------------------------------------------------- ④ acceptance
class Tolerance(StrictModel):
    mode: Literal["rel", "abs", "rel_or_abs"]
    value: float | None = Field(default=None, gt=0)
    rel: float | None = Field(default=None, gt=0)
    abs: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _shape(self) -> "Tolerance":
        if self.mode in ("rel", "abs"):
            if self.value is None or self.rel is not None or self.abs is not None:
                raise ValueError(f"tolerance mode {self.mode!r} takes exactly 'value'")
        elif self.rel is None or self.abs is None or self.value is not None:
            raise ValueError("tolerance mode 'rel_or_abs' takes exactly 'rel' and 'abs'")
        return self

    def describe(self, lang: str = "zh") -> str:
        if lang == "en":
            if self.mode == "rel":
                return f"relative error ≤ {self.value:g}"
            if self.mode == "abs":
                return f"absolute error ≤ {self.value:g}"
            return f"error ≤ max({self.rel:g}·abs(true value), {self.abs:g})"
        if self.mode == "rel":
            return f"相对误差 ≤ {self.value:g}"
        if self.mode == "abs":
            return f"绝对误差 ≤ {self.value:g}"
        return f"误差 ≤ max({self.rel:g}×abs(真值), {self.abs:g})"


class ToleranceOverride(StrictModel):
    key: dict[str, str] = Field(min_length=1)
    tolerance: Tolerance
    rationale: str = ""


class CheckSpec(StrictModel):
    id: str
    kind: Literal["contract", "key_set", "quantity"]
    description: str = ""
    select: dict[str, str] = Field(default_factory=dict)
    tolerance: Tolerance | None = None
    overrides: list[ToleranceOverride] = Field(default_factory=list)
    rationale: str = ""
    weight: float = Field(default=1.0, gt=0)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            hint = re.sub(r"[^a-z0-9_]+", "_", v.lower()).strip("_")
            raise ValueError(f"check id must be snake_case (lowercase letters, digits, _): {v!r}; "
                             f"for example {hint!r}")
        return v

    @model_validator(mode="after")
    def _kind(self) -> "CheckSpec":
        if self.kind == "quantity":
            if self.tolerance is None:
                raise ValueError(f"quantity check {self.id!r} needs a tolerance")
        elif self.tolerance or self.overrides or self.select:
            raise ValueError(f"{self.kind} check {self.id!r} takes no tolerance/overrides/select")
        return self


class FixtureSpec(StrictModel):
    id: str
    path: str | None = None  # relative to the submission root; a folder when the task has several deliverables
    expect: Literal["pass", "fail"]
    caught_by: list[str] = Field(default_factory=list)
    exclusive: bool = True
    max_reward: float | None = Field(default=None, ge=0, le=1)
    note: str = ""

    @model_validator(mode="after")
    def _expect(self) -> "FixtureSpec":
        if self.path is not None:
            _rel_path(self.path, f"fixture[{self.id}].path")
        if self.expect == "pass" and self.caught_by:
            raise ValueError(f"positive fixture {self.id!r} cannot have caught_by")
        return self


class GraderScript(StrictModel):
    """The grading script. The expert's own is run as it is and never edited.

    ``pytest``: files pytest runs (all tests pass -> reward 1, otherwise 0).
    ``test_sh``: the expert's own tests/test.sh, which writes the reward file itself.
    ``generated``: there is no script yet; a model writes one pytest file from verification.md, with the
    points of each test (then the reward is the sum of the points of the tests that pass)."""

    kind: Literal["pytest", "test_sh"]
    files: list[str] = Field(min_length=1)
    generated: bool = False

    @field_validator("files")
    @classmethod
    def _files(cls, v: list[str]) -> list[str]:
        for p in v:
            if not _rel_path(p, "grading script").startswith("tests/"):
                raise ValueError(f"grading scripts live under tests/, got {p!r}")
        return v


class Acceptance(StrictModel):
    """How a hand-in is judged. ``table``: the expert gives a table of tolerances and a truth table, node3's
    grader compares. ``script``: the expert's own script decides."""

    mode: Literal["table", "script"] = "table"
    script: GraderScript | None = None  # script mode only
    truth: str | None = None  # table mode: data id with visibility == verifier, same schema as the artifact
    disclose_thresholds: bool = False
    checks: list[CheckSpec] = Field(default_factory=list)  # table mode only
    fixtures: list[FixtureSpec] = Field(default_factory=list)
    examples_generated: bool = False  # the expert gave no wrong example: a model writes hand-ins from the criteria
    partial_cap: float = Field(default=0.9, gt=0, lt=1)
    verification_md: str = ""

    @model_validator(mode="after")
    def _shape(self) -> "Acceptance":
        fids = [f.id for f in self.fixtures]
        if len(fids) != len(set(fids)):
            raise ValueError("fixture ids must be unique")
        if self.mode == "script":
            if self.script is None:
                raise ValueError("script grading needs the script")
            if self.checks or self.truth:
                raise ValueError("script grading takes no checks and no truth table: the expert's script decides")
            return self
        if self.script is not None:
            raise ValueError("table grading takes no script")
        if not self.truth or not self.checks:
            raise ValueError("table grading needs a truth table and checks")
        ids = [c.id for c in self.checks]
        if len(ids) != len(set(ids)):
            raise ValueError("check ids must be unique")
        if [c.kind for c in self.checks].count("contract") != 1:
            raise ValueError("exactly one contract check is required")
        if [c.kind for c in self.checks].count("key_set") > 1:
            raise ValueError("at most one key_set check")
        for f in self.fixtures:
            if f.expect == "fail" and not f.caught_by:
                raise ValueError(f"negative fixture {f.id!r} must name the check(s) that catch it (caught_by)")
            unknown = set(f.caught_by) - set(ids)
            if unknown:
                raise ValueError(f"fixture {f.id!r}: caught_by names unknown checks {sorted(unknown)}")
        return self

    def check(self, check_id: str) -> CheckSpec:
        for c in self.checks:
            if c.id == check_id:
                return c
        raise KeyError(check_id)


# ---------------------------------------------------------------- ⑤ reference solution
class ReferenceSolution(StrictModel):
    summary_md: str = ""
    method_md: str = ""  # solution.md: the method in prose (Track A input)
    files: list[str] = Field(default_factory=list)  # expert reference code, relative to the submission
    entrypoint: str | None = None  # file name inside solution/, e.g. "solve.py"
    generated: bool = False  # no code yet: a model writes solution/node3_solve.py from method_md
    expected: str | None = None  # data id (authoring) holding the expert's reference outputs

    @field_validator("files")
    @classmethod
    def _files(cls, v: list[str]) -> list[str]:
        return [_rel_path(p, "reference_solution.files") for p in v]


# ---------------------------------------------------------------- root
class TaskSpecIR(StrictModel):
    ir_version: Literal["0.1"] = "0.1"
    meta: Meta
    environment: Environment
    deliverables: Deliverables
    acceptance: Acceptance
    reference_solution: ReferenceSolution

    @model_validator(mode="after")
    def _cross(self) -> "TaskSpecIR":
        ids = [d.id for d in self.environment.data]
        if len(ids) != len(set(ids)):
            raise ValueError("data ids must be unique")
        if self.reference_solution.expected:
            exp = self.data_item(self.reference_solution.expected)
            if exp is None or exp.visibility != "authoring":
                raise ValueError("reference_solution.expected must reference an authoring-only data item")
        arts = self.deliverables.artifacts
        if len({a.path for a in arts}) != len(arts):
            raise ValueError("artifact paths must be unique")
        if self.acceptance.mode == "table":
            truth = self.data_item(self.acceptance.truth or "")
            if truth is None or truth.visibility != "verifier":
                raise ValueError(f"acceptance.truth must reference a verifier-only data item, got {self.acceptance.truth!r}")
            if len(arts) != 1 or arts[0].format != "csv":
                raise ValueError("table grading takes exactly one csv artifact")
        art = arts[0]
        for c in self.acceptance.checks:
            for col in c.select:
                if col not in art.key:
                    raise ValueError(f"check {c.id!r}: select may only filter key columns, not {col!r}")
            for ov in c.overrides:
                for col in ov.key:
                    if col not in art.key:
                        raise ValueError(f"check {c.id!r}: override key {col!r} is not a key column")
        if self.meta.archetype == "executable_code" and self.deliverables.execution is None:
            raise ValueError("archetype executable_code needs deliverables.execution")
        targets = [d.target for d in self.environment.data if d.visibility == "agent"]
        for t in targets:
            for a in arts:
                if a.path.startswith(t.rstrip("/") + "/") or a.path == t:
                    raise ValueError(f"artifact {a.path} lies inside agent input {t}")
        return self

    def data_item(self, data_id: str) -> DataItem | None:
        for d in self.environment.data:
            if d.id == data_id:
                return d
        return None

    @property
    def artifact(self) -> ArtifactSpec:
        return self.deliverables.artifacts[0]
