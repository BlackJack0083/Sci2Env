"""Exercise approval -> H -> Git push -> validation with local Git objects."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_gitlab_review import MemoryStore
import gitlab_implement as impl
from implementation_patch import GATES


class Store(MemoryStore):
    def url(self, method, key, **kwargs):
        return "test://" + key


class ImplementationTest(unittest.TestCase):
    task = "tasks/physics/astronomy/median"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        self.remote = Path(temp.name) / "project.git"
        self.root.mkdir()
        self.git("init", "-qb", "main")
        for path in ["implement/src/node3/cli.py", "ci_checks/check-example.sh",
                     ".github/scripts/retry_docker_build.py", "tools/lab_review/implement.sh",
                     f"{self.task}/instruction.md", f"{self.task}/tests/verification.md"]:
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("sample")
        self.git("add", ".")
        self.git("commit", "-qm", "input")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("clone", "--bare", ".", str(self.remote))
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "origin", "HEAD:refs/heads/author", "HEAD:refs/merge-requests/7/head")
        self.addCleanup(patch.stopall)
        patch.object(impl.jobs, "ROOT", self.root).start()
        patch.dict(os.environ, {"CI_DEFAULT_BRANCH": "main", "CI_COMMIT_SHA": self.sha,
                                "CI_PROJECT_URL": self.remote.as_uri()[:-4], "SCI2ENV_GITLAB_TOKEN": "test",
                                "SCI2ENV_PROPOSAL_BOT_ID": "5"}).start()
        self.record = {"state": "approved", "head": self.sha, "path": self.task}
        self.approved = {"id": 11, "author": {"id": 5}, "body": impl.PROPOSAL + json.dumps(self.record) + " -->", "system": False}
        self.notes = {11: self.approved}
        self.mr = {"sha": self.sha, "source_branch": "author", "target_branch": "main", "state": "opened",
                   "target_project_id": 1, "source_project_id": 1}
        self.api = Mock(project=1, branch="main")
        self.api.me.return_value = 3
        self.api.notes.side_effect = lambda _: reversed(list(self.notes.values()))
        self.api.project_api.side_effect = self.respond
        self.api.developer.return_value = True
        self.store = Store()
        self.h = Mock()
        self.h.create.side_effect = ["implement-1", "validate-1"]
        self.h.state.return_value = "Running"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, "-c", "user.name=Test",
                                        "-c", "user.email=test@localhost", *args]).decode().strip()

    def respond(self, method, path, **kwargs):
        if path.startswith("repository/branches/"):
            value = {"protected": False}
        elif path == "merge_requests/7":
            value = self.mr
        elif method == "POST":
            value = {"id": 50, "author": {"id": 3}, **kwargs["json"]}
            self.notes[50] = value
        else:
            value = self.notes[int(path.split("/")[-1])]
            if method == "PUT":
                value.update(kwargs["json"])
        return Mock(json=lambda: value)

    def submit(self, note):
        event = {"object_kind": "note", "project": {"id": 1}, "user": note["author"],
                 "object_attributes": {"id": note["id"], "note": note["body"], "noteable_type": "MergeRequest"},
                 "merge_request": {"iid": 7, "last_commit": {"id": self.mr["sha"]}}}
        impl.submit(event, self.api, self.store, self.h)

    def finish_implementation(self):
        (self.root / self.task / "task.toml").write_text("[environment]\n")
        self.git("add", self.task)
        key = "7/11/implement/"
        self.store[key + "runtime.patch"] = (self.git("diff", "--cached", "--binary", "HEAD") + "\n").encode()
        report = {"task": "median", "profile": "sci2env", "sandbox": "docker", "verdict": "VERIFIED",
                  "gates": [{"gate": name, "status": "PASS", "mode": "docker"} for name in GATES],
                  "stages": [{"stage": "WriteBack", "status": "ok"}], "written_back": ["task.toml"]}
        self.store[key + "run.json"] = json.dumps(report).encode()
        self.store[key + "complete.json"] = b'{"exit_code":0,"stage":"implemented"}'

    def collect(self):
        impl.collect(self.api, self.store, self.h)

    def test_approval_publish_then_validate_actual_commit(self):
        self.submit(self.approved)
        self.submit(self.approved)
        self.h.create.assert_called_once()
        self.finish_implementation()
        self.collect()
        commit = self.git("--git-dir", str(self.remote), "rev-parse", "author")
        self.assertEqual(self.git("--git-dir", str(self.remote), "rev-parse", "author^"), self.sha)
        # The collector can restart before the MR ref catches up with the push.
        with patch.object(impl, "push", side_effect=AssertionError("duplicate push")):
            self.collect()
        self.assertIn("pending/7/11", self.store)
        # GitLab now exposes the new MR ref.
        self.mr["sha"] = commit
        self.git("--git-dir", str(self.remote), "update-ref", "refs/merge-requests/7/head", commit)
        self.collect()
        self.assertEqual(self.h.create.call_count, 2)
        self.assertIn(commit, self.notes[50]["body"])
        self.store["7/11/validate/complete.json"] = b'{"exit_code":0,"stage":"validated"}'
        self.collect()
        self.assertIn("Oracle/NOP", self.notes[50]["body"])
        self.assertNotIn("pending/7/11", self.store)
        self.submit(self.approved)
        self.assertEqual(self.h.create.call_count, 2)

    def test_stale_head_and_fork_cannot_publish(self):
        self.mr["source_project_id"] = 2
        self.submit(self.approved)
        self.h.create.assert_not_called()
        self.mr["source_project_id"] = 1
        self.submit(self.approved)
        self.finish_implementation()
        self.mr["sha"] = "0" * 40
        self.collect()
        self.assertIn("过期", self.notes[50]["body"])
        self.assertEqual(self.git("--git-dir", str(self.remote), "rev-parse", "author"), self.sha)

    def test_manual_retry_requires_permission_and_preserves_expert_feedback(self):
        note = {"id": 12, "body": impl.COMMAND, "author": {"id": 4}, "system": False}
        self.notes[12] = note
        self.api.developer.return_value = False
        self.submit(note)
        self.h.create.assert_not_called()
        self.api.developer.return_value = True
        self.submit(note)
        self.store["7/12/implement/complete.json"] = b'{"exit_code":2,"stage":"implement"}'
        self.store["7/12/implement/run.json"] = json.dumps({"tickets": [
            {"audience": "expert", "title": "Units", "question": "Which units apply?"}]}).encode()
        self.collect()
        self.assertIn("Which units apply?", self.notes[50]["body"])
        self.h.create.assert_called_once()

    def test_interrupted_validation_cannot_report_success(self):
        self.submit(self.approved)
        job = json.loads(self.store["pending/7/11"])
        job.update(phase="validate", published=self.sha)
        self.store["pending/7/11"] = json.dumps(job).encode()
        self.store["7/11/validate/complete.json"] = b'{"exit_code":0,"stage":"build-environment"}'
        self.collect()
        self.assertIn("validate 失败", self.notes[50]["body"])
        self.assertNotIn("检查通过", self.notes[50]["body"])

    def test_untrusted_approval_and_revoked_round(self):
        fake = {**self.approved, "id": 12, "author": {"id": 4}}
        self.notes[12] = fake
        self.submit(fake)
        self.h.create.assert_not_called()
        self.submit(self.approved)
        self.finish_implementation()
        self.notes[15] = {**self.approved, "id": 15, "body": impl.PROPOSAL + '{"state":"revision-requested"} -->'}
        self.collect()
        self.assertIn("过期", self.notes[50]["body"])
        self.assertEqual(self.git("--git-dir", str(self.remote), "rev-parse", "author"), self.sha)
