"""Exercise the implementation publisher with real Git objects and a local PR ref."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import proposal_implement as impl


class ImplementationTest(unittest.TestCase):
    task = "tasks/physics/astronomy/lightcurve"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.repo = root / "repo"
        self.remote = root / "remote.git"
        self.bundle = root / "bundle"
        self.bundle.mkdir()
        self.repo.mkdir()
        self.remote.mkdir()
        self.git = lambda *args: impl.git(self.repo, *args)
        self.git("init", "-q", "-b", "proposal")
        self.git("config", "user.name", "Tester")
        self.git("config", "user.email", "test@example.org")
        self.dir = self.repo / self.task
        self.dir.mkdir(parents=True)
        (self.dir / "instruction.md").write_text("Scientific proposal")
        self.git("add", ".")
        self.git("commit", "-qm", "proposal")
        self.head = self.git("rev-parse", "HEAD").decode().strip()
        impl.git(self.remote, "init", "-q", "--bare")
        self.git("push", "-q", str(self.remote), "HEAD:refs/heads/proposal", "HEAD:refs/pull/1/head")
        self.record = {"path": self.task, "state": "approved", "head": self.head, "source_comment": 11, "image_paths": []}
        self.report = {"task": "lightcurve", "profile": "sci2env", "sandbox": "docker", "verdict": "VERIFIED",
                       "gates": [{"gate": g, "status": "PASS", "mode": "docker"} for g in impl.GATES],
                       "stages": [{"stage": "WriteBack", "status": "ok"}], "written_back": []}
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"TASK": self.task, "DECISION": "11", "GIT_CONFIG_COUNT": "1",
                                "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
                                "GIT_CONFIG_VALUE_0": "https://github.com/o/r.git"}).start()
        pr = {"state": "open", "base": {"ref": "main"}, "head": {"sha": self.head, "ref": "proposal", "repo": {"full_name": "o/r"}}}
        patch.object(impl, "api", return_value=pr).start()
        patch.object(impl, "current_verdict", return_value=self.record).start()

    def publish(self):
        (self.bundle / "run.json").write_text(json.dumps(self.report))
        (self.bundle / "runtime.patch").write_bytes(self.git("diff", "--cached", "--binary", self.head))
        return impl.publish("o/r", 1, "main", self.head, self.bundle)

    def add(self, path, data):
        (self.dir / path).parent.mkdir(parents=True, exist_ok=True)
        (self.dir / path).write_bytes(data)
        self.git("add", ".")
        self.report["written_back"].append(path)

    def test_publishes_only_verified_changes_and_preserves_parent(self):
        self.add("environment/data/sample.bin", b"data\x00\x01")
        commit = self.publish()
        self.assertEqual(impl.git(self.remote, "rev-parse", "proposal^").decode().strip(), self.head)
        self.assertEqual(impl.git(self.remote, "show", f"{commit}:{self.task}/environment/data/sample.bin"), b"data\x00\x01")
        self.add("tests/test.sh", b"test")
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish()  # The branch has moved even though the mocked PR API still serves its old head.

    def test_verified_noop_and_unapproved_retry(self):
        self.assertEqual(self.publish(), self.head)
        self.record["state"] = "revision-requested"
        with self.assertRaises(ValueError):
            self.publish()

    def test_skipped_gate_prevents_publish(self):
        self.report["gates"][0]["status"] = "SKIPPED"
        with self.assertRaises(ValueError):
            self.publish()

    def test_protected_material_and_manifest_mismatch(self):
        self.add("instruction.md", b"different")
        with self.assertRaises(ValueError):
            self.publish()
        self.git("reset", "-q", self.head, "--", self.task)
        self.add("environment/Dockerfile", b"FROM scratch")
        self.report["written_back"] = []
        with self.assertRaises(ValueError):
            self.publish()
