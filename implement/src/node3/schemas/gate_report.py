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
    id: str
    audience: Literal["expert", "engineer"]
    title: str
    question: str
    evidence: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)


class StageRecord(StrictModel):
    stage: str
    status: Literal["ok", "failed", "skipped"]
    detail: str = ""
    duration_s: float = 0.0


class GateReport(StrictModel):
    task: str
    profile: str
    sandbox: str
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
    task_dir: str = ""  # node3 implement: the expert's directory the package was written back to
    written_back: list[str] = Field(default_factory=list)  # files changed in task_dir (removed ones: "-path")
    created_at: str = ""
    node3_version: str = ""

    def gate(self, name: str) -> GateResult | None:
        for g in self.gates:
            if g.gate == name:
                return g
        return None
