"""Exercise proposal review events from first upload through revision and human approval."""

import sys
from pathlib import Path
import base64
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))

import yaml

import proposal_review
import pr_review
from proposal_review import (HUMAN_REVIEW_GRADES, assignment_comment, close_declined, main, post,
                             prepare, proposal_materials, reconcile, record_decision, records, review_report)
from rubric_review import assess, proposal_text, read_documents, review_model


class ProposalEventsTest(unittest.TestCase):
    def setUp(self):
        self.body = ""
        self.task = "tasks/physical-sciences/astronomy/demo"
        self.head = "a" * 40
        self.blob = "b" * 40
        self.comparison = {"status": "ahead", "files": [{"filename": self.task + "/instruction.md"}]}
        self.text = "从给定光变曲线估计周期，结果用秒表示。"
        self.comments = []
        self.timeline = []
        self.requests = set()
        self.draft = False
        self.pr_state = "open"
        self.labels = {"science"}
        self.repo_labels = {"proposal-approved ✅", "proposal-declined ❌", "waiting on author", "waiting on reviewer"}
        self.clock = 0
        self.private = True
        config = {"SCI2ENV_REVIEWERS_BY_FIELD": '{"astronomy":["author","scientist"],"物理":["other"]}',
                  "SCI2ENV_MODEL_URL": "https://gateway.example/v1/chat/completions",
                  "SCI2ENV_MODEL": "lab-model"}
        self.enter(patch.dict(os.environ, config, clear=True))
        self.enter(patch("proposal_review.api", side_effect=self.api))
        self.model = Mock(return_value={"decision": "Accept", "review": "Good"})

    def enter(self, mock):
        result = mock.start()
        self.addCleanup(mock.stop)
        return result

    def pr(self):
        return {"number": 1, "state": self.pr_state, "draft": self.draft, "body": self.body,
                "requested_reviewers": [{"login": login} for login in self.requests],
                "labels": [{"name": name} for name in self.labels],
                "base": {"ref": "main"}, "head": {"sha": self.head},
                "author_association": "NONE", "user": {"login": "author"},
                "updated_at": f"2026-12-01T10:00:{self.clock:02d}Z"}

    def api(self, url, *args):
        if "/timeline?" in url:
            return [self.timeline]
        if url.endswith("/pulls/1"):
            if args:
                self.assertEqual(args, ("-X", "PATCH", "-f", "state=closed"))
                self.assertIn("proposal-declined ❌", self.labels)
                self.assertNotIn("scientist", self.requests)
                self.pr_state = "closed"
            return self.pr()
        if url.endswith("/requested_reviewers"):
            login = args[-1].removeprefix("reviewers[]=")
            if args[1] == "DELETE":
                self.requests.remove(login)
            else:
                self.assertNotIn(login, self.requests)
                self.requests.add(login)
            return {}
        if "/issues/comments/" in url:
            self.assertEqual(args[1], "PATCH")
            self.comments[int(url.rsplit("/", 1)[1]) - 1]["body"] = args[-1].removeprefix("body=")
            return {}
        if "/files?" in url:
            return [[{"filename": self.task + "/instruction.md", "status": "added", "sha": self.blob}]]
        if "/compare/" in url:
            return self.comparison
        if "/git/commits/" in url:
            return {"tree": {"sha": "root"}}
        for i, part in enumerate(self.task.split("/")):
            parent = "root" if i == 0 else str(i - 1)
            if url.endswith("/git/trees/" + parent):
                return {"tree": [{"path": part, "type": "tree", "sha": str(i)}]}
        if url.endswith("/git/trees/3?recursive=1"):
            return {"truncated": False, "tree": [
                {"path": "instruction.md", "mode": "100644", "sha": self.blob},
                {"path": "environment/env_requirements.md", "mode": "100644", "sha": "requirements"},
                {"path": "tests/verification.md", "mode": "100644", "sha": "scoring"},
                {"path": "solution/solution.md", "mode": "100644", "sha": "notes"},
                {"path": "tools/smoke.sh", "mode": "100755", "sha": "tool"},
                {"path": "instruction.docx", "mode": "100644", "sha": "word"},
                {"path": "data/linked.md", "mode": "120000", "sha": "link"}]}
        if "/git/blobs/" in url:
            text = {self.blob: self.text, "notes": "复现步骤", "requirements": "Python 3.12",
                    "scoring": "允许误差 1%"}[url.rsplit("/", 1)[1]]
            return {"content": base64.b64encode(text.encode()).decode()}
        if url.endswith("/labels?per_page=100"):
            return [[{"name": name} for name in self.repo_labels]]
        if "/labels/" in url:
            self.assertEqual(args, ("-X", "DELETE"))
            self.labels.remove(unquote(url.rsplit("/", 1)[1]))
            return []
        if url.endswith("/issues/1/labels"):
            self.assertEqual(args[0], "-F")
            name = args[1].removeprefix("labels[]=")
            self.assertNotIn(name, self.labels)
            self.labels.add(name)
            return []
        if "/comments?" in url:
            return [list(self.comments)]
        self.assertTrue(url.endswith("/comments"))
        self.comments.append({"id": len(self.comments) + 1, "body": args[-1].removeprefix("body="),
                              "created_at": self.pr()["updated_at"], "user": {"login": "github-actions[bot]"}})
        return self.comments[-1]

    def event(self, action, actor="author", previous=None, command=None):
        self.clock += 1
        payload = {"action": action, "repository": {"default_branch": "main", "private": self.private},
                   "sender": {"login": actor}}
        if command:
            payload.update(issue={"number": 1}, comment={"id": self.clock, "body": command, "user": {"login": actor}})
        else:
            payload["pull_request"] = self.pr()
        if previous is not None:
            payload["changes"] = {"body": {"from": previous}}
        if command:
            record_decision(payload, "repos/example/science", 1, self.head)
        else:
            self.review(payload)

    def review(self, event, change_head=False):
        repo = "repos/example/science"
        head = self.head
        plan = prepare(event, repo, 1, head)
        result = None
        try:
            if plan.get("action") == "review":
                with tempfile.TemporaryDirectory() as temp:
                    target, paths = proposal_materials(repo, head, self.task, Path(temp))
                    plan["revision"]["image_paths"] = paths
                    if target:
                        result = self.model(proposal_text(read_documents(target)))
        finally:
            if change_head:
                self.head = "f" * 40
            report = review_report(event, repo, 1, head, plan, result)
            if report:
                grade, body = report
                endpoint = f"{repo}/issues/1/comments"
                if body:
                    post(endpoint, body)
                if grade in HUMAN_REVIEW_GRADES:
                    if assignment := assignment_comment(repo, plan):
                        post(endpoint, assignment)
                else:
                    self.notify_revision(plan, grade)

    def workflow_shell(self, name, work, **env):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/proposal-review.yml"
        steps = yaml.safe_load(workflow.read_text())["jobs"]["review"]["steps"]
        script = next(step["run"] for step in steps if step.get("name") == name)
        # Run the workflow's actual Bash. Only GitHub transport is substituted.
        gh = """
gh() {
  if [[ $1 == api && $2 == "$PULL" ]]; then echo "$CURRENT"; return; fi
  if [[ $1 == api && $2 == "$PULL/requested_reviewers" ]]; then
    [[ $3 == -X && $4 == POST && $5 == -f && $6 == "reviewers[]=$REVIEWER" ]] || return 2
    echo "$REVIEWER" > "$RUNNER_TEMP/request"
    return
  fi
  [[ $1 == pr && $2 == comment && $3 == 1 && $6 == --body-file ]] || return 2
  cat "$7" > "$RUNNER_TEMP/comment"
}
"""
        subprocess.run(["bash", "-eu", "-o", "pipefail", "-c", gh + script], check=True,
                       env={**os.environ,
                            "RUNNER_TEMP": str(work), "PR_NUMBER": "1", "PULL": "repos/example/science/pulls/1",
                            "GITHUB_REPOSITORY": "example/science", "DEFAULT_BRANCH": "main",
                            "REVIEW_HEAD": self.head, "CURRENT": self.head + ":main", **env})

    def notify_revision(self, plan, grade):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            record = {**plan["revision"], "state": "model-revision-requested", "grade": grade}
            self.workflow_shell("Notify the proposal author to revise", root, GRADE=grade, AUTHOR=plan["author"],
                                MARKER=f"<!-- sci2env-proposal {json.dumps(record)} -->")
            post("repos/example/science/issues/1/comments", (root / "comment").read_text())

    def expected_markdown(self):
        return (self.text + "\n\n## environment/env_requirements.md\n\nPython 3.12"
                "\n\n## solution/solution.md\n\n复现步骤\n\n## tests/verification.md\n\n允许误差 1%")

    def states(self):
        return [r["state"] for r in records(self.comments)]

    def sync(self, head=None):
        repo = "repos/example/science"
        reviewer = reconcile({"repository": {"default_branch": "main"}}, repo, 1, head or self.head)
        if reviewer:
            proposal_review.api(f"{repo}/pulls/1/requested_reviewers", "-X", "POST", "-f", f"reviewers[]={reviewer}")

    def sync_native(self):
        reconcile({"repository": {"default_branch": "main"}}, "repos/example/science", 1,
                  self.head, read_native_revision=True)

    def test_native_change_request_revises_the_assigned_round_once(self):
        self.event("opened")
        self.sync()
        notice = self.comments[-1]
        review = {"event": "reviewed", "state": "changes_requested", "id": 37,
                  "commit_id": self.head, "user": {"login": "Scientist"}}
        self.timeline = [{"event": "commented", "id": notice["id"]}, review]
        self.sync_native()
        self.sync_native()
        self.assertEqual(self.states().count("revision-requested"), 1)
        self.assertEqual(proposal_review.proposal_record(self.comments[-1])["source_review"], 37)
        self.assertIn("#pullrequestreview-37", self.comments[-1]["body"])
        self.assertEqual(self.labels, {"science", "waiting on author"})
        self.assertFalse(self.requests)
        self.assertEqual(self.pr_state, "open")
        self.head = "c" * 40
        self.event("synchronize")
        self.sync()
        self.assertEqual(self.labels, {"science", "waiting on reviewer"})

    def test_native_revision_ignores_old_rounds_reviews_and_package_review(self):
        self.event("opened")
        self.sync()
        review = {"event": "reviewed", "state": "changes_requested", "id": 9,
                  "commit_id": self.head, "user": {"login": "scientist"}}
        self.timeline = [review, {"event": "commented", "id": self.comments[-1]["id"]},
                         {**review, "id": 10, "state": "approved"}, {**review, "id": 11, "state": "commented"},
                         {**review, "id": 12, "user": {"login": "other"}},
                         {**review, "id": 13, "commit_id": "f" * 40}, {**review, "id": 14},
                         {"event": "review_dismissed", "dismissed_review": {"review_id": 14}}]
        self.sync_native()
        self.assertEqual(self.states()[-1], "submitted")
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nReady.")
        self.timeline.append({**review, "id": 15})
        self.sync_native()
        self.assertEqual(self.states()[-1], "approved")

    def test_workflow_commands_exchange_files_and_reject_a_duplicate_decision(self):
        repo = {"default_branch": "main", "private": True}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            event_file = root / "event.json"
            output = root / "github-output"
            self.enter(patch.dict(os.environ, {
                "GITHUB_REPOSITORY": "example/science", "GITHUB_EVENT_PATH": str(event_file),
                "RUNNER_TEMP": work, "GITHUB_OUTPUT": str(output), "PR_NUMBER": "1",
                "REVIEW_HEAD": self.head, "RUBRIC_OUTCOME": "success",
            }))
            def step(name):
                with patch.object(sys, "argv", ["proposal_review.py", name]):
                    main()

            event_file.write_text(json.dumps({"action": "opened", "repository": repo, "pull_request": self.pr()}))
            step("prepare")
            self.assertEqual(output.read_text(), "review=true\n")
            step("materials")
            target = Path(output.read_text().split("target=")[1].splitlines()[0])
            self.assertEqual(proposal_text(read_documents(target)), self.expected_markdown())
            (root / "proposal-result.json").write_text(json.dumps({"decision": "Accept", "review": "Good"}))
            step("format-feedback")
            self.assertIn("grade=Accept", output.read_text())
            self.workflow_shell("Post rubric review comment", root, CURRENT="other:main")
            self.assertFalse((root / "comment").exists())
            self.workflow_shell("Post rubric review comment", root)
            post("repos/example/science/issues/1/comments", (root / "comment").read_text())
            step("assignment")
            post("repos/example/science/issues/1/comments", (root / "proposal-assignment.md").read_text())
            step("reconcile")
            self.assertIn("reviewer=scientist", output.read_text())
            self.workflow_shell("Request domain reviewer on GitHub", root, REVIEWER="scientist")
            self.requests.add((root / "request").read_text().strip())
            self.assertEqual(self.requests, {"scientist"})

            event_file.write_text(json.dumps({"repository": repo, "issue": {"number": 1}, "comment": {
                "id": 999, "user": {"login": "scientist"}, "body": f"/proposal-revise {self.head}\nClarify the units.",
            }}))
            step("decision")
            step("decision")
            step("labels")
            self.assertEqual(self.states().count("revision-requested"), 1)
            self.assertEqual(output.read_text().count("verdict=revision-requested"), 1)
            self.assertFalse(self.requests)

    def package_state(self, markers=()):
        with patch("pr_review.api", side_effect=self.api), patch("pr_review.find_markers", return_value=markers), patch(
                "pr_review.mechanical_checks_pass", return_value=True), patch("pr_review.items", return_value=[]):
            return pr_review.review_state("example/science", 1, "main")

    def test_shared_waiting_labels_across_review_rounds(self):
        self.event("opened")
        self.sync()
        self.assertEqual(self.labels, {"science", "waiting on reviewer"})
        self.assertFalse(self.package_state())
        self.event("created", "scientist", command=f"/proposal-revise {self.head}\nClarify units.")
        self.sync()
        self.assertEqual(self.labels, {"science", "waiting on author"})
        self.assertFalse(self.package_state())
        self.head = "c" * 40
        self.sync()
        self.assertEqual(self.labels, {"science"})
        self.event("synchronize")
        self.sync()
        self.assertEqual(self.labels, {"science", "waiting on reviewer"})
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nReady.")
        repo = "repos/example/science"
        event = {"repository": {"default_branch": "main"}, "comment": {"id": self.clock}}
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / "out"
            reconcile(event, repo, 1, self.head, output)
            self.assertEqual(output.read_text(), "approved=true\n")
        state = self.package_state()
        self.assertEqual(state["labels"], ["waiting on reviewer"])
        self.assertFalse(state["reviewing"])
        self.labels.discard("waiting on reviewer")
        self.labels.add("waiting on author")  # Later, a package reviewer requests changes.
        self.sync()
        self.assertEqual(self.labels, {"science", "proposal-approved ✅", "waiting on author"})

    def test_model_return_and_unrelated_pr(self):
        self.labels.add("waiting on reviewer")
        self.sync()
        self.assertIn("waiting on reviewer", self.labels)
        self.model.return_value = {"decision": "Reject", "review": "Clarify units."}
        self.event("opened")
        self.sync()
        self.assertEqual(self.labels, {"science", "waiting on author"})
        self.assertFalse(self.package_state())

    def test_sidebar_shows_only_current_human_verdict(self):
        self.event("opened")
        self.sync()
        self.assertEqual(self.labels, {"science", "waiting on reviewer"})
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nVerified.")
        self.sync()
        self.sync()
        # After approval the caller hands the shared labels to review-labels.
        state = self.package_state()
        self.assertFalse(state["reviewing"])
        self.assertEqual(state["labels"], ["waiting on reviewer"])
        self.labels.difference_update(state["labels"])
        self.assertEqual(self.labels, {"science", "proposal-approved ✅"})
        old_head = self.head
        self.head = "c" * 40
        self.comparison["files"] = [{"filename": self.task + "/environment/Dockerfile"}]
        self.sync()
        self.assertIn("proposal-approved ✅", self.labels)
        self.comparison["files"] = [{"filename": self.task + "/instruction.md"}]
        self.sync(old_head)
        self.assertIn("proposal-approved ✅", self.labels)
        self.sync()
        self.assertEqual(self.labels, {"science"})
        self.event("synchronize")
        self.event("created", "scientist", command=f"/proposal-decline {self.head}\nInsufficient evidence.")
        self.labels.add("proposal-approved ✅")
        self.sync()
        self.assertEqual(self.labels, {"science", "proposal-declined ❌"})

    def test_revision_request_clears_stale_labels(self):
        self.event("opened")
        self.event("created", "scientist", command=f"/proposal-revise {self.head}\nPlease clarify.")
        self.labels.update(self.repo_labels)
        self.sync()
        self.assertEqual(self.labels, {"science", "waiting on author"})

    def test_first_approval_creates_repository_label(self):
        self.repo_labels.clear()
        self.event("opened")
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nVerified.")
        with patch("proposal_review.subprocess.run") as create:
            self.sync()
        create.assert_called_once_with(["gh", "label", "create", "proposal-approved ✅", "--repo",
                                       "example/science", "--color", "1a7f37", "--force"], check=True)

    def test_native_request_lifecycle(self):
        self.requests.add("manual")
        self.event("opened")
        self.sync()
        self.sync()
        self.assertEqual(self.requests, {"manual", "scientist"})
        # Native reviews (including an approval) are not proposal decisions.
        self.requests.remove("scientist")
        self.sync()
        self.assertEqual(self.requests, {"manual", "scientist"})
        self.event("created", "scientist", command=f"/proposal-revise {self.head}\nClarify the units.")
        self.sync()
        self.assertEqual(self.requests, {"manual"})
        self.blob, self.head = "d" * 40, "e" * 40
        self.event("synchronize")
        self.sync()
        self.assertEqual(self.requests, {"manual", "scientist"})
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nVerified.")
        self.sync()
        self.assertEqual(self.requests, {"manual"})
        self.draft = False
        self.requests.add("scientist")  # A later package-review request to the same person.
        self.sync()
        self.assertEqual(self.requests, {"manual", "scientist"})

    def test_failed_review_request_is_retried_from_the_existing_round(self):
        self.event("opened")
        def reject_request(url, *args):
            if url.endswith("/requested_reviewers"):
                raise RuntimeError("GitHub unavailable")
            return self.api(url, *args)
        with patch("proposal_review.api", side_effect=reject_request), self.assertRaises(RuntimeError):
            self.sync()
        self.sync()
        self.assertEqual(self.requests, {"scientist"})
        self.assertEqual(self.states().count("submitted"), 1)

    def test_ready_transition_keeps_pending_proposal_and_accepts_the_assignees_command(self):
        self.draft = True
        self.event("opened")
        self.sync()
        self.requests.add("manual")
        self.draft = False
        self.event("ready_for_review")
        self.requests.discard("scientist")  # A native review can clear this request.
        self.sync()
        self.assertEqual(self.requests, {"scientist", "manual"})
        self.assertEqual(self.states().count("submitted"), 1)
        self.model.assert_called_once()
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nChecked.")
        self.sync()
        self.assertEqual(self.states()[-1], "approved")
        self.assertEqual(self.requests, {"manual"})

    def test_legacy_pending_assignment_and_decline(self):
        self.event("opened")
        notice = self.comments[-1]
        record = proposal_review.proposal_record(notice)
        del record["scoped_commands"]
        del record["native_request"]
        notice["body"] = proposal_review.comment_body(f"在首行使用 `/decline {self.head}`，下一行写明理由。", record)
        self.sync()
        self.assertEqual(self.requests, {"scientist"})
        self.event("created", "scientist", command=f"/decline {self.head}\nAlready covered.")
        self.sync()
        self.assertEqual(self.states()[-1], "declined")
        self.assertFalse(self.requests)

    def test_new_assignment_explains_short_commands_without_deciding(self):
        self.event("opened")
        notice = self.comments[-1]["body"]
        for action in ("approve", "revise", "decline"):
            scoped = f"/proposal-{action} {self.head}"
            self.assertIn(f"`{scoped}`", notice)
            self.event("created", "scientist", command=f"/{action} {self.head}\nReason.")
            self.assertIn(f"`{scoped}`", self.comments[-1]["body"])
            self.assertEqual(self.states()[-1], "submitted")

    def test_open_registers_and_reports_once(self):
        self.event("opened")
        self.event("synchronize")
        self.assertEqual(self.states(), ["registered", "feedback", "submitted"])
        self.model.assert_called_once_with(self.expected_markdown())
        self.sync()
        self.assertEqual(self.requests, {"scientist"})

    def test_submit_revise_resubmit_and_approve(self):
        self.event("opened")
        self.event("synchronize")
        self.assertEqual(list(records(self.comments))[-1]["reviewer"], "scientist")
        self.event("created", "scientist", command=f"/proposal-revise {self.head}\nSpecify units.")
        self.blob, self.head = "d" * 40, "e" * 40
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "submitted")
        self.event("synchronize")
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nUnits verified.")
        self.assertEqual(self.states(), ["registered", "feedback", "submitted", "revision-requested",
                                         "registered", "feedback", "submitted", "approved"])

    def test_only_assignee_can_decide(self):
        self.event("opened")
        self.event("created", "other", command=f"/proposal-approve {self.head}\nOK")
        self.assertEqual(self.states()[-1], "submitted")

    def test_new_proposal_invalidates_old_decision(self):
        self.event("opened")
        self.event("synchronize")
        old = self.head
        self.blob, self.head = "d" * 40, "e" * 40
        self.event("synchronize")
        self.event("created", "scientist", command=f"/proposal-approve {old}\nOK")
        self.assertNotIn("approved", self.states())

    def test_assignment_is_idempotent(self):
        self.event("opened")
        self.event("synchronize")
        self.event("synchronize")
        self.assertEqual(self.states().count("submitted"), 1)

    def test_implementation_commit_keeps_the_reviewed_proposal(self):
        self.event("opened")
        self.event("synchronize")
        submitted = self.head
        self.comparison["files"] = [{"filename": self.task + "/environment/Dockerfile"}]
        self.head = "f" * 40
        self.event("synchronize")
        self.event("created", "scientist", command=f"/proposal-approve {submitted}\nVerified.")
        self.assertEqual(self.states()[-1], "approved")
        self.model.assert_called_once()

    def test_moved_attachment_invalidates_decision_before_reinspection(self):
        self.event("opened")
        submitted = self.head
        self.head = "f" * 40
        self.comparison["files"] = [{"previous_filename": self.task + "/data/download.md",
                                     "filename": "archive/download.md", "status": "renamed"}]
        self.event("created", "scientist", command=f"/proposal-approve {submitted}\nVerified.")
        self.assertNotIn("approved", self.states())
        self.event("synchronize")
        self.assertEqual(self.states().count("submitted"), 2)

    def test_incomplete_comparison_requires_fresh_review(self):
        self.event("opened")
        self.head = "f" * 40
        self.comparison["files"] = [{"filename": f"docs/{i}.md"} for i in range(300)]
        self.event("synchronize")
        self.assertEqual(self.states().count("submitted"), 2)

    def test_forged_assignment_has_no_effect(self):
        self.event("opened")
        self.event("synchronize")
        self.comments[-1]["user"]["login"] = "author"
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nOK")
        self.assertNotIn("approved", self.states())

    def test_legacy_submission_requires_material_review(self):
        legacy = {"state": "submitted", "path": "proposals/demo/proposal.md",
                  "reviewer": "scientist", "head": self.head}
        self.comments.append({"user": {"login": "github-actions[bot]"}, "created_at": self.pr()["updated_at"],
                              "body": f"<!-- sci2env-proposal {json.dumps(legacy)} -->\nSubmitted"})
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nOK")
        self.assertNotIn("approved", self.states())

    def test_repository_configuration_drives_scientific_and_human_review(self):
        for key in ("SCI2ENV_REVIEWERS_BY_FIELD", "SCI2ENV_MODEL_URL", "SCI2ENV_MODEL"):
            del os.environ[key]
        model = {"endpoint": "https://gateway.example/v1/chat/completions",
                 "model": "configured-model", "model_revision": "v2"}
        reviewers = {"reviewers_by_field": {"astronomy": ["author"]},
                     "reviewers_domain_backup": ["backup-reviewer"]}
        with patch("rubric_review.LLM_CONFIG", model), patch("proposal_review.REVIEWER_POOL", reviewers):
            self.event("opened")
            record = list(records(self.comments))[-1]
            self.assertEqual(record["judge"]["model"], "configured-model")
            self.assertEqual(record["reviewer"], "backup-reviewer")
            self.event("created", "backup-reviewer", command=f"/proposal-approve {self.head}\nVerified.")
            self.assertEqual(self.states()[-1], "approved")

    def test_gateway_selects_matching_endpoint_and_credential(self):
        config = {"model": "@provider/model", "llm_provider": "portkey"}
        with patch("rubric_review.LLM_CONFIG", config), patch.dict(os.environ, {}, clear=True):
            settings = review_model()
            self.assertEqual(settings["endpoint"], "https://api.portkey.ai/v1/chat/completions")
            self.assertEqual(settings["api_key_secret"], "PORTKEY_API_KEY")
            os.environ["SCI2ENV_MODEL_URL"] = "https://lab.example/custom"
            settings = review_model()
            self.assertEqual(settings["endpoint"], "https://lab.example/custom")
            self.assertEqual(settings["api_key_secret"], "SCI2ENV_MODEL_KEY")

    def test_no_independent_reviewer(self):
        os.environ["SCI2ENV_REVIEWERS_BY_FIELD"] = '{"astronomy":["author"]}'
        self.event("opened")
        self.event("synchronize")
        self.assertNotIn("submitted", self.states())
        self.assertIn("缺少独立评审人", self.comments[-1]["body"])
        self.assertEqual(self.states().count("reviewer-unavailable"), 1)
        os.environ["SCI2ENV_REVIEWERS_BY_FIELD"] = '{"astronomy":["scientist"]}'
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "submitted")
        self.model.assert_called_once()

    def test_empty_expert_draft_cannot_submit(self):
        self.text = " "
        self.event("opened")
        self.event("synchronize")
        self.assertNotIn("submitted", self.states())
        self.model.assert_not_called()

    def test_model_returns_proposal_to_author_then_uncertain_goes_to_reviewer(self):
        for grade in ("Reject", "Strong Reject"):
            with self.subTest(grade=grade):
                self.head = ("b" if grade == "Reject" else "c") * 40
                self.model.return_value = {"decision": grade, "review": "Missing verification criteria"}
                self.event("synchronize")
                self.sync()
                self.assertEqual(self.states()[-1], "model-revision-requested")
                self.assertFalse(self.requests)
                self.assertIn("@author", self.comments[-1]["body"])
                self.assertIn("Missing verification criteria", self.comments[-2]["body"])
                count = len(self.comments)
                self.event("synchronize")
                self.assertEqual(len(self.comments), count)
                self.assertEqual(self.pr_state, "open")
        self.model.return_value = {"decision": "Uncertain", "review": "Needs domain expertise"}
        self.head = "d" * 40
        self.event("synchronize")
        self.sync()
        self.assertEqual(self.requests, {"scientist"})
        self.assertEqual(self.states()[-1], "submitted")
        self.assertEqual(self.model.call_count, 3)

    def test_feedback_contains_two_advisory_signals_and_folded_report(self):
        self.model.return_value = {
            "decision": "Uncertain", "decision_reason": "Check sampling.", "review": "Full <details> text",
            "author_fit": "Adjacent", "author_fit_reason": "Related field.", "coi": "Disclosed",
            "coi_reason": "Vendor affiliation.", "author_fit_review": "Author-Fit: Adjacent"}
        self.event("opened")
        body = self.comments[1]["body"]
        for expected in ("🟡 **Uncertain**", "Check sampling.", "Adjacent", "Related field.",
                         "已披露利益冲突", "Vendor affiliation.", "<summary>完整评审</summary>",
                         "Full &lt;details&gt; text", "lab-model", "/rubrics/task-proposal.md"):
            self.assertIn(expected, body)
        self.assertEqual(self.states()[-1], "submitted")

    def test_old_negative_feedback_releases_pending_reviewer(self):
        self.event("opened")
        self.sync()
        marker = self.comments[1]["body"].splitlines()[0].replace(', "grade": "Accept"', '')
        self.comments[1]["body"] = f"{marker}\n### 提案科学评审意见\n\n`{self.head}` · **Strong Reject**\n\n旧版报告"
        self.sync()
        self.assertFalse(self.requests)
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nGood.")
        self.assertNotIn("approved", self.states())
        self.event("synchronize")
        self.sync()
        self.assertEqual(self.states()[-1], "model-revision-requested")
        self.assertFalse(self.requests)
        self.model.assert_called_once()

    def test_retry_after_feedback_repairs_only_missing_notification_or_assignment(self):
        for grade in ("Reject", "Accept"):
            with self.subTest(grade=grade):
                self.comments.clear()
                self.head = ("b" if grade == "Accept" else "c") * 40
                event = {"repository": {"default_branch": "main", "private": True}}
                repo = "repos/example/science"
                plan = prepare(event, repo, 1, self.head)
                _, body = review_report(event, repo, 1, self.head, plan, {"decision": grade, "review": "Report"})
                post(f"{repo}/issues/1/comments", body)
                self.event("synchronize")
                self.event("synchronize")
                target = "submitted" if grade == "Accept" else "model-revision-requested"
                self.assertEqual(self.states(), ["registered", "feedback", target])
                self.model.assert_not_called()

    def test_close_requires_matching_current_decline_and_can_retry(self):
        repo = "repos/example/science"
        def command(actor, comment_id):
            return {"repository": {"default_branch": "main"}, "comment": {
                "id": comment_id, "user": {"login": actor}, "body": f"/proposal-decline {self.head}\nOut of scope."}}
        self.event("opened")
        self.sync()
        wrong = command("other", 42)
        record_decision(wrong, repo, 1, self.head)
        close_declined(wrong, repo, 1, self.head)
        self.assertEqual(self.pr_state, "open")
        decline = command("scientist", 43)
        record_decision(decline, repo, 1, self.head)
        self.sync()
        record_decision(decline, repo, 1, self.head)
        close_declined(wrong, repo, 1, self.head)
        self.assertEqual(self.pr_state, "open")
        old = self.head
        self.head = "e" * 40
        close_declined(decline, repo, 1, old)
        close_declined(decline, repo, 1, self.head)
        self.assertEqual(self.pr_state, "open")
        self.head = old
        close_declined(decline, repo, 1, self.head)
        close_declined(decline, repo, 1, self.head)
        self.assertEqual(self.states().count("declined"), 1)
        self.assertEqual(self.pr_state, "closed")

    def test_replacing_a_referenced_figure_reopens_an_approved_proposal(self):
        self.text += "\n![Curve](figures/curve.png)"
        def image_api(url, *args):
            if url.endswith("/git/blobs/figure"):
                return {"content": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()}
            result = self.api(url, *args)
            if url.endswith("/git/trees/3?recursive=1"):
                result["tree"].append({"mode": "100644", "path": "figures/curve.png", "size": 8, "sha": "figure"})
            return result

        with patch("proposal_review.api", side_effect=image_api):
            self.event("opened")
            self.event("created", "scientist", command=f"/proposal-approve {self.head}\nChecked.")
            self.sync()
            self.assertIn("proposal-approved ✅", self.labels)
            self.head = "c" * 40
            self.comparison["files"] = [{"filename": self.task + "/data/unrelated.png"}]
            self.event("synchronize")
            self.model.assert_called_once()
            self.head = "d" * 40
            self.comparison["files"] = [{"filename": self.task + "/figures/curve.png"}]
            self.event("synchronize")
            self.sync()
            self.assertEqual(self.model.call_count, 2)
            self.assertNotIn("proposal-approved ✅", self.labels)
            self.assertEqual(self.states()[-1], "submitted")

    def test_implementation_gate_compares_with_approved_revision(self):
        self.model.return_value = {"decision": "Strong Accept", "review": "Good"}
        self.event("opened")
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nVerified.")
        self.head = "c" * 40
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            event = root / "event.json"
            event.write_text("{}")
            output = root / "output"
            self.enter(patch.dict(os.environ, {
                "GITHUB_REPOSITORY": "example/science", "GITHUB_EVENT_PATH": str(event),
                "RUNNER_TEMP": work, "GITHUB_OUTPUT": str(output), "PR_NUMBER": "1", "REVIEW_HEAD": self.head}))
            with patch.object(sys, "argv", ["proposal_review.py", "gate"]):
                self.comparison["files"] = [{"filename": self.task + "/tests/test.sh"}]
                main()
                self.comparison["files"].append({"filename": self.task + "/tests/verification.md"})
                main()
                self.assertEqual(output.read_text(), "approved=true\napproved=false\n")

    def test_unconfigured_gateway_and_public_outside_author(self):
        self.private = False
        self.event("opened")
        self.assertEqual(self.states()[-1], "pending-model")
        self.event("synchronize")
        self.assertNotIn("submitted", self.states())
        self.private = True
        self.enter(patch("rubric_review.LLM_CONFIG", {"model": "", "endpoint": "", "model_revision": ""}))
        del os.environ["SCI2ENV_MODEL_URL"], os.environ["SCI2ENV_MODEL"]
        self.event("synchronize")
        self.model.assert_not_called()

    def test_judge_change_requires_fresh_feedback_and_assignment(self):
        self.event("opened")
        self.event("synchronize")
        os.environ["SCI2ENV_MODEL_REVISION"] = "deployment-2"
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nOK")
        self.assertEqual(self.states()[-1], "submitted")
        self.event("synchronize")
        self.assertEqual(self.states()[-3:], ["registered", "feedback", "submitted"])
        self.event("synchronize")
        self.assertEqual(list(records(self.comments))[-1]["round"], 2)
        self.event("created", "scientist", command=f"/proposal-approve {self.head}\nOld review")
        self.assertNotIn("approved", self.states())
        self.event("created", "scientist", command=f"/proposal-approve {self.head} r2\nNew review")
        self.assertEqual(self.states()[-1], "approved")
        self.assertEqual(self.model.call_count, 2)

    def test_ordinary_edits_do_not_trigger_model_or_assignment(self):
        self.event("edited", previous=self.body)
        self.assertEqual(self.states(), [])
        self.model.assert_not_called()

    def test_cannot_resubmit_after_human_requests_changes_without_an_update(self):
        self.event("opened")
        self.event("synchronize")
        self.event("created", "scientist", command=f"/proposal-revise {self.head}\nExplain weights")
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "revision-requested")

    def test_failed_gateway_can_retry_without_submitting(self):
        self.model.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            self.event("opened")
        self.assertEqual(self.states(), ["registered", "feedback-error"])
        self.model.side_effect = None
        self.event("reopened")
        self.assertEqual(self.states()[-1], "submitted")

    def staged(self, fail=False, change_head=False):
        event = {"repository": {"private": True, "default_branch": "main"}, "inputs": {"pr_number": "1"}}
        if fail:
            with self.assertRaises(OSError):
                self.review(event, change_head)
        else:
            self.review(event, change_head)

    def test_manual_retry_preserves_assignment(self):
        self.event("opened")
        self.staged()
        self.assertEqual(self.states(), ["registered", "feedback", "submitted"])
        self.model.assert_called_once()

    def test_stale_result_does_not_post(self):
        self.staged(change_head=True)
        self.assertEqual(self.comments, [])

    def test_model_failure_is_published(self):
        self.model.side_effect = OSError("unavailable")
        self.staged(fail=True)
        self.assertEqual(self.states(), ["registered", "feedback-error"])
        self.assertIn("暂时无法完成审核", self.comments[-1]["body"])


class ScientificReviewTest(unittest.TestCase):
    def test_scientific_review_is_blind_and_author_fit_is_advisory(self):
        text = "Scientific problem\n## Author Information\nExpert A\n## Grading\nMetric"
        with patch("rubric_review.call_llm", side_effect=["**Decision:** Accept",
                   "Author-Fit: Adjacent\nFit-Reason: Related.\nCOI: None\nCOI-Reason: none"]) as call:
            result = assess(text)
        self.assertEqual(result["decision"], "Accept")
        self.assertNotIn("Expert A", call.call_args_list[0].args[1])
        self.assertIn("Metric", call.call_args_list[0].args[1])
        self.assertIn("Expert A", call.call_args_list[1].args[1])
        self.assertEqual(result["author_fit"], "Adjacent")
        self.assertEqual(result["coi"], "None")
        self.assertEqual(result["author_fit_reason"], "Related.")

    def test_invalid_verdict_cannot_be_published(self):
        with patch("rubric_review.call_llm", return_value="no verdict"), self.assertRaises(ValueError):
            assess("Scientific problem")
