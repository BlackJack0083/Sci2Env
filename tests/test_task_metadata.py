"""Exercise PR metadata workflows without allocating a runner or calling GitHub."""

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import classify_task_pr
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

    @unittest.skipIf(sys.version_info < (3, 11), "The Ubuntu labeling job uses stdlib tomllib")
    def test_gpu_workflow_reads_only_changed_manifests(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/auto-label-gpu.yml"
        step = yaml.safe_load(workflow.read_text())["jobs"]["label"]["steps"][0]["run"]
        # Exercise the actual workflow and jq selector with a local GitHub API fixture.
        github = """
gh() {
  case "$*" in
    *"/files --jq "*) jq -r "${!#}" <<< "$FILES" ;;
    *"/contents/"*) echo "$MANIFEST"; return "$API_RC" ;;
    *"/pulls/1 --jq "*) echo "$LIVE_HEAD" ;;
    *"/labels --jq "*) echo "$HAS_LABEL" ;;
    "api --silent repos/o/r/labels/gpu") return 0 ;;
    "pr edit "*) echo "EDIT $*" ;;
    *) return 2 ;;
  esac
}
"""
        for filename, status, manifest, has_label, head, rc, expected in (
            ("task.toml", "added", "[environment]\ngpus=1", "false", "abc", 0, "--add-label"),
            ("task.toml", "modified", "[verifier.environment]\ngpus=2", "false", "abc", 0, "--add-label"),
            ("task.toml", "modified", "[metadata]\ngpus=2", "true", "abc", 0, "--remove-label"),
            ("task.toml", "removed", "", "true", "abc", 0, "--remove-label"),
            ("tests/test.sh", "modified", "", "false", "abc", 1, ""),
            ("task.toml", "added", "[environment]\ngpus=1", "false", "new-head", 0, ""),
            ("task.toml", "modified", "", "true", "abc", 1, "error"),
        ):
            with self.subTest(filename=filename, status=status, manifest=manifest, head=head, rc=rc):
                env = dict(os.environ, PATH=f"{Path(sys.executable).parent}:{os.environ['PATH']}",
                           REPO="o/r", PR="1", LABEL="gpu", HEAD_SHA="abc", LIVE_HEAD=head,
                           FILES=json.dumps([{"filename": TASK + "/" + filename, "status": status}]),
                           HAS_LABEL=has_label, MANIFEST=manifest, API_RC=str(rc))
                result = subprocess.run(["bash", "-c", github + step], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, expected != "error", result.stderr)
                if expected.startswith("--"):
                    self.assertIn(expected + " gpu", result.stdout)
                else:
                    self.assertNotIn("EDIT ", result.stdout)

    def test_overview_links_to_pinned_task_files(self):
        root = [{"name": "river", "type": "dir", "sha": "tree"}]
        tree = {"truncated": False, "tree": [{"type": "blob", "path": "data/<a>.txt"}]}
        with (patch("task_overview.pr_files", return_value=[CHANGE]),
              patch("task_overview.subprocess.check_output", side_effect=map(json.dumps, (root, tree))),
              redirect_stdout(io.StringIO()) as output):
            task_overview.overview("o/r", 1, "abc", "https://github.com")
        self.assertIn("/blob/abc/" + TASK + "/data/%3Ca%3E.txt", output.getvalue())
        self.assertIn("data/&lt;a&gt;.txt", output.getvalue())
