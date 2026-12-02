"""Exercise the write-back trigger without a GitHub runner."""

import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
from validation_route import route


class WritebackTest(unittest.TestCase):
    task = "tasks/earth/geography/river"

    def select(self, paths=("tests/test.sh",), config="", approved=True, prior=True, current="new"):
        def api(path):
            if path.endswith("/pulls/1"):
                return {"state": "open", "head": {"sha": current}, "base": {"ref": "main"}}
            if "/compare/" in path:
                return {"status": "ahead", "files": [{"filename": self.task + "/" + p} for p in paths]}
            if "/contents/" in path:
                return [{"name": "task.toml", "type": "file", "sha": "config"}]
            if path.endswith("/git/blobs/config"):
                return {"content": base64.b64encode(config.encode()).decode()}
            self.fail(path)

        verdict = {"state": "approved", "path": self.task} if approved else {}
        with (patch("validation_route.api", side_effect=api),
              patch("validation_route.current_verdict", return_value=verdict),
              patch("validation_route.same_materials", return_value=prior)):
            return route("repos/example/repo", 1, "old", "new", "main")

    def test_approved_writeback_uses_docker(self):
        self.assertEqual(self.select(), {"task": self.task, "backend": "docker"})

    def test_before_approval_or_approval_on_new_head(self):
        self.assertFalse(self.select(approved=False))
        self.assertFalse(self.select(prior=False))

    def test_documentation_or_superseded_head(self):
        self.assertFalse(self.select(paths=("solution/solution.md",)))
        self.assertFalse(self.select(current="newer"))

    def test_dedicated_resources(self):
        for cfg in ('[environment]\ngpus=1', '[environment]\nbackend="modal"', '[verifier.environment]\ngpus=1'):
            with self.subTest(cfg=cfg):
                self.assertEqual(self.select(config=cfg)["backend"], "manual")
