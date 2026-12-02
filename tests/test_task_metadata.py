"""Exercise PR metadata workflows without allocating a runner or calling GitHub."""

import base64
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import classify_task_pr
import pr_gpu
import task_overview


TASK = "tasks/earth/geography/river"
CHANGE = {"filename": TASK + "/tests/test.sh", "status": "modified"}


class MetadataTest(unittest.TestCase):
    def test_new_task_fix_and_infra(self):
        for change, label, infra in (
            ({"filename": TASK + "/instruction.md", "status": "added"}, "new task", False),
            (CHANGE, "task fix", False),
            ({"filename": "README.md", "status": "modified"}, "", True),
        ):
            with self.subTest(change=change), patch("classify_task_pr.pr_files", return_value=[change]):
                self.assertEqual(classify_task_pr.classify("o/r", 1), label)
                self.assertEqual(classify_task_pr.is_infra("o/r", 1), infra)

    def test_gpu_label_considers_unchanged_verifier_manifest(self):
        manifest = base64.b64encode(b"[verifier.environment]\ngpus=1").decode()
        result = subprocess.CompletedProcess([], 0, json.dumps({"content": manifest}), "")
        with (patch("pr_gpu.pr_files", return_value=[CHANGE]),
              patch("pr_gpu.subprocess.run", return_value=result) as read):
            self.assertTrue(pr_gpu.requests_gpu("o/r", 1, "abc"))
            self.assertIn(TASK + "/task.toml?ref=abc", read.call_args.args[0][-1])

    def test_unavailable_gpu_manifest(self):
        with (patch("pr_gpu.pr_files", return_value=[CHANGE]),
              patch("pr_gpu.subprocess.run") as read):
            read.return_value = subprocess.CompletedProcess([], 1, "", "gh: Not Found (HTTP 404)")
            self.assertFalse(pr_gpu.requests_gpu("o/r", 1, "abc"))
            read.return_value = subprocess.CompletedProcess([], 1, "", "gh: Server Error (HTTP 500)")
            with self.assertRaises(subprocess.CalledProcessError):
                pr_gpu.requests_gpu("o/r", 1, "abc")

    def test_overview_links_to_pinned_task_files(self):
        root = [{"name": "river", "type": "dir", "sha": "tree"}]
        tree = {"truncated": False, "tree": [{"type": "blob", "path": "data/<a>.txt"}]}
        with (patch("task_overview.pr_files", return_value=[CHANGE]),
              patch("task_overview.subprocess.check_output", side_effect=map(json.dumps, (root, tree))),
              redirect_stdout(io.StringIO()) as output):
            task_overview.overview("o/r", 1, "abc", "https://github.com")
        self.assertIn("/blob/abc/" + TASK + "/data/%3Ca%3E.txt", output.getvalue())
        self.assertIn("data/&lt;a&gt;.txt", output.getvalue())
