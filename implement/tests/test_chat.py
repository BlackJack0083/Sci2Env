"""The model client: where it sends a request, what it sends, how it reads the reply, and that the
credential stays inside it. No test touches the network: the transport is a function."""

from __future__ import annotations

import hashlib
import json

import pytest

from node3.agents import AgentRequest, ChatBackend, ModelError, OutputScopeError, ReplyError
from node3.agents.chat import PROTOCOL, endpoint, parse_reply, render

KEY = "made-up-key-0123456789abcdef"
REQUEST = AgentRequest(role="track_a", task="Write the program.", context={"statement": "add the numbers", "inputs": [{"path": "/root/x"}]},
                       allowed_outputs=["solution/node3_solve.py"])
FILE = "<<<FILE solution/node3_solve.py>>>\nprint(1)\n<<<END>>>\n"


def completion(text: str, finish: str = "stop") -> tuple[int, str]:
    return 200, json.dumps({"choices": [{"message": {"content": text, "reasoning_content": "thinking"}, "finish_reason": finish}]})


class Wire:
    """A transport that answers from a list and keeps what it was sent."""

    def __init__(self, *answers):
        self.answers, self.sent, self.slept = list(answers), [], []

    def __call__(self, url, headers, body, timeout):
        self.sent.append({"url": url, "headers": headers, "body": json.loads(body)})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def backend(self, url="https://gateway.example/v1", key=KEY, model="some-model", **kw) -> ChatBackend:
        return ChatBackend(model, url, key, transport=self, sleep=self.slept.append, **kw)


@pytest.mark.parametrize("given, posted, surface", [
    ("https://h.example", "https://h.example/v1/chat/completions", "openai"),
    ("https://h.example/", "https://h.example/v1/chat/completions", "openai"),
    ("https://h.example/v1", "https://h.example/v1/chat/completions", "openai"),
    ("https://h.example/open/api/v1/", "https://h.example/open/api/v1/chat/completions", "openai"),
    ("https://h.example/open/api/v1/chat/completions", "https://h.example/open/api/v1/chat/completions", "openai"),  # never twice
    ("https://h.example/v1/messages", "https://h.example/v1/messages", "anthropic"),
    ("https://h.example/deployments/x?api-version=1", "https://h.example/deployments/x?api-version=1", "openai"),
    ("http://10.0.0.5:8000/generate", "http://10.0.0.5:8000/generate", "openai"),
])
def test_where_a_request_goes(given, posted, surface):
    assert endpoint(given) == (posted, surface)


def test_an_address_that_is_none_is_refused():
    for bad in ("", "gateway.example/v1", "ftp://h.example/v1"):
        with pytest.raises(ModelError):
            endpoint(bad)


def test_no_model_without_name_and_address():
    assert ChatBackend.from_env({}) is None
    assert ChatBackend.from_env({"SCI2ENV_MODEL": "m"}) is None
    assert ChatBackend.from_env({"SCI2ENV_MODEL_URL": "https://h.example"}) is None
    env = {"SCI2ENV_MODEL": " m ", "SCI2ENV_MODEL_URL": "https://h.example/v1", "SCI2ENV_MODEL_KEY": KEY,
           "SCI2ENV_MODEL_REVISION": "2026-11", "NODE3_MODEL_MAX_TOKENS": "9000"}
    backend = ChatBackend.from_env(env)
    assert (backend.model, backend.revision, backend.max_tokens) == ("m", "2026-11", 9000)
    assert "SCI2ENV_MODEL_KEY" not in env  # taken out: nothing started later can inherit it
    env = {"SCI2ENV_MODEL_KEY": KEY}
    assert ChatBackend.from_env(env) is None and env == {}  # also when no backend is made


def test_a_chat_completions_request():
    wire = Wire(completion(FILE))
    response = wire.backend().run(REQUEST)
    assert response.files == {"solution/node3_solve.py": "print(1)\n"}
    sent = wire.sent[0]
    assert sent["url"] == "https://gateway.example/v1/chat/completions"
    assert sent["headers"]["Authorization"] == f"Bearer {KEY}" and sent["headers"]["User-Agent"] == "node3"
    assert sent["body"]["model"] == "some-model" and sent["body"]["max_tokens"] == 32000
    system, user = sent["body"]["messages"]
    assert system == {"role": "system", "content": PROTOCOL} and user["role"] == "user"
    assert user["content"] == render(REQUEST) and "===== statement =====\nadd the numbers" in user["content"]
    assert '"path": "/root/x"' in user["content"] and user["content"].endswith("Files you may write: solution/node3_solve.py")


def test_a_gateway_that_takes_anonymous_requests_gets_no_credential():
    wire = Wire(completion(FILE))
    wire.backend(key="", model="openai/some-model").run(REQUEST)
    assert "Authorization" not in wire.sent[0]["headers"]
    assert wire.sent[0]["body"]["model"] == "openai/some-model"  # a deployment's own name is sent as it is


def test_the_provider_prefix_is_dropped_on_a_standard_route():
    wire = Wire(completion(FILE))
    wire.backend(model="openai/some-model").run(REQUEST)
    assert wire.sent[0]["body"]["model"] == "some-model"


def test_a_messages_request():
    wire = Wire((200, json.dumps({"content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": FILE}],
                                  "stop_reason": "end_turn"})))
    response = wire.backend(url="https://api.example/v1/messages", model="anthropic/claude-x").run(REQUEST)
    assert response.files == {"solution/node3_solve.py": "print(1)\n"}
    sent = wire.sent[0]
    assert sent["headers"]["x-api-key"] == KEY and sent["headers"]["anthropic-version"] and "Authorization" not in sent["headers"]
    assert sent["body"]["system"] == PROTOCOL and sent["body"]["max_tokens"] == 32000 and sent["body"]["model"] == "claude-x"
    assert sent["body"]["messages"] == [{"role": "user", "content": render(REQUEST)}]


def test_a_busy_service_is_asked_again():
    wire = Wire((503, "busy"), OSError("connection reset"), completion(FILE))
    assert wire.backend().run(REQUEST).files
    assert len(wire.sent) == 3 and wire.slept == [5.0, 15.0]


def test_a_service_that_stays_down_is_a_model_error_without_the_key():
    wire = Wire(*[(429, f"slow down, {KEY}")] * 3)
    backend = wire.backend()
    with pytest.raises(ModelError) as exc:
        backend.run(REQUEST)
    assert "3 attempts" in str(exc.value) and "HTTP 429" in str(exc.value) and KEY not in str(exc.value)
    assert backend.calls == [{"role": "track_a", "seconds": backend.calls[0]["seconds"], "ok": False}]


def test_a_refused_request_is_not_repeated_and_never_shows_the_key():
    wire = Wire((401, json.dumps({"error": {"message": f"Incorrect API key provided: {KEY}"}})))
    with pytest.raises(ModelError) as exc:
        wire.backend().run(REQUEST)
    assert len(wire.sent) == 1 and "HTTP 401" in str(exc.value) and KEY not in str(exc.value) and "***" in str(exc.value)


def test_a_deployment_that_wants_the_newer_limit_name_gets_it():
    wire = Wire((400, json.dumps({"error": {"message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens'."}})),
                completion(FILE), completion(FILE))
    backend = wire.backend()
    assert backend.run(REQUEST).files
    assert "max_tokens" in wire.sent[0]["body"] and "max_tokens" not in wire.sent[1]["body"]
    assert wire.sent[1]["body"]["max_completion_tokens"] == 32000
    backend.run(REQUEST)
    assert "max_completion_tokens" in wire.sent[2]["body"]  # remembered for the next request


def test_a_deployment_that_allows_less_is_asked_for_less():
    too_much = (400, json.dumps({"error": {"message": "max_tokens is too large: this model supports at most 8192 completion tokens"}}))
    wire = Wire(*[too_much] * 4, completion(FILE), completion(FILE))
    backend = wire.backend()
    assert backend.run(REQUEST).files
    asked = [{k: v for k, v in s["body"].items() if k.startswith("max_")} for s in wire.sent]
    assert asked == [{"max_tokens": 32000}, {"max_completion_tokens": 32000}, {"max_tokens": 16000},
                     {"max_completion_tokens": 16000}, {"max_tokens": 8000}]
    backend.run(REQUEST)
    assert wire.sent[-1]["body"]["max_tokens"] == 8000 and len(wire.sent) == 6  # kept: no second search
    never = Wire(*[too_much] * 8)
    with pytest.raises(ModelError, match="HTTP 400"):
        never.backend().run(REQUEST)
    assert never.sent[-1]["body"] == {**never.sent[-1]["body"], "max_completion_tokens": 4000} and len(never.sent) == 8
    one_name = Wire(too_much, (200, json.dumps({"content": [{"type": "text", "text": FILE}], "stop_reason": "end_turn"})))
    one_name.backend(url="https://api.example/v1/messages").run(REQUEST)
    assert [s["body"]["max_tokens"] for s in one_name.sent] == [32000, 16000]  # the Messages format has one name


@pytest.mark.parametrize("answer, said", [
    (completion(FILE, finish="length"), "cut off"),
    (completion("   "), "empty reply"),
    ((200, "<html>gateway</html>"), "not a completion"),
    ((200, json.dumps({"choices": []})), "not a completion"),
    ((400, "bad request"), "HTTP 400"),
])
def test_replies_that_cannot_be_used(answer, said):
    with pytest.raises(ModelError, match=said):
        Wire(answer).backend().run(REQUEST)


def test_reading_a_reply():
    reply = ("<think>let me see</think>\nHere you are.\n<<<FILE solution/node3_solve.py>>>\n```python\nimport json\n\nprint(1)\n```\n<<<END>>>\n"
             "<<<DATA>>>\n{\"pip\": {\"numpy\": \"2.1.3\"}}\n<<<END>>>\nDone.")
    response = parse_reply(reply)
    assert response.files == {"solution/node3_solve.py": "import json\n\nprint(1)\n"}  # the fence is dropped
    assert response.data == {"pip": {"numpy": "2.1.3"}} and response.notes == "Here you are. Done."
    assert parse_reply("no blocks at all").files == {}
    for broken in ("<<<DATA>>>\n{not json}\n<<<END>>>", "<<<DATA>>>\n[1, 2]\n<<<END>>>"):
        with pytest.raises(ReplyError):
            parse_reply(broken)


def test_a_file_outside_the_request_is_refused():
    for path in ("tests/node3_checks.py", "/etc/passwd", "solution/../tests/x.py"):
        with pytest.raises(OutputScopeError):
            Wire(completion(f"<<<FILE {path}>>>\nx = 1\n<<<END>>>")).backend().run(REQUEST)


def test_the_log_holds_the_exchange_and_never_the_key(tmp_path):
    log = tmp_path / "runs" / "task" / "model_calls.jsonl"
    wire = Wire(completion(FILE + f"\nby the way your key is {KEY}"), (401, f"bad key {KEY}"))
    backend = wire.backend(log=log)
    backend.run(REQUEST)
    with pytest.raises(ModelError):
        backend.run(REQUEST)
    text = log.read_text()
    first, second = map(json.loads, text.splitlines())
    assert KEY not in text and "***" in text
    assert first["role"] == "track_a" and first["prompt"] == render(REQUEST) and "print(1)" in first["reply"] and first["error"] == ""
    assert second["reply"] == "" and "HTTP 401" in second["error"]


def test_what_the_report_says_about_the_model():
    wire = Wire(completion(FILE))
    backend = wire.backend(url="https://gateway.example/v1", revision="r7")
    backend.run(REQUEST)
    said = backend.describe()
    assert said["name"] == "some-model" and said["revision"] == "r7" and said["calls"] == 1
    assert said["endpoint_sha256"] == hashlib.sha256(b"https://gateway.example/v1/chat/completions").hexdigest()
    assert "gateway.example" not in json.dumps(said) and KEY not in json.dumps(said)
