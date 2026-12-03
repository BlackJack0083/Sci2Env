"""Exercise a Note Hook through Git refs, admission, retries and MR feedback."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
try:
    import gitlab_review as gl
except ModuleNotFoundError as exc:
    if exc.name not in {"boto3", "botocore", "requests"}:
        raise
    raise unittest.SkipTest("Requires Lab CLI dependencies") from exc


class MemoryStore(dict):
    read = dict.get
    put = dict.__setitem__
    remove = dict.__delitem__

    def keys(self, prefix):
        return [k for k in self if k.startswith(prefix)]

    def requests(self, prefix):
        return [k.removesuffix("/request.json") for k in self.keys(prefix) if k.endswith("/request.json")]

    def url(self, _, key):
        return "test://" + key


class ReviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.task = "tasks/physics/astronomy/median"
        for name in ["instruction.md", "task.toml", "tests/test.sh"]:
            file = self.root / self.task / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("sample")
        (self.root / "rubrics").mkdir()
        (self.root / "rubrics/task-implementation.toml").write_text('[[criteria]]\nname="units"')
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "sample")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/merge-requests/3/head", self.sha)
        self.git("remote", "add", "origin", str(self.root))
        root_patch = patch.object(gl.jobs, "ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        env = patch.dict(os.environ, SCI2ENV_LOCK_DIR=str(self.root / "locks"), SCI2ENV_REVIEW_MODEL="test",
                         SCI2ENV_MODEL_URL="http://example.invalid", SCI2ENV_MODEL_KEY="dummy",
                         SCI2ENV_PROPOSAL_BOT_ID="9")
        env.start()
        self.addCleanup(env.stop)
        self.event = {"object_kind": "note", "project": {"id": 1}, "user": {"id": 4},
                      "object_attributes": {"noteable_type": "MergeRequest", "note": "/review", "id": 21},
                      "merge_request": {"iid": 3, "last_commit": {"id": self.sha}}}
        self.mr = {"state": "opened", "target_branch": "main", "sha": self.sha}
        self.note = {"id": 21, "body": "/review", "system": False, "author": {"id": 4}}
        self.bot_note = {"id": 30, "author": {"id": 8}, "body": ""}
        self.decision = {"state": "approved", "path": self.task, "head": self.sha}
        self.api = Mock(project=1, branch="main")
        self.api.me.return_value = 8
        self.api.developer.return_value = True
        self.api.notes.side_effect = lambda _: [
            {"body": gl.PROPOSAL + json.dumps(self.decision) + " -->", "author": {"id": 9}}]
        self.api.project_api.side_effect = self.response
        self.store = MemoryStore()
        self.h = Mock()
        self.h.create.return_value = "sandbox-1"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, "-c", "user.name=Fixture",
                                        "-c", "user.email=fixture@localhost", *args]).decode().strip()

    def response(self, method, path, **kwargs):
        if path == "merge_requests/3":
            obj = self.mr
        elif path.endswith("/notes/21"):
            obj = self.note
        else:
            if method in {"POST", "PUT"}:
                self.bot_note["body"] = kwargs["json"]["body"]
            obj = self.bot_note
        return Mock(json=lambda: obj)

    def test_webhook_to_same_note(self):
        gl.submit_event(self.event, self.api, self.store, self.h)
        gl.submit_event(self.event, self.api, self.store, self.h)
        self.h.create.assert_called_once()
        self.h.start.assert_called_once()
        self.h.state.return_value = "Running"
        gl.collect_pending(self.api, self.store, self.h)
        self.assertIn("已排队", self.bot_note["body"])
        self.store.put("3/21/check_report.json", b'{"results":[{"checks":{"units":{"outcome":"fail","explanation":"missing"}}}]}')
        self.store.put("3/21/complete.json", b'{"stage":"judge","exit_code":0}')
        gl.collect_pending(self.api, self.store, self.h)
        self.assertIn("units [fail]", self.bot_note["body"])
        gl.collect_pending(self.api, self.store, self.h)
        self.h.release.assert_called_once_with("sandbox-1")
        self.assertEqual(self.store.keys("pending/"), [])

    def test_old_head_archived(self):
        gl.submit_event(self.event, self.api, self.store, self.h)
        self.mr["sha"] = "f" * 40
        self.store.put("3/21/complete.json", b'{"stage":"timeout","exit_code":124}')
        gl.collect_pending(self.api, self.store, self.h)
        self.assertIn("已过期", self.bot_note["body"])

    def test_gate(self):
        self.api.developer.return_value = False
        gl.submit_event(self.event, self.api, self.store, self.h)
        self.api.developer.return_value = True
        self.decision["state"] = "revision-requested"
        gl.submit_event(self.event, self.api, self.store, self.h)
        self.decision["state"] = "approved"
        self.api.notes.side_effect = lambda _: [{"author": {"id": 4},
            "body": gl.PROPOSAL + json.dumps(self.decision) + " -->"}]
        gl.submit_event(self.event, self.api, self.store, self.h)
        self.assertFalse(self.store)
        self.h.create.assert_not_called()

    def test_changes_to_materials_invalidate_approval(self):
        for name, expected in [("tests/test.sh", self.task), ("instruction.md", None)]:
            (self.root / self.task / name).write_text("changed")
            self.git("commit", "-qam", "edit")
            self.assertEqual(gl.approved_task(self.decision, self.git("rev-parse", "HEAD")), expected)

    def test_ignore_bot_notes_edits_and_wrong_project(self):
        attr = self.event["object_attributes"]
        self.assertIsNone(gl.review_event(self.event, 7))
        for update in ({"action": "update"}, {"system": True}, {"note": "queued"}, {"noteable_type": "Issue"}):
            event = dict(self.event, object_attributes={**attr, **update})
            self.assertIsNone(gl.review_event(event, 1))


if __name__ == "__main__":
    unittest.main()
