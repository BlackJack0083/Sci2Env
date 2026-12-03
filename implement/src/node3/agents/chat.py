"""ChatBackend: a model behind an OpenAI-compatible Chat Completions endpoint, or Anthropic's Messages API.

Settings come from the environment, under the names Sci2Env's workflows use:

  SCI2ENV_MODEL           model name; without it (or without the address) node3 uses no model
  SCI2ENV_MODEL_URL       where to send the request: the full endpoint, or a base
                          (https://host -> /v1/chat/completions is added; https://host/v1 -> /chat/completions)
  SCI2ENV_MODEL_KEY       the credential; may be empty for a gateway that takes anonymous requests
  SCI2ENV_MODEL_REVISION  optional; recorded with the model name in the run report
  NODE3_MODEL_MAX_TOKENS  optional; the token limit of one reply (default 32000; a deployment that
                          allows less is asked for half, and half again)

The credential lives in this object only. ``from_env`` takes it out of os.environ, so that no process
node3 starts can inherit it; it is not logged, and it is removed from every error text and log line.
Standard library only.

The pipeline writes what a role has to do (AgentRequest.task) and gives the materials
(AgentRequest.context); this module adds the reply format and reads files and data out of the reply.
Nothing the model writes is run or imported here.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, MutableMapping
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from node3.agents.base import AgentRequest, AgentResponse, ModelError, ReplyError, enforce_scope

PROTOCOL = """\
You are one step of an automated pipeline that turns a scientist's task proposal into a task package \
that runs and grades itself. Do exactly what the request says, from the materials given, and nothing else.

Reply format (a program reads your reply):
* Each file you produce goes into one block, with exactly the path that was asked for:
<<<FILE path/of/the/file>>>
the complete content of the file, as it is, without Markdown fences
<<<END>>>
* Data you are asked for goes into one block that holds one JSON object:
<<<DATA>>>
{"...": "..."}
<<<END>>>
* Nobody reads text outside the blocks. Leave it out, or keep it to two lines.
"""

BLOCK = re.compile(r"(?ms)^<<<(?:FILE[ \t]+(?P<path>[^>\n]+?)|DATA)>>>[ \t]*\n(?P<body>.*?)\n?^<<<END>>>[ \t]*$")
FENCE = re.compile(r"(?s)\A\s*```[\w+.-]*[ \t]*\n(.*?)\n?```\s*\Z")
THINK = re.compile(r"(?s)\A\s*<think>.*?</think>")
TRANSIENT = {408, 409, 425, 429, 500, 502, 503, 504, 529}
Transport = Callable[[str, dict, bytes, float], "tuple[int, str]"]


def endpoint(url: str) -> tuple[str, str]:
    """-> (the address to post to, "openai" | "anthropic"). A full endpoint is used as it is; only a bare
    host or a base that ends in /v1 gets the standard path added (never twice)."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ModelError("SCI2ENV_MODEL_URL is not an http(s) address")
    path = parts.path
    if not parts.query:
        path = path.rstrip("/")
        if not path:
            path = "/v1/chat/completions"
        elif path.endswith("/v1"):
            path += "/chat/completions"
    full = urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))
    return full, "anthropic" if path.rstrip("/").endswith("/v1/messages") else "openai"


def parse_reply(text: str) -> AgentResponse:
    """Files and data out of a reply. A fence around a whole block is dropped: models add them by habit."""
    files, data = {}, {}
    rest = BLOCK.sub("", THINK.sub("", text))
    for m in BLOCK.finditer(text):
        body = m.group("body")
        fenced = FENCE.match(body)
        if fenced:
            body = fenced.group(1)
        if m.group("path") is None:
            try:
                value = json.loads(body)
            except ValueError as exc:
                raise ReplyError(f"the DATA block is not valid JSON ({exc})") from None
            if not isinstance(value, dict):
                raise ReplyError("the DATA block must hold one JSON object")
            data.update(value)
        else:
            files[m.group("path").strip().strip("`'\"")] = body.rstrip("\n") + "\n"
    return AgentResponse(files=files, data=data, notes=" ".join(rest.split())[:500])


def render(request: AgentRequest) -> str:
    parts = [request.task.strip()]
    for name, value in request.context.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
        parts.append(f"===== {name} =====\n{text.strip()}")
    if request.allowed_outputs:
        parts.append("Files you may write: " + ", ".join(request.allowed_outputs))
    return "\n\n".join(parts)


def _urlopen(url: str, headers: dict, body: bytes, timeout: float) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - http(s) only, see endpoint()
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


class ChatBackend:
    name = "chat"
    roles = frozenset({"environment", "track_a", "track_b", "examples"})

    def __init__(self, model: str, url: str, key: str = "", revision: str = "", *, max_tokens: int = 32000,
                 timeout: float = 600.0, attempts: int = 3, log: Path | None = None,
                 transport: Transport = _urlopen, sleep: Callable[[float], None] = time.sleep):
        self.model, self.revision = model, revision
        self.url, self.surface = endpoint(url)
        self._key = key
        self.max_tokens, self.timeout, self.attempts = max_tokens, timeout, attempts
        self.log = log
        self._transport, self._sleep = transport, sleep
        self._limit_name = "max_tokens"
        self.calls: list[dict] = []  # role, seconds, ok: for the run report

    @classmethod
    def from_env(cls, env: MutableMapping[str, str] | None = None, **kwargs) -> "ChatBackend | None":
        """The backend the environment asks for, or None. The key is removed from ``env`` (os.environ by
        default) whether or not a backend is made: nothing node3 starts afterwards can inherit it."""
        env = os.environ if env is None else env
        key = env.pop("SCI2ENV_MODEL_KEY", "").strip()
        model, url = env.get("SCI2ENV_MODEL", "").strip(), env.get("SCI2ENV_MODEL_URL", "").strip()
        if not model or not url:
            return None
        limit = env.get("NODE3_MODEL_MAX_TOKENS", "").strip()
        if limit.isdigit():
            kwargs.setdefault("max_tokens", int(limit))
        return cls(model, url, key, env.get("SCI2ENV_MODEL_REVISION", "").strip(), **kwargs)

    def describe(self) -> dict:
        """What the run report says about the model: no address, no credential."""
        return {"name": self.model, "revision": self.revision,
                "endpoint_sha256": hashlib.sha256(self.url.encode()).hexdigest(),
                "calls": len(self.calls), "seconds": round(sum(c["seconds"] for c in self.calls), 1)}

    def scrub(self, text: str) -> str:
        return text.replace(self._key, "***") if self._key else text

    # ------------------------------------------------------------------ one request
    def _name(self) -> str:
        """The gateways Sci2Env configures take the bare model id on their standard routes."""
        standard = self._key and not urlsplit(self.url).query
        for prefix in ("openai/", "anthropic/"):
            if standard and self.model.startswith(prefix):
                return self.model[len(prefix):]
        return self.model

    def _request(self, system: str, user: str, limit_name: str, limit: int) -> tuple[dict, dict]:
        headers = {"Content-Type": "application/json", "User-Agent": "node3"}
        if self.surface == "anthropic":
            if self._key:
                headers["x-api-key"] = self._key
            headers["anthropic-version"] = "2023-06-01"
            return headers, {"model": self._name(), "max_tokens": limit, "system": system,
                             "messages": [{"role": "user", "content": user}]}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        return headers, {"model": self._name(), limit_name: limit,
                         "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}

    def _send(self, headers: dict, payload: dict) -> tuple[int, str]:
        body, last = json.dumps(payload).encode(), ""
        for attempt in range(self.attempts):
            if attempt:
                self._sleep(5.0 * 3 ** (attempt - 1))
            try:
                status, text = self._transport(self.url, headers, body, self.timeout)
            except OSError as exc:  # no connection, DNS, timeout
                last = f"{type(exc).__name__}: {exc}"
                continue
            if status not in TRANSIENT:
                return status, text
            last = f"HTTP {status}: {text[:300]}"
        raise ModelError(self.scrub(f"the model service did not answer after {self.attempts} attempts ({last})"))

    def _exchange(self, system: str, user: str) -> tuple[int, str]:
        """One request. A deployment may know the limit of a reply under the newer name only, or allow less
        than node3 asks for: on a 400 about tokens the other name is tried, then half the limit (down to
        4000). What worked is kept for the requests that follow."""
        other = "max_completion_tokens" if self._limit_name == "max_tokens" else "max_tokens"
        names = ["max_tokens"] if self.surface == "anthropic" else [self._limit_name, other]
        limit = self.max_tokens
        while True:
            for name in names:
                status, text = self._send(*self._request(system, user, name, limit))
                if status != 400 or "token" not in text.lower():
                    if status == 200:
                        self._limit_name, self.max_tokens = name, limit
                    return status, text
            if limit < 8000:
                return status, text
            limit //= 2

    def complete(self, system: str, user: str) -> str:
        status, text = self._exchange(system, user)
        if status != 200:
            raise ModelError(self.scrub(f"the model service answered HTTP {status}: {' '.join(text.split())[:400]}"))
        try:
            reply = json.loads(text)
            if self.surface == "anthropic":
                content = "".join(b.get("text", "") for b in reply["content"] if b.get("type") == "text")
                cut = reply.get("stop_reason") == "max_tokens"
            else:
                choice = reply["choices"][0]
                content, cut = choice["message"].get("content") or "", choice.get("finish_reason") == "length"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ModelError(self.scrub(f"the model service sent something that is not a completion: "
                                        f"{' '.join(text.split())[:300]}")) from None
        if cut:
            raise ModelError(f"the reply was cut off at the limit of {self.max_tokens} tokens "
                             "(raise NODE3_MODEL_MAX_TOKENS, or the model's own limit is lower)")
        if not content.strip():
            raise ModelError("the model sent an empty reply")
        return content

    # ------------------------------------------------------------------ AgentBackend
    def run(self, request: AgentRequest) -> AgentResponse:
        prompt, t0, reply, error = render(request), time.time(), "", ""
        try:
            reply = self.complete(PROTOCOL, prompt)
            return enforce_scope(request, parse_reply(reply))
        except (ModelError, ValueError) as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            seconds = round(time.time() - t0, 1)
            self.calls.append({"role": request.role, "seconds": seconds, "ok": not error})
            if self.log is not None:
                self.log.parent.mkdir(parents=True, exist_ok=True)
                entry = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "role": request.role,
                         "model": self.model, "seconds": seconds, "error": error, "prompt": prompt, "reply": reply}
                with open(self.log, "a", encoding="utf-8") as fh:
                    fh.write(self.scrub(json.dumps(entry, ensure_ascii=False)) + "\n")
