"""Check proposal model routing and the HTTP bodies sent by both clients."""
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from threading import Thread
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci_checks"))
import rubric_review


class ProposalProtocolsTest(unittest.TestCase):
    def test_direct_and_gateway_routes(self):
        cases = [
            ("direct", "claude-test", "anthropic", "https://api.anthropic.com/v1/messages", "ANTHROPIC_API_KEY"),
            ("direct", "gpt-test", "openai", "https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY"),
            ("ppapi", "anthropic/claude-test", "anthropic", "https://app-us.ppapi.ai/v1/messages", "PPAPI_API_KEY"),
        ]
        for provider, model, surface, url, key in cases:
            with self.subTest(provider=provider, model=model), patch.dict(os.environ, {}, clear=True), patch.dict(
                    rubric_review.LLM_CONFIG, llm_provider=provider):
                route = rubric_review.review_model(model)
                self.assertEqual((route["surface"], route["endpoint"], route["api_key_secret"]), (surface, url, key))

    def test_cli_sends_markdown_images_using_each_wire_protocol(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, self.headers, body))
                status = 200
                if body["model"] == "gpt-test" and "max_completion_tokens" in body:
                    status = 400
                    result = {"error": {"message": "Unknown parameter max_completion_tokens"}}
                elif self.path.endswith("/messages"):
                    result = {"type": "message", "id": "msg_test", "role": "assistant", "model": body["model"],
                              "content": [{"type": "thinking", "thinking": "internal", "signature": "sig"},
                                          {"type": "text", "text": "Decision: Accept"}],
                              "stop_reason": "end_turn", "stop_sequence": None,
                              "usage": {"input_tokens": 8, "output_tokens": 4}}
                else:
                    result = {"choices": [{"message": {"content": "Decision: Accept"}}]}
                data = json.dumps(result).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as directory:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                root = Path(directory)
                (root / "curve.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                proposal = root / "proposal.md"
                proposal.write_text("Measure the period. ![curve](curve.png)")
                rubric = root / "rubric.md"
                rubric.write_text("Review rubric")
                for model, path in [("anthropic/claude-test", "/gateway/v1/messages"),
                                    ("ecnu-max", "/open/api/v1/chat/completions"),
                                    ("openai/gpt-test", "/v1/chat/completions"),
                                    ("lab-model", "/custom?slot=a&slot=b")]:
                    url = f"http://127.0.0.1:{server.server_port}{path}"
                    env = {"SCI2ENV_MODEL_URL": url, "SCI2ENV_MODEL_KEY": "test-only", "NO_PROXY": "*"}
                    if model == "lab-model":
                        del env["SCI2ENV_MODEL_KEY"]
                    with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", [
                            "rubric_review.py", "-m", model, "-r", str(rubric), str(proposal)]), redirect_stdout(StringIO()) as out:
                        rubric_review.main()
                        self.assertEqual(json.loads(out.getvalue())["decision"], "Accept")
            finally:
                server.shutdown()
                worker.join()

        (path, headers, body), (chat_path, chat_headers, chat), modern, legacy, custom = calls
        self.assertEqual(path, "/gateway/v1/messages")
        self.assertEqual(headers["Authorization"], "Bearer test-only")
        self.assertTrue(headers["anthropic-version"])
        self.assertEqual((body["system"], body["model"]), ("Review rubric", "claude-test"))
        self.assertGreater(body["max_tokens"], 0)
        self.assertEqual([message["role"] for message in body["messages"]], ["user"])
        source = body["messages"][0]["content"][0]["source"]
        self.assertEqual((source["type"], source["media_type"]), ("base64", "image/png"))
        self.assertEqual(chat_path, "/open/api/v1/chat/completions")
        self.assertEqual(chat_headers["Authorization"], "Bearer test-only")
        self.assertEqual(chat["messages"][0], {"role": "system", "content": "Review rubric"})
        self.assertEqual(chat["messages"][1]["content"][0]["image_url"]["url"], "data:image/png;base64," + source["data"])
        self.assertEqual(chat["max_completion_tokens"], 4096)
        self.assertEqual(modern[2]["model"], "gpt-test")
        self.assertEqual(modern[2]["max_completion_tokens"], 4096)
        self.assertEqual(legacy[2]["max_tokens"], 4096)
        self.assertNotIn("max_completion_tokens", legacy[2])
        self.assertEqual(custom[0], "/custom?slot=a&slot=b")
        self.assertIsNone(custom[1]["Authorization"])
