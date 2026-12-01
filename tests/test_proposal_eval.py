"""Test calibration against the Markdown review interface."""

import sys
import unittest
from unittest.mock import patch

from tools import proposal_eval


class CalibrationTest(unittest.TestCase):
    def test_mismatch_sets_failure_status(self):
        with patch.object(sys, "argv", ["proposal_eval", "--live"]), patch.object(
            proposal_eval, "assess", return_value={"decision": "Uncertain"}
        ) as judge:
            self.assertEqual(proposal_eval.main(), 1)
        self.assertTrue(all(isinstance(call.args[0], str) for call in judge.call_args_list))
