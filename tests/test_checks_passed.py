"""Exercise the aggregation step with the same check-run records GitHub returns."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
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

    @unittest.skipUnless(shutil.which("jq"), "The Actions assignment steps use jq")
    def test_first_assignment_from_workflow(self):
        steps = {s.get("id"): s.get("run") for s in CONFIG["jobs"]["evaluate-and-assign"]["steps"]}
        root = WORKFLOWS.parents[1]
        with tempfile.TemporaryDirectory() as work:
            work = Path(work)
            scripts = work / ".github/scripts"
            scripts.mkdir(parents=True)
            for script in ("pick_reviewer.py", "slot_marker.py"):
                shutil.copy(root / ".github/scripts" / script, scripts)
            (scripts / "task_reviewers.py").write_text(
                'print(\'{"tasks":[{"slots":{"domain":"Returning","technical":"author"}}]}\')')
            (scripts / "pr_review.py").write_text(
                'import os\ndef mechanical_checks_pass(*args): return os.environ["GREEN"] == "true"')
            (scripts / "proposal_review.py").write_text(
                'import json, os\nfrom pathlib import Path\n'
                'def api(endpoint, *args):\n'
                '    if "state=open" in endpoint: return [[{"requested_reviewers":[{"login":"busy"}]}]]\n'
                '    return json.loads(Path("pr").read_text())\n'
                'def sync_proposal_request(*args): return {"state":"approved","path":os.environ["TASK"]}')
            (work / ".github/reviewer-pool.yml").write_text(yaml.safe_dump({
                "reviewers_by_field": {"physics": ["author", "busy", "fresh", "returning"]},
                "reviewers_technical": ["returning", "author", "technical"]}))
            (work / "gh").write_text("""#!/bin/bash
set -eu
case "$*" in
  *requested_reviewers*) echo "$*" >> invitations ;;
  *--method*|*' -X '*) printf '%s' "${!#}" | sed 's/^body=//' > marker ;;
  *'/comments?'*)
    if [[ -f marker ]]; then
      jq -ns --rawfile body marker '[[{id:1,user:{login:"github-actions[bot]"},body:$body}]]'
    else echo '[[]]'; fi ;;
  *'/pulls/1') cat pr ;;
  *) exit 2 ;;
esac
""")
            (work / "gh").chmod(0o755)
            env = dict(os.environ, PATH=str(work) + os.pathsep + str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                       REPO="o/r", PR="1", TASK="tasks/science/physics/task", AUTHOR="author", HEAD_SHA="abc",
                       DEFAULT_BRANCH="main", GITHUB_OUTPUT=str(work / "output"), GREEN="true", TASK_FIX="false")
            def run_step(name):
                (work / "output").write_text("")
                subprocess.run(["bash", "-eo", "pipefail", "-c", steps[name]], cwd=work, env=env, check=True, capture_output=True)
                return dict(line.split("=", 1) for line in (work / "output").read_text().splitlines())

            pr = {"state": "open", "base": {"ref": "main"}, "head": {"sha": "abc"}, "draft": False}
            (work / "pr").write_text(json.dumps(pr))
            self.assertEqual(run_step("pick")["domain"], "fresh")
            env["TASK_FIX"] = "true"
            selection = run_step("pick")
            self.assertEqual((selection["domain"], selection["technical"]), ("returning", "technical"))
            env.update({k.upper(): v for k, v in selection.items()})
            pr["head"]["sha"] = "new"
            (work / "pr").write_text(json.dumps(pr))
            self.assertEqual(run_step("assign"), {})
            pr["head"]["sha"] = "abc"
            (work / "pr").write_text(json.dumps(pr))
            env["GREEN"] = "false"
            self.assertEqual(run_step("assign"), {})
            self.assertFalse((work / "marker").exists())
            env["GREEN"] = "true"
            self.assertEqual(run_step("assign")["assigned"], "true")
            env.update({k.upper(): v for k, v in run_step("pick").items()})
            run_step("assign")
            calls = (work / "invitations").read_text().splitlines()
            self.assertEqual(len(calls), 1)
            self.assertIn("-f reviewers[]=returning -f reviewers[]=technical", calls[0])
