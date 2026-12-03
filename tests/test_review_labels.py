"""Run the review-label worker's shell steps against recorded GitHub states."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/review-labels.yml").read_text())
STEPS = {step["name"]: step["run"] for step in WORKFLOW["jobs"]["reconcile"]["steps"] if "run" in step}


@unittest.skipUnless(shutil.which("jq"), "The GitHub Actions worker uses jq")
class ReviewLabelsWorkflowTest(unittest.TestCase):
    def test_labels_final_selection_and_replayed_invitation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            scripts = path / ".github/scripts"
            scripts.mkdir(parents=True)
            shutil.copy(ROOT / ".github/scripts/pick_reviewer.py", scripts)
            (path / ".github/reviewer-pool.yml").write_text("reviewers_final: [author, alice, bob, carol]\n")
            # The state reader is tested against native review timelines in test_pr_review.
            (scripts / "pr_review.py").write_text(
                'import shutil, sys\nshutil.copy("github-state.json", sys.argv[-1])')
            (scripts / "slot_marker.py").write_text(
                'import json, sys\nfrom pathlib import Path\np = Path("github-state.json")\n'
                's = json.loads(p.read_text()); s["slots"]["final"] = sys.argv[-1]\n'
                's.update(pending=[sys.argv[-1]]); p.write_text(json.dumps(s))')
            (path / "gh").write_text("""#!/bin/bash
set -eu
case "$1 $2" in
  "pr edit"|"label create") echo "$*" >> writes ;;
  "api repos/o/r/pulls/1") cat pr.json ;;
  "api --paginate") printf '%s\\n' 'waiting on reviewer' 'domain review ✅' ;;
  *) exit 1 ;;
esac
""")
            (path / "gh").chmod(0o755)
            env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=str(path / "out"), HEAD_SHA="abc",
                       REPO="o/r", PR="1", DEFAULT_BRANCH="main",
                       PATH=os.pathsep.join([tmp, str(Path(sys.executable).parent), os.environ["PATH"]]))
            pr = {"state": "open", "draft": False, "base": {"ref": "main"}, "head": {"sha": "abc"}}
            (path / "pr.json").write_text(json.dumps(pr))
            state = dict(head="abc", draft=False, author="author", slots={"domain": "alice", "technical": "bob", "final": ""},
                         passed=["domain", "technical"], reviewing=True, complete=False,
                         changes_requested=False, labels=["domain review ✅", "waiting on reviewer"], pending=[])

            def snapshot():
                for name in ("github-state.json", "review-state.json"):
                    (path / name).write_text(json.dumps(state))

            def run(name, **extra):
                (path / "out").write_text("")
                subprocess.run(["bash", "-eo", "pipefail", "-c", STEPS[name]], cwd=path,
                               env={**env, **extra}, check=True, capture_output=True)
                return dict(line.split("=", 1) for line in (path / "out").read_text().splitlines())

            # Previous approvals still appear while a new commit is being checked.
            # A final slot cannot be filled if validation stops passing during selection.
            snapshot()
            state["reviewing"] = False
            (path / "github-state.json").write_text(json.dumps(state))
            run("Select final reviewer")
            self.assertFalse(json.loads((path / "github-state.json").read_text())["slots"]["final"])
            state["reviewing"] = True
            snapshot()
            run("Select final reviewer")
            output = run("Apply label changes")
            self.assertEqual(output["invite_final"], "carol")
            run("Assign final reviewer", REVIEWER=output["invite_final"])
            writes = (path / "writes").read_text()
            self.assertIn("--add-label technical review ✅", writes)
            self.assertIn("--add-reviewer carol", writes)
            recorded = json.loads((path / "github-state.json").read_text())
            recorded["pending"] = []
            (path / "github-state.json").write_text(json.dumps(recorded))
            run("Assign final reviewer", REVIEWER="carol")
            self.assertEqual(writes, (path / "writes").read_text())
            state.update(slots={**state["slots"], "final": "carol"}, labels=["technical review ✅", "waiting on reviewer"],
                         passed=["domain"], changes_requested=True)
            snapshot()
            self.assertNotIn("invite_final", run("Apply label changes"))
            writes = (path / "writes").read_text()
            self.assertIn("--remove-label technical review ✅", writes)
            self.assertIn("--add-label waiting on author", writes)
            state.update(labels=["domain review ✅", "waiting on author"], changes_requested=False, pending=["bob"])
            snapshot()
            run("Apply label changes")
            run("Restore outstanding parallel review requests")
            edits = (path / "writes").read_text()[len(writes):]
            self.assertIn("--remove-label waiting on author", edits)
            self.assertIn("--add-label waiting on reviewer", edits)
            self.assertIn("--add-reviewer bob", edits)
            self.assertNotIn("domain review", edits)
            self.assertNotIn("--add-reviewer alice", edits)
            # Proposal approval hands off an existing wait before any package reviewer is assigned.
            state.update(slots=dict.fromkeys(state["slots"], ""), passed=[], reviewing=False,
                         changes_requested=False, labels=["waiting on reviewer"], pending=[])
            snapshot()
            self.assertEqual(run("Apply label changes"), {"current": "true"})
            writes = (path / "writes").read_text()
            self.assertEqual(writes.splitlines()[-1], "pr edit 1 --repo o/r --remove-label waiting on reviewer")
            pr["head"]["sha"] = "later"
            (path / "pr.json").write_text(json.dumps(pr))
            self.assertEqual(run("Apply label changes"), {})
            self.assertEqual(writes, (path / "writes").read_text())
