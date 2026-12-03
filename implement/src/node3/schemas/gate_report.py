"""GateReport: the machine-readable record of one pipeline run (no database: it is a JSON file)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from node3.schemas.ir import StrictModel

GateStatus = Literal["PASS", "FAIL", "WARN", "SKIPPED", "ERROR"]
ExecMode = Literal["static", "host", "docker", "dry-run"]
FailureClass = Literal["engineering", "science", "contract", "infra"]
Verdict = Literal["VERIFIED", "VERIFIED_PENDING_SANDBOX", "NEEDS_EXPERT", "NEEDS_ENGINEER"]


class AuditFinding(StrictModel):
    code: str
    severity: Literal["blocker", "warning"]
    message: str
    field: str = ""
    owner: Literal["expert", "engineer"] = "expert"  # who has to act: the submitting expert, or the project team


class Finding(StrictModel):
    rule_id: str
    level: Literal["FAIL", "WARN"]
    path: str
    message: str

    def line(self) -> str:
        return f"{self.level} {self.path}: {self.message}"


class GateResult(StrictModel):
    gate: str
    status: GateStatus
    mode: ExecMode
    summary: str = ""
    duration_s: float = 0.0
    failure_class: FailureClass | None = None
    findings: list[Finding] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    commands: list[str] = Field(default_factory=list)


class RepairAttempt(StrictModel):
    attempt: int
    gate: str
    signature: str
    fixer: str
    files_changed: list[str] = Field(default_factory=list)
    digests: dict[str, str | None] = Field(default_factory=dict)  # files_changed as the repair left them
    protected_set_intact: bool = True
    outcome: Literal["applied", "rejected", "no_fix"]
    note: str = ""


class HumanTicket(StrictModel):
    """Something a person has to decide or do. ``question`` says by itself what is wrong (see ``ask``);
    ``evidence`` holds the same reasons one by one, and whole log excerpts."""

    id: str
    audience: Literal["expert", "engineer"]
    title: str
    question: str
    evidence: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)


REASON_CHARS = 300


def short(reason: str) -> str:
    """One line of at most REASON_CHARS characters; of a long log, the end (that is where the error is)."""
    line = " ".join(str(reason).split())
    return line if len(line) <= REASON_CHARS else "…" + line[1 - REASON_CHARS:]


def ask(question: str, evidence: list[str]) -> str:
    """The question with the reasons listed under it. Sci2Env's workflow shows the audience, title and
    question of a ticket and nothing else, so the question has to carry the reasons."""
    return "\n".join([question] + [f"- {line}" for line in map(short, evidence[:12]) if line])


class StageRecord(StrictModel):
    stage: str
    status: Literal["ok", "failed", "skipped"]
    detail: str = ""
    duration_s: float = 0.0


class GateReport(StrictModel):
    task: str
    profile: str
    sandbox: str
    docker_host: str = ""  # where the docker of a docker run was: local, ssh or e2b (empty: nothing ran in docker)
    ir_hash: str = ""
    package_hash: str = ""
    package_dir: str = ""
    kept: list[str] = Field(default_factory=list)  # fixed-name files the expert already had: used as they are
    packed: list[str] = Field(default_factory=list)  # tars node3 made because there were too many files to copy
    verdict: Verdict
    stages: list[StageRecord] = Field(default_factory=list)
    audit: list[AuditFinding] = Field(default_factory=list)
    gates: list[GateResult] = Field(default_factory=list)
    repairs: list[RepairAttempt] = Field(default_factory=list)
    tickets: list[HumanTicket] = Field(default_factory=list)
    model: dict[str, Any] = Field(default_factory=dict)  # the model that was asked, if any: name, revision,
    # sha256 of the endpoint, number of requests, and which files it wrote (never the address or the key)
    task_dir: str = ""  # node3 implement: the expert's directory the package was written back to
    written_back: list[str] = Field(default_factory=list)  # files changed in task_dir (removed ones: "-path")
    created_at: str = ""
    node3_version: str = ""

    def gate(self, name: str) -> GateResult | None:
        for g in self.gates:
            if g.gate == name:
                return g
        return None
