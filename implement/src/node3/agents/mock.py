"""MockBackend: deterministic stand-in for an LLM backend.

It answers the roles it was given responses for (``roles``; none by default, so the pipeline takes its
deterministic path or raises a human ticket) and records every request, so tests can assert what each
track was - and was not - shown.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from node3.agents.base import AgentRequest, AgentResponse, enforce_scope


class MockBackend:
    name = "mock"

    def __init__(self, responses: dict[str, AgentResponse | Callable[[AgentRequest], AgentResponse]] | None = None):
        self.responses = dict(responses or {})
        self.requests: list[AgentRequest] = []

    @property
    def roles(self) -> frozenset[str]:
        return frozenset(self.responses)

    def describe(self) -> dict:
        """What a run report says about the backend (as ChatBackend.describe)."""
        return {"name": self.name, "revision": "", "calls": len(self.requests)}

    def run(self, request: AgentRequest) -> AgentResponse:
        self.requests.append(request)
        canned = self.responses.get(request.role)
        if canned is None:
            response = AgentResponse(notes="mock backend: no canned response for role " + request.role)
        elif callable(canned):
            response = canned(request)
        else:
            response = canned
        return enforce_scope(request, response)

    def seen_by(self, role: str) -> str:
        """Everything a role was shown, serialized (for isolation assertions)."""
        return "\n".join(json.dumps(r.model_dump(), sort_keys=True, default=str) for r in self.requests if r.role == role)
