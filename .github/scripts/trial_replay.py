"""Resolve a published trial archive and report Harbor analyses and rescoring."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from trial_archive import digest, prefix, results, transfer

MARKER = re.compile(r"<!-- sci2env-trials run=(\d+) attempt=(\d+) -->")
COMMAND = re.compile(r"/(analyze|verify)(?: run_id=([1-9]\d*)(?: attempt=([1-9]\d*))?)?")


def find_source(command, comments):
    match = COMMAND.fullmatch(command.strip())
    if not match:
        raise ValueError("Use /analyze or /verify, optionally with run_id=N and attempt=N")
    _, run, attempt = match.groups()
    candidates = []
    for comment in comments:
        if comment["user"]["login"] != "github-actions[bot]":
            continue
        marker = MARKER.fullmatch(comment["body"].partition("\n")[0])
        if marker and (not run or marker[1] == run) and (not attempt or marker[2] == attempt):
            candidates.append(tuple(map(int, marker.groups())))
    if not candidates:
        raise ValueError("No published archive for this PR and run. Start /run with storage configured.")
    return max(candidates)


def resolve():
    from proposal_review import api, items, TASK_FILE
    from validation_route import approved_implementation
    from agent_review import model_entries

    e = os.environ
    repo, pr = e["GITHUB_REPOSITORY"], int(e["PR"])
    endpoint = f"repos/{repo}"
    role = api(f"{endpoint}/collaborators/{e['GITHUB_ACTOR']}/permission")["permission"]
    if role not in {"write", "maintain", "admin"}:
        return
    if not e.get("SCI2ENV_TRIAL_STORE"):
        raise ValueError("Configure SCI2ENV_TRIAL_STORE before replaying trials")
    run, attempt = find_source(e["COMMAND"], items(f"{endpoint}/issues/{pr}/comments"))
    key = prefix(run, attempt)
    path = Path("source-manifest.json")
    transfer(f"{key}/manifest.json", path)
    manifest = json.loads(path.read_text())
    task, head = manifest["task"], manifest["head"]
    match = TASK_FILE.fullmatch(task + "/task.toml")
    if (manifest["repo"] != repo or manifest["pr"] != pr or manifest["source"] != key
            or manifest["version"] != 1 or not match or match[1] != task
            or not re.fullmatch(r"[0-9a-f]{40}", head)):
        raise ValueError("Archive identity does not match the requested PR revision")
    runner = e.get("SCI2ENV_CPU_RUNNER") or "ubuntu-latest"
    backend = "docker"
    target, judge = head, {}
    if e["MODE"] == "verify":
        package = approved_implementation(endpoint, pr, e["BRANCH"])
        if not package or package["task"] != task or package["backend"] == "manual":
            raise ValueError("Verification requires an approved Docker implementation of the same task")
        backend = package["backend"]
        target = package["head"]
        if backend == "docker-gpu":
            runner = e.get("GPU_RUNNER")
            if not runner:
                raise ValueError("Set SCI2ENV_GPU_RUNNER to verify this GPU task")
    else:
        judge = model_entries("analyze")[0][0]
    values = dict(source_run=run, source_attempt=attempt, head=head, target=target, task=task,
                  runner=runner, backend=backend, jobs=json.dumps(manifest["jobs"]), judge=json.dumps(judge))
    with open(e["GITHUB_OUTPUT"], "a") as out:
        for name, value in values.items():
            print(f"{name}={value}", file=out)


def solver_signature(checkout, task):
    # Extend TBS's verifier-only change guard to Sci2Env's data and tool trees.
    paths = ["instruction.md", "environment", "data", "tools"]
    tree = subprocess.check_output(["git", "-C", checkout, "ls-tree", "-r", "HEAD", "--",
                                    *[f"{task}/{p}" for p in paths]])
    with (Path(checkout) / task / "task.toml").open("rb") as stream:
        cfg = tomllib.load(stream)
    return tree, {k: v for k, v in cfg.items() if k != "verifier"}


def bind_analysis_task(job, task):
    # Harbor resolves a local task from config.task.path in each trial result.
    # A recorded absolute path may belong to a different CPU/GPU runner.
    if not (task / "instruction.md").is_file():
        raise ValueError("Original task instruction is missing")
    for path in job.glob("*/result.json"):
        data = json.loads(path.read_text())
        data["config"]["task"]["path"] = str(task.resolve())
        path.write_text(json.dumps(data))


def score(result):
    rewards = (result.get("verifier_result") or {}).get("rewards")
    return None if result.get("exception_info") else rewards


def write_report(mode, source, target, task, store_key):
    before = results(Path("recorded"))
    lines = []
    if mode == "analyze":
        analysis = json.loads(Path("out/analysis/analysis.json").read_text())
        rows = analysis["results"]
        if len(rows) != len(before) or any(r.get("error") or not r.get("checks") for r in rows):
            raise ValueError("Harbor did not analyze every recorded trial")
        for row in rows:
            issues = [k for k, v in row["checks"].items() if v["outcome"] == "fail"]
            lines.append(f"{row['trial_name']}: {', '.join(issues) or 'no failed criteria'}")
        details = analysis
    else:
        old = {str(r["id"]): r for r in before}
        details = []
        seen = set()
        for path in sorted(Path("out/verify").glob("*/result.json")):
            new = json.loads(path.read_text())
            cfg = json.loads((path.parent / "config.json").read_text())
            ref = cfg["source_trial"]
            trial = old.get(str(ref.get("trial_id")))
            if not trial and ref.get("path"):
                trial = next((r for r in before if r["trial_name"] == Path(ref["path"]).name), None)
            if not trial or trial["id"] in seen or score(new) is None:
                raise ValueError("Missing, duplicate or unsuccessful regrade")
            seen.add(trial["id"])
            details.append(dict(trial_id=trial["id"], trial=trial["trial_name"], before=score(trial), after=score(new)))
            lines.append(f"{trial['trial_name']}: {score(trial)} → {score(new)}")
        if seen != set(old):
            raise ValueError("Harbor did not regrade every recorded trial")
    report = dict(mode=mode, task=task, source_sha=source, target_sha=target, source_archive=store_key,
                  agent=os.getenv("SOLVER_AGENT"), model=os.getenv("SOLVER_MODEL"), results=details)
    if mode == "analyze":
        rubric = Path(__file__).resolve().parents[2] / "rubrics/trial-analysis.toml"
        report["judge"] = dict(agent=os.getenv("JUDGE_AGENT"), model=os.getenv("JUDGE_MODEL"),
                               rubric_sha256=digest(rubric))
    Path("report.json").write_text(json.dumps(report, ensure_ascii=False))
    Path("summary.txt").write_text("\n".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["resolve", "prepare", "summarize"])
    args = parser.parse_args()
    e = os.environ
    if args.operation == "resolve":
        resolve()
    elif args.operation == "prepare":
        if e["MODE"] == "verify":
            if solver_signature("original", e["TASK"]) != solver_signature("pr", e["TASK"]):
                raise SystemExit("Solver-visible inputs changed. Start a fresh /run before regrading.")
        else:
            bind_analysis_task(Path("recorded"), Path("pr") / e["TASK"])
    else:
        write_report(e["MODE"], e["HEAD_SHA"], e["TARGET_SHA"], e["TASK"],
                     prefix(e["SOURCE_RUN"], e["SOURCE_ATTEMPT"]))
