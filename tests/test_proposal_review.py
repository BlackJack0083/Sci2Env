"""Exercise proposal review events from first upload through revision and human approval."""

import sys
import hashlib
from pathlib import Path
import base64
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))

from proposal_feedback import CRITERIA, SCIENCE_CRITERIA, feedback, review_model
from proposal_review import evaluate, process, publish, records


class ProposalEventsTest(unittest.TestCase):
    def setUp(self):
        self.body = ""
        self.task = "tasks/physical-sciences/astronomy/demo"
        self.head = "a" * 40
        self.blob = "b" * 40
        self.comparison = {"status": "ahead", "files": [{"filename": self.task + "/instruction.md"}]}
        self.text = "从给定光变曲线估计周期，结果用秒表示。"
        self.comments = []
        self.clock = 0
        self.private = True
        config = {"SCI2ENV_REVIEWERS_BY_FIELD": '{"astronomy":["author","scientist"],"物理":["other"]}',
                  "SCI2ENV_MODEL_URL": "https://gateway.example/v1/chat/completions",
                  "SCI2ENV_MODEL": "lab-model"}
        self.enter(patch.dict(os.environ, config, clear=True))
        self.enter(patch("proposal_review.api", side_effect=self.api))
        self.issues = []
        self.enter(patch("proposal_review.material_report", side_effect=self.report))
        self.model = self.enter(patch("proposal_review.feedback", return_value=(True, "已检查材料")))

    def report(self):
        return {"task": self.task, "head": self.head, "sources": {
            "instruction.md": {"excerpt": self.text}, "solution/solution.md": {"excerpt": "复现步骤"}},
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
            return [[{"filename": self.task + "/instruction.md", "status": "added", "sha": self.blob}]]
        if "/compare/" in url:
            return self.comparison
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

    def states(self):
        return [r["state"] for r in records(self.comments)]

    def test_open_registers_and_reports_once(self):
        self.event("opened")
        self.event("synchronize")
        self.assertEqual(self.states(), ["registered", "feedback", "submitted"])
        self.model.assert_called_once_with(self.report())
        self.assertIn("@scientist", str(self.comments))

    def test_submit_revise_resubmit_and_approve(self):
        self.event("opened")
        self.event("synchronize")
        self.assertEqual(list(records(self.comments))[-1]["reviewer"], "scientist")
        self.event("created", "scientist", command=f"/revise {self.head}\nSpecify units.")
        self.blob, self.head = "d" * 40, "e" * 40
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "submitted")
        self.event("synchronize")
        self.event("created", "scientist", command=f"/approve {self.head}\nUnits verified.")
        self.assertEqual(self.states(), ["registered", "feedback", "submitted", "revision-requested",
                                         "registered", "feedback", "submitted", "approved"])

    def test_only_assignee_can_decide(self):
        self.event("opened")
        self.event("created", "other", command=f"/approve {self.head}\nOK")
        self.assertEqual(self.states()[-1], "submitted")

    def test_new_proposal_invalidates_old_decision(self):
        self.event("opened")
        self.event("synchronize")
        old = self.head
        self.blob, self.head = "d" * 40, "e" * 40
        self.event("synchronize")
        self.event("created", "scientist", command=f"/approve {old}\nOK")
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
        self.event("created", "scientist", command=f"/approve {submitted}\nVerified.")
        self.assertEqual(self.states()[-1], "approved")
        self.model.assert_called_once()

    def test_moved_attachment_invalidates_decision_before_reinspection(self):
        self.event("opened")
        submitted = self.head
        self.head = "f" * 40
        self.comparison["files"] = [{"previous_filename": self.task + "/data/input.csv",
                                     "filename": "archive/input.csv", "status": "renamed"}]
        self.event("created", "scientist", command=f"/approve {submitted}\nVerified.")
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
        self.event("created", "scientist", command=f"/approve {self.head}\nOK")
        self.assertNotIn("approved", self.states())

    def test_legacy_submission_requires_material_review(self):
        legacy = {"state": "submitted", "path": "proposals/demo/proposal.md",
                  "reviewer": "scientist", "head": self.head}
        self.comments.append({"user": {"login": "github-actions[bot]"}, "created_at": self.pr()["updated_at"],
                              "body": f"<!-- sci2env-proposal {json.dumps(legacy)} -->\nSubmitted"})
        self.event("created", "scientist", command=f"/approve {self.head}\nOK")
        self.assertNotIn("approved", self.states())

    def test_repository_configuration_drives_scientific_and_human_review(self):
        for key in ("SCI2ENV_REVIEWERS_BY_FIELD", "SCI2ENV_MODEL_URL", "SCI2ENV_MODEL"):
            del os.environ[key]
        model = {"endpoint": "https://gateway.example/v1/chat/completions",
                 "model": "configured-model", "model_revision": "v2"}
        reviewers = {"reviewers_by_field": {"astronomy": ["author"]},
                     "reviewers_domain_backup": ["backup-reviewer"]}
        with patch("proposal_feedback.LLM_CONFIG", model), patch("proposal_review.REVIEWER_POOL", reviewers):
            self.event("opened")
            record = list(records(self.comments))[-1]
            self.assertEqual(record["judge"]["model"], "configured-model")
            self.assertEqual(record["reviewer"], "backup-reviewer")
            self.event("created", "backup-reviewer", command=f"/approve {self.head}\nVerified.")
            self.assertEqual(self.states()[-1], "approved")

    def test_gateway_selects_matching_endpoint_and_credential(self):
        config = {"model": "@provider/model", "llm_provider": "portkey"}
        with patch("proposal_feedback.LLM_CONFIG", config), patch.dict(os.environ, {}, clear=True):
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

    def test_empty_expert_draft_cannot_submit(self):
        self.text = " "
        self.event("opened")
        self.event("synchronize")
        self.assertNotIn("submitted", self.states())
        self.model.assert_not_called()

    def test_assignment_follows_first_pass_without_author_action(self):
        self.model.return_value = False, "请补数据"
        self.event("opened")
        self.assertNotIn("submitted", self.states())
        self.head = "c" * 40
        self.model.return_value = True, "材料齐全"
        self.event("synchronize")
        self.assertEqual(self.states()[-2:], ["feedback", "submitted"])

    def test_unconfigured_gateway_and_public_outside_author(self):
        self.private = False
        self.event("opened")
        self.assertEqual(self.states()[-1], "pending-model")
        self.event("synchronize")
        self.assertNotIn("submitted", self.states())
        self.private = True
        self.enter(patch("proposal_feedback.LLM_CONFIG", {"model": "", "endpoint": "", "model_revision": ""}))
        del os.environ["SCI2ENV_MODEL_URL"], os.environ["SCI2ENV_MODEL"]
        self.event("synchronize")
        self.model.assert_not_called()

    def test_bad_dataset_blocks_model_pass(self):
        self.issues = ["data/input.csv：列数不一致"]
        self.event("opened")
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "needs-materials")

    def test_revise_from_agent_blocks_submission(self):
        self.model.return_value = False, "solution/solution.md：请补充参考输出"
        self.event("opened")
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "needs-materials")

    def test_judge_change_requires_fresh_feedback_and_assignment(self):
        self.event("opened")
        self.event("synchronize")
        os.environ["SCI2ENV_MODEL_REVISION"] = "deployment-2"
        self.event("created", "scientist", command=f"/approve {self.head}\nOK")
        self.assertEqual(self.states()[-1], "submitted")
        self.event("synchronize")
        self.assertEqual(self.states()[-3:], ["registered", "feedback", "submitted"])
        self.event("synchronize")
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
        self.assertEqual(self.states()[-1], "submitted")
        self.assertEqual(self.model.call_count, 3)

    def test_ordinary_edits_do_not_trigger_model_or_assignment(self):
        self.event("edited", previous=self.body)
        self.assertEqual(self.states(), [])
        self.model.assert_not_called()

    def test_cannot_resubmit_after_human_requests_changes_without_an_update(self):
        self.event("opened")
        self.event("synchronize")
        self.event("created", "scientist", command=f"/revise {self.head}\nExplain weights")
        self.event("synchronize")
        self.assertEqual(self.states()[-1], "revision-requested")

    def test_failed_gateway_can_retry_without_submitting(self):
        self.model.side_effect = OSError("unavailable")
        with self.assertRaises(RuntimeError):
            self.event("opened")
        self.assertEqual(self.states(), ["registered", "feedback-error"])
        self.model.side_effect = None
        self.event("reopened")
        self.assertEqual(self.states()[-1], "submitted")

    def staged(self, fail=False, change_head=False):
        event = {"repository": {"private": True, "default_branch": "main"}, "inputs": {"pr_number": "1"}}
        head = self.head
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / "comments.json"
            previous = list(self.comments)
            if fail:
                with self.assertRaises(RuntimeError):
                    evaluate(event, "repos/example/science", 1, head, output)
            else:
                evaluate(event, "repos/example/science", 1, head, output)
            self.assertEqual(self.comments, previous)
            if change_head:
                self.head = "f" * 40
            publish(event, "repos/example/science", 1, head, output)

    def test_manual_retry_then_publish_preserves_the_assignment(self):
        self.model.return_value = False, "请补充"
        self.event("opened")
        self.model.return_value = True, "已核验"
        self.staged()
        self.staged()
        self.assertEqual(self.states(), ["registered", "needs-materials", "registered", "feedback", "submitted"])
        self.assertEqual(self.model.call_count, 2)

    def test_stale_result_does_not_post(self):
        self.staged(change_head=True)
        self.assertEqual(self.comments, [])

    def test_preflight_failure_is_visible_and_does_not_call_model(self):
        with patch.dict(os.environ, {"INSPECT_RESULT": "failure"}):
            self.staged()
        self.assertEqual(self.states(), ["inspection-error"])
        self.model.assert_not_called()

    def test_model_failure_is_published(self):
        self.model.side_effect = OSError("unavailable")
        self.staged(fail=True)
        self.assertEqual(self.states(), ["registered", "feedback-error"])
        self.assertIn("暂时无法完成审核", self.comments[-1]["body"])


class FeedbackGatewayTest(unittest.TestCase):
    def setUp(self):
        self.rows = {key: {"status": "pass", "source": "solution/method.md", "finding": "有依据",
                           "request": ""} for key in CRITERIA}
        for key in ("data", "tools"):
            self.rows[key]["required"] = False
        self.report = {"sources": {"solution/method.md": {"excerpt": "Expert method"}}, "issues": []}

    def review(self, decision, omit=None):
        paragraphs = ["## Scientific Domain\nPhysical sciences / astronomy", "## Problem Statement\n估计周期"]
        for title in SCIENCE_CRITERIA:
            if title != omit:
                paragraphs.append(f"## {title}\n证据支持，抽样有局限。\n**Judgement:** Accept")
        paragraphs.append(f"## Final Analysis\n科学依据评估。\n**Decision-Reason:** 需考虑观测窗。\n**Decision:** {decision}")
        science = "\n\n".join(paragraphs)
        answer = {"science_review": science, "materials": self.rows}
        gateway = MagicMock()
        gateway.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": json.dumps(answer)}}]}).encode()
        with patch.dict(os.environ, {"SCI2ENV_MODEL_URL": "https://lab.example/feedback", "SCI2ENV_MODEL": "lab-model"}), \
                patch("proposal_feedback.urlopen", return_value=gateway) as send:
            passed, comment = feedback(self.report)
        self.assertIn(science, comment)
        return passed, json.loads(send.call_args.args[0].data)

    def test_model_receives_pinned_original_and_separate_material_requirements(self):
        passed, payload = self.review("Accept")
        self.assertTrue(passed)
        folder = Path(__file__).resolve().parents[1] / "rubrics"
        original = (folder / "task-proposal.md").read_bytes()
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         "ee45c517470df802b13a47f15123e6c47a8dc1e9d737ffc70e844c8a06466426")
        self.assertIn(original.decode(), payload["messages"][0]["content"])
        self.assertIn((folder / "proposal-materials.md").read_text(), payload["messages"][0]["content"])
        self.assertEqual(json.loads(payload["messages"][1]["content"]), self.report)

    def test_five_verdicts_and_material_gate(self):
        for verdict in ("Strong Accept", "Accept", "Uncertain", "Reject", "Strong Reject"):
            with self.subTest(verdict=verdict):
                self.assertEqual(self.review(verdict)[0], verdict in {"Strong Accept", "Accept", "Uncertain"})
        self.rows["data"]["required"] = True
        self.assertFalse(self.review("Strong Accept")[0])

    def test_incomplete_scientific_review_is_not_accepted(self):
        with self.assertRaisesRegex(ValueError, "Scope"):
            self.review("Accept", omit="Scope")
        with self.assertRaisesRegex(ValueError, "final decision"):
            self.review("pass")
