"""RewardOutput: what the verifier runtime writes to /logs/verifier/reward-details.json.

Harbor only accepts a *flat* ``{name: finite number}`` dict in ``reward.json`` (nested
values raise ``VerifierOutputParseError``), so the structured result lives in
``reward-details.json`` (ignored by Harbor) and ``to_harbor_flat()`` is the projection
written to ``reward.json`` in the structured reward mode. The verifier runtime
(templates/harbor/runtime) is stdlib-only and produces the same structure as plain dicts;
this model validates it on the platform side.

Note: sub_metrics carry errors, not truth values, but value ± error still reveals the
truth up to sign — feed only ``reward`` back to a policy, never the details.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import Field, model_validator

from node3.schemas.ir import StrictModel

FORMAT = "reward-output/v1"


class CheckOutcome(StrictModel):
    kind: Literal["contract", "key_set", "quantity", "test"]  # test: one test of the expert's own script
    passed: bool
    score: float = Field(ge=0, le=1)
    weight: float = Field(gt=0)
    evaluated: bool = True
    message: str = ""


class SubMetric(StrictModel):
    check_id: str
    key: str
    value: float | None
    error: float | None
    tolerance: float | None
    ratio: float | None  # error / tolerance ("x tolerance")
    score: float = Field(ge=0, le=1)
    passed: bool


class Diagnostic(StrictModel):
    check_id: str
    severity: Literal["info", "warning", "error"]
    message: str
    key: str | None = None


class RewardOutput(StrictModel):
    format: Literal["reward-output/v1"] = FORMAT
    reward_mode: Literal["structured", "binary"]
    reward: float = Field(ge=0, le=1)
    passed: bool
    checks: dict[str, CheckOutcome]
    sub_metrics: list[SubMetric] = Field(default_factory=list)
    diagnostics: list[Diagnostic] = Field(default_factory=list)

    @model_validator(mode="after")
    def _invariants(self) -> "RewardOutput":
        if self.passed != (self.reward == 1.0):
            raise ValueError("invariant violated: passed <=> reward == 1.0")
        if self.passed != all(c.passed for c in self.checks.values()):
            raise ValueError("invariant violated: passed <=> every check passed")
        contract = [c for c in self.checks.values() if c.kind == "contract"]
        if len(contract) != 1:
            raise ValueError("exactly one contract check outcome expected")
        if not contract[0].passed and self.reward != 0.0:
            raise ValueError("invariant violated: failed output contract must give reward 0")
        if self.reward_mode == "binary" and self.reward not in (0.0, 1.0):
            raise ValueError("invariant violated: binary reward must be 0 or 1")
        return self

    def failed_checks(self) -> set[str]:
        return {cid for cid, c in self.checks.items() if not c.passed}

    def to_harbor_flat(self) -> dict[str, float]:
        return harbor_flat(self.model_dump())


def harbor_flat(details: dict) -> dict[str, float]:
    """Flat, all-finite projection for Harbor's reward.json (mirrors templates/harbor/runtime/emit_reward.py)."""
    flat: dict[str, float] = {"reward": float(details["reward"]), "passed": 1.0 if details["passed"] else 0.0}
    for cid in sorted(details["checks"]):
        c = details["checks"][cid]
        flat[f"chk_{cid}"] = 1.0 if c["passed"] else 0.0
        flat[f"score_{cid}"] = round(float(c["score"]), 6)
    for k, v in flat.items():
        if not math.isfinite(v):
            raise ValueError(f"non-finite reward entry {k}={v}")
    return flat
