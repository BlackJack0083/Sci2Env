"""Exercise draft PR events from first upload through revision and human approval."""

import base64
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from scripts.proposal_feedback import CRITERIA, feedback
from scripts.proposal_review import process, records


class ProposalEventsTest(unittest.TestCase):
    def setUp(self):
        self.body = "- 科学领域：天文\n- [ ] 确认送审"
        self.head = "a" * 40
        self.blob = "b" * 40
        self.text = "从给定光变曲线估计周期，结果用秒表示。"
        self.comments = []
        self.clock = 0
        self.private = True
        config = {"SCI2ENV_REVIEWERS_BY_FIELD": '{"天文":["author","scientist"],"物理":["other"]}',
                  "SCI2ENV_MODEL_URL": "https://gateway.example/v1/chat/completions",
                  "SCI2ENV_MODEL": "lab-model"}
        self.enter(patch.dict(os.environ, config, clear=True))
        self.enter(patch("scripts.proposal_review.api", side_effect=self.api))
        self.issues = []
        self.enter(patch("scripts.proposal_review.material_report", side_effect=self.report))
        self.model = self.enter(patch("scripts.proposal_review.feedback", return_value=(True, "已检查材料")))

    def report(self):
        return {"task": "demo", "head": self.head, "tree": self.blob, "sources": {
            "proposal.md": {"excerpt": self.text}, "solution/solution.md": {"excerpt": "复现步骤"}},
            "issues": self.issues}

    def enter(self, mock):
        result = mock.start()
        self.addCleanup(mock.stop)
        return result

    def pr(self):
        return {"number": 1, "state": "open", "draft": True, "body": self.body,
                "base": {"ref": "main"}, "head": {"sha": self.head},
                "author_association": "NONE", "user": {"login": "author"},
                "updated_at": f"2026-12-01T10:00:{self.clock:02d}Z"}

    def api(self, url, *args):
        if url.endswith("/pulls/1"):
            return self.pr()
        if "/files?" in url:
            return [[{"filename": "proposals/demo/proposal.md", "status": "added", "sha": self.blob}]]
        if url.endswith("/git/trees/" + self.head):
            return {"tree": [{"type": "tree", "path": "proposals", "sha": "collection"}]}
        if url.endswith("/git/trees/collection"):
            return {"tree": [{"type": "tree", "path": "demo", "sha": self.blob}]}
        if "/contents/" in url:
            return {"content": base64.b64encode(self.text.encode()).decode(), "sha": self.blob}
        if "/comments?" in url:
            return [list(self.comments)]
        self.assertTrue(url.endswith("/comments"))
        self.comments.append({"body": args[-1].removeprefix("body="),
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
        process(payload, "repos/example/science")

    def confirm(self, actor="author"):
        previous = self.body.replace("[x]", "[ ]")
        self.body = previous.replace("[ ]", "[x]")
        self.event("edited", actor, previous=previous)

    def states(self):
        return [r["state"] for r in records(self.comments)]

    def test_open_registers_and_reports_once(self):
        self.event("opened")
        self.event("synchronize")
        self.assertEqual(self.states(), ["registered", "feedback"])
        self.model.assert_called_once_with(self.report())
        self.assertNotIn("@scientist", str(self.comments))

    def test_submit_revise_resubmit_and_approve(self):
        self.event("opened")
        self.confirm()
        self.assertEqual(list(records(self.comments))[-1]["reviewer"], "scientist")
        self.event("created", "scientist", command=f"/revise {self.head}\nSpecify units.")
        self.blob, self.head = "d" * 40, "e" * 40
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "feedback")
        self.confirm()
        self.event("created", "scientist", command=f"/approve {self.head}\nUnits verified.")
        self.assertEqual(self.states(), ["registered", "feedback", "submitted", "revision-requested",
                                         "registered", "feedback", "submitted", "approved"])

    def test_only_author_can_confirm_and_only_assignee_can_decide(self):
        self.event("opened")
        self.confirm("other")
        self.assertNotIn("submitted", self.states())
        self.confirm()
        self.event("created", "other", command=f"/approve {self.head}\nOK")
        self.assertEqual(self.states()[-1], "submitted")

    def test_new_proposal_invalidates_old_decision(self):
        self.event("opened")
        self.confirm()
        old = self.head
        self.blob, self.head = "d" * 40, "e" * 40
        self.event("synchronize")
        self.event("created", "scientist", command=f"/approve {old}\nOK")
        self.assertNotIn("approved", self.states())

    def test_assignment_is_idempotent(self):
        self.event("opened")
        self.confirm()
        self.confirm()
        self.assertEqual(self.states().count("submitted"), 1)

    def test_implementation_commit_keeps_the_reviewed_proposal(self):
        self.event("opened")
        self.confirm()
        submitted = self.head
        self.head = "f" * 40
        self.event("synchronize")
        self.event("created", "scientist", command=f"/approve {submitted}\nVerified.")
        self.assertEqual(self.states()[-1], "approved")
        self.model.assert_called_once()

    def test_forged_assignment_has_no_effect(self):
        self.event("opened")
        self.confirm()
        self.comments[-1]["user"]["login"] = "author"
        self.event("created", "scientist", command=f"/approve {self.head}\nOK")
        self.assertNotIn("approved", self.states())

    def test_legacy_submission_requires_material_review(self):
        legacy = {"state": "submitted", "path": "proposals/demo/proposal.md",
                  "reviewer": "scientist", "head": self.head}
        self.comments.append({"user": {"login": "github-actions[bot]"}, "created_at": self.pr()["updated_at"],
                              "body": f"<!-- sci2env-proposal {json.dumps(legacy)} -->\nSubmitted"})
        self.event("created", "scientist", command=f"/approve {self.head}\nOK")
        self.assertNotIn("approved", self.states())

    def test_no_independent_reviewer(self):
        os.environ["SCI2ENV_REVIEWERS_BY_FIELD"] = '{"天文":["author"]}'
        self.event("opened")
        self.confirm()
        self.assertNotIn("submitted", self.states())
        self.assertIn("缺少独立评审人", self.comments[-1]["body"])

    def test_empty_or_unchanged_template_cannot_submit(self):
        self.text = " "
        self.event("opened")
        self.confirm()
        self.assertNotIn("submitted", self.states())
        self.model.assert_not_called()

    def test_feedback_must_precede_author_confirmation(self):
        self.confirm()
        self.assertEqual(self.states(), ["registered", "feedback"])
        self.confirm()
        self.assertEqual(self.states()[-1], "submitted")

    def test_unconfigured_gateway_and_public_outside_author(self):
        self.private = False
        self.event("opened")
        self.assertEqual(self.states()[-1], "pending-model")
        self.confirm()
        self.assertNotIn("submitted", self.states())
        self.private = True
        del os.environ["SCI2ENV_MODEL_URL"], os.environ["SCI2ENV_MODEL"]
        self.event("synchronize")
        self.model.assert_not_called()

    def test_bad_dataset_blocks_model_pass(self):
        self.issues = ["data/input.csv：列数不一致"]
        self.event("opened")
        self.confirm()
        self.assertEqual(self.states()[-1], "needs-materials")

    def test_revise_from_agent_blocks_submission(self):
        self.model.return_value = False, "solution/solution.md：请补充参考输出"
        self.event("opened")
        self.confirm()
        self.assertEqual(self.states()[-1], "needs-materials")

    def test_judge_change_requires_fresh_feedback_and_confirmation(self):
        self.event("opened")
        self.confirm()
        os.environ["SCI2ENV_MODEL_REVISION"] = "deployment-2"
        self.event("created", "scientist", command=f"/approve {self.head}\nOK")
        self.assertEqual(self.states()[-1], "submitted")
        self.confirm()
        self.assertEqual(self.states()[-2:], ["registered", "feedback"])
        self.confirm()
        self.assertEqual(list(records(self.comments))[-1]["round"], 2)
        self.event("created", "scientist", command=f"/approve {self.head}\nOld review")
        self.assertNotIn("approved", self.states())
        self.event("created", "scientist", command=f"/approve {self.head} r2\nNew review")
        self.assertEqual(self.states()[-1], "approved")
        self.assertEqual(self.model.call_count, 2)

    def test_reverting_materials_rechecks_current_cycle(self):
        self.event("opened")
        self.issues = ["data source unavailable"]
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "needs-materials")
        self.issues = []
        self.event("reopened")
        self.assertEqual(self.states()[-1], "feedback")
        self.assertEqual(self.model.call_count, 3)

    def test_ordinary_edits_do_not_trigger_model_or_assignment(self):
        self.event("edited", previous=self.body)
        self.assertEqual(self.states(), [])
        self.model.assert_not_called()

    def test_cannot_resubmit_after_human_requests_changes_without_an_update(self):
        self.event("opened")
        self.confirm()
        self.event("created", "scientist", command=f"/revise {self.head}\nExplain weights")
        self.confirm()
        self.assertEqual(self.states()[-1], "revision-requested")

    def test_failed_gateway_can_retry_without_submitting(self):
        self.model.side_effect = OSError("unavailable")
        with self.assertRaises(RuntimeError):
            self.event("opened")
        self.assertEqual(self.states(), ["registered", "feedback-error"])
        self.model.side_effect = None
        self.event("reopened")
        self.assertEqual(self.states()[-1], "feedback")


class FeedbackGatewayTest(unittest.TestCase):
    def test_posts_only_expert_text_and_returns_questions(self):
        response = MagicMock()
        rows = {key: {"status": "pass", "source": "solution/method.md", "finding": "有依据", "request": ""}
                for key in CRITERIA}
        for key in ("data", "tools"):
            rows[key]["required"] = False
        response.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": json.dumps(rows)}}]}).encode()
        report = {"sources": {"solution/method.md": {"excerpt": "Expert method"}}}
        with patch.dict(os.environ, {"SCI2ENV_MODEL_URL": "https://lab.example/feedback",
                                     "SCI2ENV_MODEL": "lab-model", "SCI2ENV_MODEL_KEY": "test"}), \
                patch("scripts.proposal_feedback.urlopen", return_value=response) as send:
            self.assertTrue(feedback(report)[0])
            rows["data"]["required"] = True
            response.__enter__.return_value.read.return_value = json.dumps(
                {"choices": [{"message": {"content": json.dumps(rows)}}]}).encode()
            self.assertFalse(feedback(report)[0])
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://lab.example/feedback")
        data = json.loads(request.data)
        self.assertEqual(json.loads(data["messages"][-1]["content"]), report)
        self.assertEqual(data["model"], "lab-model")
