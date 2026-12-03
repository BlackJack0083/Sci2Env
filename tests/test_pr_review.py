"""Replay the proposal/validation/review transitions using GitHub-shaped records."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import agent_review
import render_agent_result
import pick_reviewer
import pr_review
from slot_marker import find_markers


class ReviewFlowTest(unittest.TestCase):
    def setUp(self):
        self.pr = {"state": "open", "head": {"sha": "abc"}, "base": {"ref": "main"},
                   "user": {"login": "author"}, "draft": False, "labels": [], "requested_reviewers": []}
        self.slots = {"domain": "domain", "technical": "technical", "final": ""}
        self.requests = set()
        self.reviews = []
        self.labels = set()
        self.valid = True
        pool = {"reviewers_by_field": {"physics": ["author", "domain"]},
                "reviewers_technical": ["technical"], "reviewers_final": ["final"]}
        self.mock("REVIEWER_POOL", pool)
        self.mock("api", side_effect=self.api)
        self.mock("items", side_effect=lambda endpoint: self.reviews)
        self.mock("sync_proposal_request", return_value={"state": "approved", "path": "tasks/science/physics/task"})
        self.mock("mechanical_checks_pass", side_effect=lambda *args: self.valid)
        self.mock("find_markers", side_effect=lambda *args: [(1, self.slots)] if self.slots else [])
        self.mock("cmd_set", side_effect=lambda a: self.slots.update({s: getattr(a, s) for s in pr_review.SLOTS}))

    def mock(self, name, *args, **kwargs):
        p = patch.object(pr_review, name, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def api(self, endpoint, *args):
        if endpoint.endswith("requested_reviewers"):
            people = {s.split("=")[1] for s in args if s.startswith("reviewers[]=")}
            if "DELETE" in args:
                self.requests -= people
            else:
                self.requests |= people
        self.pr["requested_reviewers"] = [{"login": login} for login in self.requests]
        self.pr["labels"] = [{"name": name} for name in self.labels]
        return self.pr

    def sync(self, cmd=""):
        return pr_review.review_state("owner/repo", 1, "main", cmd)

    def vote(self, who, state):
        self.reviews.append({"event": "reviewed", "id": len(self.reviews) + 1, "user": {"login": who},
                             "state": state, "commit_id": self.pr["head"]["sha"]})
        self.requests.discard(who)
        return self.sync()

    def test_review_event_cannot_assign_first_pair(self):
        self.slots.clear()
        self.sync()
        self.assertEqual(self.requests, set())
        self.assertFalse(self.slots)

    def test_parallel_final_revision_and_dismissal(self):
        self.pr["draft"] = True
        self.assertFalse(self.sync()["reviewing"])
        self.pr["draft"] = False
        self.assertEqual(self.sync()["pending"], ["domain", "technical"])
        self.assertFalse(self.vote("other", "APPROVED")["passed"])
        self.assertEqual(self.vote("domain", "APPROVED")["passed"], ["domain"])
        decision = self.vote("technical", "CHANGES_REQUESTED")
        self.assertTrue(decision["changes_requested"])
        self.assertEqual(decision["passed"], ["domain"])
        self.assertEqual(self.vote("technical", "APPROVED")["passed"], ["domain", "technical"])
        self.slots["final"] = "final"
        self.assertEqual(self.sync()["pending"], ["final"])
        self.assertTrue(self.vote("final", "APPROVED")["complete"])
        dismissed = self.vote("domain", "DISMISSED")
        self.assertFalse(dismissed["complete"])
        self.assertNotIn("final", dismissed["passed"])
        self.assertFalse(self.vote("domain", "APPROVED")["complete"])
        self.assertTrue(self.vote("final", "APPROVED")["complete"])
        self.pr["head"]["sha"] = "next"
        self.valid = False
        self.assertFalse(self.sync()["reviewing"])
        self.assertFalse(pr_review.review_state("owner/repo", 1, "main", expected_head="abc"))
        self.valid = True
        self.assertEqual(self.sync()["passed"], ["domain", "technical"])
        self.assertEqual(self.sync()["pending"], ["final"])

    def test_only_requester_reviews_a_validated_dockerfile_fix(self):
        self.vote("domain", "APPROVED")
        self.vote("technical", "APPROVED")
        before = self.vote("technical", "CHANGES_REQUESTED")
        self.assertEqual(before["passed"], ["domain"])
        self.assertTrue(before["changes_requested"])
        self.assertEqual(before["pending"], [])

        self.pr["head"]["sha"] = "dockerfile-fix"
        self.valid = False
        checking = self.sync()
        self.assertEqual(checking["passed"], ["domain"])
        self.assertEqual(checking["pending"], [])
        self.assertFalse(checking["reviewing"])
        self.assertFalse(checking["complete"])

        self.valid = True
        ready = self.sync()
        self.assertFalse(ready["changes_requested"])
        self.assertEqual(ready["pending"], ["technical"])
        self.requests.add("technical")
        self.assertEqual(self.sync()["pending"], [])
        self.assertEqual(self.vote("technical", "APPROVED")["passed"], ["domain", "technical"])
        self.valid = False
        self.assertFalse(self.sync()["reviewing"])
        self.assertFalse(self.sync()["complete"])

    def test_reassign_excludes_author_and_reconciles_roles(self):
        self.vote("domain", "APPROVED")
        with self.assertRaises(ValueError):
            self.sync("/reassign domain @author")
        pr_review.REVIEWER_POOL["reviewers_by_field"]["physics"].append("replacement")
        decision = self.sync("/reassign domain @replacement")
        self.assertEqual(decision["pending"], ["replacement", "technical"])
        self.assertNotIn("domain", decision["passed"])

    def test_empty_pool_cannot_approve(self):
        self.slots["technical"] = ""
        pr_review.REVIEWER_POOL["reviewers_technical"] = []
        decision = self.sync()
        self.assertEqual(decision["pending"], ["domain"])
        self.assertFalse(decision["complete"])


class ReuseTest(unittest.TestCase):
    def test_markers_require_bot_and_read_all_pages(self):
        body = '<!-- reviewer-slots: {"domain":"alice"} -->'
        pages = [[{"id": 1, "user": {"login": "author"}, "body": body}],
                 [{"id": 2, "user": {"login": "github-actions[bot]"}, "body": body}]]
        with patch("slot_marker._gh_json", return_value=pages):
            self.assertEqual([i for i, slots in find_markers("owner/repo", 1)], [2])

    def test_loads_count_only_pending_users_on_open_prs(self):
        pages = [[{"requested_reviewers": [{"login": "ALICE"}, {"login": "bob"}]},
                  {"requested_reviewers": []}], [{"requested_reviewers": [{"login": "bob"}]}]]
        with patch("proposal_review.api", return_value=pages) as request:
            self.assertEqual(pick_reviewer.review_loads("o/r", ["alice", "bob", "c"]), {"alice": 1, "bob": 2, "c": 0})
            request.assert_called_once_with("repos/o/r/pulls?state=open&per_page=100", "--paginate", "--slurp")

    def test_package_reviews_begin_at_latest_ready_transition(self):
        def vote(i):
            return {"id": i, "event": "reviewed", "state": "approved", "commit_id": "same", "user": {"login": "alice"}}
        timeline = [vote(1), {"event": "ready_for_review"}]
        self.assertEqual(pr_review.package_reviews(timeline, set()), {})
        timeline.append(vote(2))
        self.assertEqual(pr_review.package_reviews(timeline, set())["alice"]["state"], "APPROVED")
        timeline.append({"event": "review_dismissed", "dismissed_review": {"review_id": 2}})
        self.assertEqual(pr_review.package_reviews(timeline, set())["alice"]["state"], "DISMISSED")
        timeline.extend([vote(3), {"id": 31, "event": "commented"}])
        self.assertEqual(pr_review.package_reviews(timeline, {31}), {})

    def test_only_reported_execution_checks_count(self):
        run = {"status": "completed", "conclusion": "success", "details_url": "https://github.com/o/r/actions/runs/52"}
        with patch("pr_review.checks", return_value=[run]):
            self.assertTrue(pr_review.validated("o/r", "abc", "task"))
            run["details_url"] += "/job/123"
            self.assertFalse(pr_review.validated("o/r", "abc", "task"))

    def test_gateway_plan_uses_the_selected_secret_name(self):
        cfg = {"gateways": {"lab": {"base_url": "https://lab.example/v1", "api_key_secret": "LAB_KEY",
                                     "surfaces": ["openai"]}}, "harbor_run": {"env": "docker", "trials": 2,
               "agents": [{"llm_provider": "lab", "agent": "terminus-2", "model": "openai/lab", "run": True}]}}
        for backend, label, expected in (
            ("docker", "", "ubuntu-latest"), ("docker-gpu", "lab-gpu", "lab-gpu"),
            ("docker-gpu", "", None), ("manual", "", None),
        ):
            package = {"head": "abc", "task": "tasks/a/b/c", "backend": backend}
            with (self.subTest(backend=backend, label=label), tempfile.NamedTemporaryFile() as f,
                  patch.dict(os.environ, {"GITHUB_OUTPUT": f.name, "GPU_RUNNER": label}),
                  patch("agent_review.api", return_value={"permission": "write"}),
                  patch("agent_review.approved_implementation", return_value=package),
                  patch("agent_review.validated", return_value=True),
                  patch("agent_review.yaml.safe_load", return_value=cfg)):
                if expected is None:
                    with self.assertRaises(ValueError):
                        agent_review.plan("o/r", 1, "maintainer", "run", "main")
                    continue
                agent_review.plan("o/r", 1, "maintainer", "run", "main")
                out = dict(line.split("=", 1) for line in Path(f.name).read_text().splitlines())
                self.assertEqual(out["runner"], expected)
                self.assertEqual(out["attempts"], "2")
                model = json.loads(out["matrix"])[0]
                self.assertEqual((model["proxy_secret"], model["proxy_upstream"]), ("LAB_KEY", "https://lab.example"))

    def test_solver_scores_and_judge_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            self.addCleanup(os.chdir, cwd)
            dest = Path("jobs/run/trial")
            dest.mkdir(parents=True)
            (dest / "result.json").write_text('{"verifier_result":{"rewards":{"reward":0.4}}}')
            self.assertEqual(render_agent_result.results("run", 1), "Trial rewards: 0.4")
            with self.assertRaises(ValueError):
                render_agent_result.results("run", 2)
            Path("rubric.toml").write_text('[[criteria]]\nname="metric"')
            Path("jobs/review").mkdir()
            p = Path("jobs/review/check_report.json")
            p.write_text('{"results":[{"checks":{"metric":{"outcome":"fail","explanation":"wrong unit"}}}]}')
            self.assertIn("wrong unit", render_agent_result.results("review", 1))
            p.write_text('{"results":[{"checks":{}}]}')
            with self.assertRaises(ValueError):
                render_agent_result.results("review", 1)
