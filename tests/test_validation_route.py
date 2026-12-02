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

    def test_solver_and_verifier_resource_routes(self):
        for config, backend in (
            ("[environment]\ngpus=1", "docker-gpu"),
            ("[verifier.environment]\ngpus=2", "docker-gpu"),
            ("[environment]\ngpus=0", "docker"),
            ('[environment]\nbackend="modal"\ngpus=1', "manual"),
            ('[environment]\ngpus=1\n[verifier.environment]\ntpu="v4"', "manual"),
        ):
            with self.subTest(config=config):
                self.assertEqual(self.select(config=config)["backend"], backend)

    def test_gpu_visibility_and_supported_models(self):
        from check_gpu_runner import check_devices
        cfg = {"verifier": {"environment": {"gpus": 2, "gpu_types": ["L4"]}}}
        check_devices(cfg, ["NVIDIA L4", "NVIDIA L4"])
        check_devices({"environment": {"gpus": 1, "gpu_types": ["any"]}}, ["NVIDIA H100"])
        a100 = {"environment": {"gpus": 1, "gpu_types": ["A100-80GB"]}}
        check_devices(a100, ["NVIDIA A100-SXM4-80GB"])
        with self.assertRaises(ValueError):
            check_devices(a100, ["NVIDIA A100-SXM4-40GB"])
        for devices in ([], ["NVIDIA L4"], ["NVIDIA L4", "NVIDIA L40"]):
            with self.subTest(devices=devices), self.assertRaises(ValueError):
                check_devices(cfg, devices)
