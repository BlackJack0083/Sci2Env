"""AgentBackend: the only door through which an LLM (or any generator) enters the pipeline.

The pipeline never imports a model SDK. Every request carries
  * role       - what the backend is asked to do,
  * context    - an already isolation-filtered dict (Track A never sees truth/acceptance,
                 Track B never sees the reference solution),
  * allowed_outputs - path globs the response may write; anything else is rejected.
"""

from __future__ import annotations

import fnmatch
from typing import Literal, Protocol

from pydantic import BaseModel, Field

Role = Literal["spec_extract", "spec_audit", "track_a", "track_b", "repair"]


class AgentRequest(BaseModel):
    role: Role
    task: str
    context: dict = Field(default_factory=dict)
    allowed_outputs: list[str] = Field(default_factory=list)


class AgentResponse(BaseModel):
    files: dict[str, str] = Field(default_factory=dict)  # relative path -> content
    data: dict = Field(default_factory=dict)  # structured answers (e.g. extracted acceptance)
    notes: str = ""


class AgentBackend(Protocol):
    name: str

    def run(self, request: AgentRequest) -> AgentResponse: ...


class OutputScopeError(ValueError):
    pass


def enforce_scope(request: AgentRequest, response: AgentResponse) -> AgentResponse:
    """Reject any file outside the request's allowed_outputs (e.g. Track B touching solution/)."""
    for path in response.files:
        if path.startswith("/") or ".." in path.split("/"):
            raise OutputScopeError(f"{request.role}: illegal output path {path!r}")
        if not any(fnmatch.fnmatch(path, pat) for pat in request.allowed_outputs):
            raise OutputScopeError(f"{request.role}: output {path!r} is outside {request.allowed_outputs}")
    return response
