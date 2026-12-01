"""Verify the proposal calibration cases and classification diagnostics."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))

from proposal_feedback import Assessment
from tools.proposal_eval import CASES, evaluate, load_cases


class CalibrationTest(unittest.TestCase):
    def test_offline_cases_and_disagreements(self):
        cases = load_cases(CASES)
        self.assertEqual({c["id"] for c, _ in cases},
                         {"complete", "unreadable-data", "missing-cli", "inconsistent-units"})

        def judge(report):
            # Mimic a grader that flags every dimension on the good example
            # and misses the two broken dependencies on the evidence checklist.
            good_example = report == cases[0][1]
            checks = {key: {"status": "revise" if good_example else "pass"}
                      for c, _ in cases for key in c["expected_checks"]}
            return Assessment(checks, not good_example and not report["issues"], "fixture-model", "", "Accept")

        results = evaluate(cases, judge)
        self.assertEqual(results["unnecessary_revisions"], 1)
        self.assertEqual(results["missed_revisions"], 1)
        self.assertEqual(results["matched"], 0)
        self.assertEqual(results["cases"][1]["check_differences"],
                         {"data": {"expected": "revise", "actual": "pass"}})
