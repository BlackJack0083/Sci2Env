"""Verify that only the assigned reviewer can decide on the submitted revision."""

import unittest
from unittest.mock import patch

from scripts.proposal_review import handle, latest_record


class ProposalReviewTest(unittest.TestCase):
    def setUp(self):
        self.head = "a" * 40
        self.comments = []

    def api(self, url, *args):
        if url.endswith("/1"):
            return {"state": "open", "draft": True, "user": {"login": "author"},
                    "head": {"sha": self.head}}
        if "/files?" in url:
            return [[{"filename": "proposals/demo/proposal.md", "status": "added"}]]
        return [self.comments]

    def send(self, actor, text):
        event = {"issue": {"number": 1}, "comment": {"id": 1, "body": text,
                 "user": {"login": actor}}}
        with patch("scripts.proposal_review.api", side_effect=self.api):
            reply = handle(event, "repos/example/science", {"scientist", "other", "author"})
        self.comments.append({"body": reply, "user": {"login": "github-actions[bot]"}})
        return reply

    def test_revise_and_resubmit(self):
        self.send("author", "/proposal-review @scientist")
        self.send("scientist", f"/revise {self.head}\nSpecify units.")
        self.assertEqual(latest_record(self.comments)["state"], "revision-requested")
        self.head = "b" * 40
        self.send("author", "/proposal-review @scientist")
        self.send("scientist", f"/approve {self.head}\nUnits confirmed.")
        self.assertEqual(latest_record(self.comments)["state"], "approved")

    def test_other_reviewer_and_stale_revision(self):
        self.send("author", "/proposal-review @scientist")
        self.send("other", f"/approve {self.head}\nOK")
        self.head = "b" * 40
        self.send("scientist", f"/approve {self.head}\nOK")
        self.assertEqual(latest_record(self.comments)["state"], "submitted")

    def test_author_cannot_assign_self(self):
        self.send("author", "/proposal-review @author")
        self.assertEqual(latest_record(self.comments), {})

    def test_contributor_cannot_forge_assignment(self):
        self.send("author", "/proposal-review @scientist")
        self.comments[-1]["user"]["login"] = "author"
        self.send("scientist", f"/approve {self.head}\nOK")
        self.assertEqual(latest_record(self.comments), {})
