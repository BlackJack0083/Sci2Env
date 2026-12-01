"""Exercise form ingestion, committed file inspection and user-authorized publication."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from urllib.error import HTTPError

from scripts.form_intake import prepare, publish
from scripts.inspect_materials import inspect


class GitHub:
    """Minimal Git data and pull request endpoints used by the publisher."""

    def __init__(self):
        self.head = None
        self.commits = {"base": {"tree": {"sha": "base-tree"}}}
        self.prs = []
        self.creations = 0
        self.user = {"id": 17, "login": "expert", "type": "User"}

    def __call__(self, path, data=None):
        if path == "user":
            return self.user
        path = path.removeprefix("repos/lab/Sci2Env")
        if path == "":
            return {"default_branch": "main"}
        if path == "/git/ref/heads/main":
            return {"object": {"sha": "base"}}
        if path.startswith("/git/ref/heads/intake/") and self.head:
            return {"object": {"sha": self.head}}
        if path.startswith("/git/commits/"):
            return self.commits[path.rsplit("/", 1)[-1]]
        if path in {"/git/blobs", "/git/trees"}:
            return {"sha": hashlib.sha256(json.dumps(data).encode()).hexdigest()}
        if path == "/git/commits":
            self.commits["commit"] = {"tree": {"sha": data["tree"]}, "parents": [{"sha": "base"}]}
            return {"sha": "commit"}
        if path == "/git/refs":
            self.head = data["sha"]
            return {}
        if path.startswith("/pulls?"):
            return self.prs
        if path == "/pulls":
            self.creations += 1
            assert data["draft"] and data["head"].startswith("intake/17/")
            self.prs.append({"user": self.user, "html_url": "https://example.org/pr/1"})
            return self.prs[0]
        if path.startswith(("/contents/", "/git/ref/heads/intake/")):
            raise HTTPError(path, 404, "not found", {}, None)
        raise AssertionError(path)


class FormIntakeTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.repo = self.root / "repo"
        uploads = self.root / "uploads"
        uploads.mkdir()
        (uploads / "input").write_text("day,flux\n1,4\n")
        (uploads / "answer").write_text("period_days\n2.5\n")
        self.manifest = self.root / "form.json"
        self.data = {"domain": "physical-sciences", "field": "astronomy", "task": "orbit",
                     "text": {"instruction": "Read `data/light.csv` and return period_days.",
                              "environment": "Python 3.12 on a CPU", "solution": "Fold the light curve.",
                              "verification": "Compare period_days to measured.csv with 1% tolerance."},
                     "attachments": [{"role": "data", "upload": "input", "name": "light.csv"},
                                     {"role": "expected", "upload": "answer", "name": "result.csv"},
                                     {"role": "reference", "upload": "answer", "name": "measured.csv"}]}

    def prepare(self):
        self.manifest.write_text(json.dumps(self.data))
        return prepare(self.manifest, self.repo)

    def inspect(self, task):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.repo), *args]).decode().strip()
        git("init", "-q")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "draft")
        return inspect(self.repo, task.as_posix(), git("rev-parse", "HEAD"), set(), "unused")

    def test_export_to_real_git_snapshot_with_separate_evidence(self):
        report = self.inspect(self.prepare())
        self.assertFalse(report["issues"])
        sources = report["sources"]
        self.assertEqual(sources["solution/expected/result.csv"]["role"], "expected")
        self.assertEqual(sources["tests/reference/measured.csv"]["role"], "reference")
        self.assertIn("day, flux", sources["data/light.csv"]["sample"])
        self.assertEqual(sources["tests/verification.md"]["excerpt"], self.data["text"]["verification"])

    def test_missing_named_input_is_reported(self):
        self.data["attachments"].pop(0)
        report = self.inspect(self.prepare())
        self.assertTrue(any("data/light.csv" in issue for issue in report["issues"]))

    def test_cannot_use_another_submissions_file(self):
        self.data["attachments"][0]["upload"] = "../form.json"
        with self.assertRaises(ValueError):
            self.prepare()

    def test_draft_publication_retries_and_author_binding(self):
        task = self.prepare()
        github = GitHub()
        with self.assertRaisesRegex(ValueError, "identity"):
            publish(self.repo, task, "lab/Sci2Env", "other", github)
        self.assertIsNone(github.head)
        for _ in range(2):
            self.assertEqual(publish(self.repo, task, "lab/Sci2Env", "expert", github), "https://example.org/pr/1")
        self.assertEqual(github.creations, 1)
        (self.repo / task / "instruction.md").write_text("changed")
        with self.assertRaisesRegex(ValueError, "different submission"):
            publish(self.repo, task, "lab/Sci2Env", "expert", github)
