"""Tests for the trusted review result and request boundaries."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import tempfile
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
try:
    import sandbox_jobs as jobs
except ModuleNotFoundError as exc:
    if exc.name not in {"boto3", "botocore", "requests"}:
        raise
    raise unittest.SkipTest("Run with the Lab CLI dependencies installed") from exc


class LabReviewTest(unittest.TestCase):
    def collect(self, done, report, expires=0):
        data = {
            "request.json": json.dumps({"expires": expires, "sha": "a", "pr": 5, "model": "test"}),
            "complete.json": json.dumps(done) if done else None,
            "sandbox.json": '{"id":"my-sandbox"}',
            "rubric.toml": b'[[criteria]]\nname="units"',
            "check_report.json": json.dumps(report) if report else None,
        }
        store = Mock()
        store.read.side_effect = lambda key: data[key.rsplit("/", 1)[1]]
        h = Mock()
        return jobs.collect("5/1", store, h), h

    def test_concurrent_duplicate_request_is_reserved_once(self):
        entries = {}
        store = Mock()
        store.read.side_effect = entries.get
        store.put.side_effect = entries.__setitem__
        job = {"sha": "a", "task": "demo", "model": "test"}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"SCI2ENV_LOCK_DIR": directory}):
            with ThreadPoolExecutor(4) as pool:
                result = list(pool.map(lambda _: jobs.reserve("5/42", job, store), range(8)))
            self.assertEqual(sum(result), 1)
            with self.assertRaises(ValueError):
                jobs.reserve("5/42", dict(job, sha="b"), store)

    def test_pending_keeps_sandbox(self):
        result, h = self.collect(None, None, expires=1e15)
        self.assertEqual(result["status"], "pending")
        h.release.assert_not_called()

    def test_timeout_releases_own_instance(self):
        result, h = self.collect(None, None)
        self.assertEqual(result["status"], "error")
        h.release.assert_called_once_with("my-sandbox")

    def test_finding_is_not_an_infrastructure_failure(self):
        check = {"outcome": "fail", "explanation": "Missing units"}
        result, _ = self.collect({"stage": "judge", "exit_code": 0},
                                 {"results": [{"checks": {"units": check}}]})
        self.assertEqual(result["status"], "findings")
        self.assertIn("Missing units", jobs.comment_body(result))

    def test_partial_report_cannot_pass(self):
        result, _ = self.collect({"stage": "judge", "exit_code": 0},
                                 {"results": [{"checks": {}}]})
        self.assertEqual(result["status"], "error")

    def test_stale_result_makes_no_publish_request(self):
        with patch.object(jobs.requests, "Session") as session:
            jobs.publish({"current": False}, "owner/repo", 10)
            session.assert_not_called()

    def test_publish_updates_only_this_pr_placeholder(self):
        base = "https://api.github.com/repos/owner/repo"
        result = {"pr": 5, "sha": "abc", "current": True, "model": "test",
                  "status": "findings", "feedback": "units [fail]  Missing units", "run_id": "5/101"}
        pr = Mock()
        pr.json.return_value = {"state": "open", "head": {"sha": "abc"}}
        comment = Mock()
        comment.json.return_value = {"issue_url": base + "/issues/5", "body": "<!-- sci2env-lab-review --> `abc`"}
        with patch.dict(os.environ, {"GH_TOKEN": "test"}), patch.object(jobs.requests, "Session") as session:
            client = session.return_value
            client.get.side_effect = [pr, comment, pr, comment]
            jobs.publish(result, "owner/repo", 101)
            client.patch.assert_called_once_with(base + "/issues/comments/101",
                                                 json={"body": jobs.comment_body(result)}, timeout=20)
            comment.json.return_value["issue_url"] = base + "/issues/6"
            with self.assertRaises(ValueError):
                jobs.publish(result, "owner/repo", 101)

    def test_package_rejects_symlinks_before_archive(self):
        with patch.object(jobs, "git", return_value=b"120000 blob sha\tsolution/link\x00") as git:
            with self.assertRaisesRegex(ValueError, "regular files"):
                jobs.package("a" * 40, "tasks/science/demo")
            git.assert_called_once()
