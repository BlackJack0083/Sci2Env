"""Exercise the aggregation step with the same check-run records GitHub returns."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
CONFIG = yaml.safe_load((WORKFLOWS / "checks-passed.yml").read_text())


class AutomatedChecksTest(unittest.TestCase):
    def test_events_and_publishers(self):
        # PyYAML reads 'on' as a YAML 1.1 boolean.
        events = CONFIG[True]
        self.assertEqual(set(events), {"workflow_run", "workflow_dispatch"})
        self.assertEqual(events["workflow_run"]["types"], ["completed"])
        for name in ("check-pr", "review", "validate-task"):
            producer = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text())
            self.assertIn(producer["name"], events["workflow_run"]["workflows"])

    @unittest.skipUnless(shutil.which("jq"), "The Actions aggregation step uses jq")
    def test_latest_mechanical_results_gate_assignment(self):
        task = "tasks/a/b/c"
        steps = CONFIG["jobs"]["evaluate-and-assign"]["steps"]
        script = next(step["run"] for step in steps if step.get("id") == "status")
        url = "https://github.com/o/r/actions/runs/"
        def check(name, number, conclusion, details=None):
            return {"id": number, "name": f"{name} ({task})", "app": {"slug": "github-actions"},
                    "details_url": details or url + str(number), "status": "completed", "conclusion": conclusion}

        static = check("static-checks", 1, "success")
        execution = check("execution-checks", 2, "success")
        advisory = check("rubric-review", 3, "failure")
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            gh = path / "gh"
            gh.write_text('#!/bin/sh\ncat "$FIXTURE"\n')
            gh.chmod(0o755)
            env = dict(os.environ, PATH=work + os.pathsep + os.environ["PATH"], TASK=task, HEAD_SHA="abc",
                       PR="7", REPO="o/r", GITHUB_SERVER_URL="https://github.com",
                       FIXTURE=str(path / "runs"), GITHUB_OUTPUT=str(path / "output"))
            for records, passed, state in [
                ([execution], False, "not_applicable"),
                ([static, execution, advisory], True, "pass"),
                ([static, execution, advisory, check("static-checks", 4, "failure")], False, "fail"),
                ([static, execution, check("static-checks", 5, "failure", url + "5/job/20")], True, "pass"),
            ]:
                with self.subTest(state=state, records=len(records)):
                    (path / "runs").write_text(json.dumps({"check_runs": records}))
                    (path / "output").write_text("")
                    subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=env, check=True, capture_output=True)
                    result = dict(line.split("=", 1) for line in (path / "output").read_text().splitlines())
                    self.assertEqual(result["all_passed"], str(passed).lower())
                    self.assertEqual(result["static"], state)
                    if advisory in records:
                        self.assertEqual(result["review"], "fail")
