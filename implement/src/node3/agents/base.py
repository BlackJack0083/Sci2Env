"""AgentBackend: the only door through which an LLM (or any generator) enters the pipeline.

The pipeline never imports a model SDK. Every request carries
  * role       - what the backend is asked to do,
  * task       - the instructions for this role, in full,
  * context    - the materials, already filtered for isolation (Track A never sees the criteria,
                 reference values or examples; Track B and the example writer never see the solution),
  * allowed_outputs - path globs the response may write; anything else is rejected.

A backend says which roles it can do (``roles``). The pipeline asks only for those; for the others
it does what it did before there was a model: a ticket for a person.
"""

from __future__ import annotations

import fnmatch
from typing import Literal, Protocol

from pydantic import BaseModel, Field

Role = Literal["spec_extract", "environment", "track_a", "track_b", "examples"]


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
    roles: frozenset[str] | set[str]

    def run(self, request: AgentRequest) -> AgentResponse: ...


def can(backend, role: str) -> bool:
    """Does this backend generate for the role?"""
    return backend is not None and role in getattr(backend, "roles", ())


class OutputScopeError(ValueError):
    pass


class ReplyError(ValueError):
    """A reply that cannot be read (a broken data block). Like a file outside the scope, it is the
    backend's mistake: the pipeline says so and asks again."""


class ModelError(RuntimeError):
    """The model service could not be used (network, credentials, an unusable reply). Engineering, never
    the expert's problem. The text carries no credential."""


def enforce_scope(request: AgentRequest, response: AgentResponse) -> AgentResponse:
    """Reject any file outside the request's allowed_outputs (e.g. Track B touching solution/)."""
    for path in response.files:
        if path.startswith("/") or ".." in path.split("/"):
            raise OutputScopeError(f"{request.role}: illegal output path {path!r}")
        if not any(fnmatch.fnmatch(path, pat) for pat in request.allowed_outputs):
            raise OutputScopeError(f"{request.role}: output {path!r} is outside {request.allowed_outputs}")
    return response
