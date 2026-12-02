"""Cover the replay contract between an archived /run and a later verifier."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
from trial_archive import digest, pack, publish, restore
from trial_replay import bind_analysis_task, find_source, solver_signature, write_report


class ReplayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        self.job = Path("job")
        self.trial = self.job / "river__1"
        self.artifacts = self.trial / "artifacts"
        self.artifacts.mkdir(parents=True)
        self.record = {"id": "one", "trial_name": "river__1", "config": {"task": {"path": "/old/task"}},
                       "verifier_result": {"rewards": {"reward": 0.4}}}
        (self.trial / "result.json").write_text(json.dumps(self.record))
        self.archive = Path("record.tar.gz")

    def test_roundtrip_and_regrade(self):
        (self.artifacts / "empty").mkdir()
        (self.artifacts / "events.csv").write_bytes(b"date,reach\n2025-01-02,7\n")
        (self.trial / "trace.txt").write_text("test-secret-value")
        with patch.dict(os.environ, {"TEMP_SECRET": "test-secret-value"}):
            pack(self.job, self.archive)
        target = Path("recorded")
        restore(self.archive, digest(self.archive), target)
        self.assertTrue((target / "river__1/artifacts/empty").is_dir())
        self.assertEqual((target / "river__1/artifacts/events.csv").read_bytes(), (self.artifacts / "events.csv").read_bytes())
        self.assertEqual((target / "river__1/trace.txt").read_text(), "REDACTED")
        new = Path("out/verify/rescored")
        new.mkdir(parents=True)
        (new / "config.json").write_text(json.dumps({"source_trial": {"trial_id": "one"}}))
        (new / "result.json").write_text(json.dumps({"verifier_result": {"rewards": {"reward": 0.8}}}))
        write_report("verify", "aaa", "bbb", "tasks/a/b/c", "runs/1/1")
        row = json.loads(Path("report.json").read_text())["results"][0]
        self.assertEqual((row["before"], row["after"]), ({"reward": 0.4}, {"reward": 0.8}))
        with self.assertRaises(ValueError):
            restore(self.archive, "bad", Path("untrusted"))

    def test_source_selection(self):
        def comment(run, attempt, author="github-actions[bot]"):
            return {"body": f"<!-- sci2env-trials run={run} attempt={attempt} -->", "user": {"login": author}}
        comments = [comment(2, 2), comment(3, 1), comment(4, 1, "expert")]
        self.assertEqual(find_source("/analyze", comments), (3, 1))
        self.assertEqual(find_source("/verify run_id=2 attempt=2", comments), (2, 2))
        with self.assertRaises(ValueError):
            find_source("/verify run_id=4", comments)

    def test_archive_rejects_links_modified_answers_and_traversal(self):
        (self.artifacts / "link").symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            pack(self.job, self.archive)
        (self.artifacts / "link").unlink()
        (self.artifacts / "answer").write_text("secret-answer-long")
        with patch.dict(os.environ, {"TEMP_SECRET": "secret-answer-long"}), self.assertRaises(ValueError):
            pack(self.job, self.archive)
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.addfile(tarfile.TarInfo("../escaped"), io.BytesIO())
        with self.assertRaises((ValueError, tarfile.TarError)):
            restore(self.archive, digest(self.archive), Path("dest"))
        self.assertFalse(Path("escaped").exists())

    def test_only_complete_attempt_can_publish(self):
        receipt = {"source": "runs/1/2", "index": 0, "sha256": "abc"}
        Path("receipt-0.json").write_text(json.dumps(receipt))
        models = [{"agent": "a", "model": "m"}] * 2
        with patch("trial_archive.transfer") as put:
            with self.assertRaises(FileNotFoundError):
                publish(Path("."), models, "runs/1/2", {})
            with self.assertRaises(ValueError):
                publish(Path("."), models[:1], "runs/1/3", {})
            put.assert_not_called()

    def test_analysis_binds_pinned_task(self):
        task = Path("pr/task")
        task.mkdir(parents=True)
        (task / "instruction.md").touch()
        bind_analysis_task(self.job, task)
        record = json.loads((self.trial / "result.json").read_text())
        self.assertEqual(record["config"]["task"]["path"], str(task.resolve()))

    def test_verifier_changes_and_solver_visible_changes(self):
        task = Path("tasks/a/b/river")
        for folder in ("data", "tools", "tests"):
            (task / folder).mkdir(parents=True)
            (task / folder / "sample").write_text("old")
        (task / "task.toml").write_text("[environment]\ngpus=0\n")
        subprocess.run(["git", "init", "-q"], check=True)
        def commit():
            subprocess.run(["git", "add", "."], check=True)
            subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                            "commit", "-qm", "fixture"], check=True)
            return solver_signature(".", str(task))
        old = commit()
        (task / "tests/sample").write_text("new")
        self.assertEqual(old, commit())
        for folder in ("tools", "data"):
            (task / folder / "sample").write_text("new")
            new = commit()
            self.assertNotEqual(old, new)
            old = new
