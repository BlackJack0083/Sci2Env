"""Run a configured Harbor judge or solver and format its evidence for the PR."""

import argparse
import base64
import json
import math
import os
from pathlib import Path
import subprocess

import yaml

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from pr_review import validated
from proposal_review import TASK_FILE, api, current_verdict

ROOT = Path(__file__).resolve().parents[2]


def plan(repo, number, actor, mode, branch):
    endpoint = f"repos/{repo}"
    allowed = api(f"{endpoint}/collaborators/{actor}/permission")["permission"]
    pr = api(f"{endpoint}/pulls/{number}")
    if allowed not in {"write", "maintain", "admin"} or pr["state"] != "open" or pr["base"]["ref"] != branch:
        return
    head = pr["head"]["sha"]
    record = current_verdict(endpoint, number, head)
    if record.get("state") != "approved":
        return
    task = record["path"]
    match = TASK_FILE.fullmatch(task + "/task.toml")
    if not match or match[1] != task:
        raise ValueError("Invalid task path")
    if mode == "run" and not validated(repo, head, task):
        raise ValueError("Model trials require passing CPU Docker validation on this commit")
    files = api(f"{endpoint}/contents/{task}?ref={head}")
    if not any(f["name"] == "task.toml" and f["type"] == "file" for f in files):
        raise ValueError("The approved proposal has no implementation on this commit")
    config = yaml.safe_load((ROOT / ".github/llm-config.yml").read_text())
    run = config["harbor_run"]
    entries = [config["review"]] if mode == "review" else [e for e in run["agents"] if e.get("run")]
    if mode == "run" and (run["env"] != "docker" or run["trials"] < 1):
        raise ValueError("Configure a Docker trial with at least one attempt")
    for entry in entries:
        provider = entry["llm_provider"]
        if provider not in config["gateways"]:
            raise ValueError(f"Unsupported Harbor gateway: {provider}")
        # TBS's proxy already accepts an OpenAI-compatible upstream. Route
        # terminus-2 there using the trusted gateway configuration and secret.
        if provider != "direct" and entry["agent"] == "terminus-2":
            gateway = config["gateways"][provider]
            if "openai" not in gateway["surfaces"] or not gateway["base_url"]:
                raise ValueError(f"Configure the Chat Completions endpoint for {provider}")
            entry["proxy_upstream"] = gateway["base_url"].rstrip("/").removesuffix("/v1")
            entry["proxy_secret"] = entry.get("portkey_key") or gateway["api_key_secret"]
        elif provider != "direct" and (mode == "run" or provider == "lab"):
            raise ValueError(f"Use terminus-2 for a proxied model trial on {provider}")
    if not entries:
        raise ValueError("No enabled model in .github/llm-config.yml")
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        for k, v in {"task": task, "head": head, "matrix": json.dumps(entries),
                     "attempts": 1 if mode == "review" else run["trials"]}.items():
            print(f"{k}={v}", file=stream)


def execute(task, mode, config, attempts):
    path = Path("pr") / task
    if any(p.is_symlink() for p in [path, *path.parents, *path.rglob("*")]):
        raise ValueError("Symbolic links are not supported in a reviewed package")
    # Keep submission-specific Compose overrides off credentialed Docker hosts.
    if mode == "run" and any((path / dirname / "docker-compose.yaml").exists() for dirname in ("environment", "tests")):
        raise ValueError("Custom Compose tasks need a dedicated model-trial runner")
    common = ["-a", config["agent"], "-m", config["model"], "-e", "docker",
              "--job-name", mode, "-o", "jobs"]
    flags = json.loads(base64.b64decode(os.environ["GATEWAY_FLAGS_B64"]))
    for k, v in (config.get("kwargs") or {}).items():
        flags.extend(["--ak", f"{k}={v}"])
    for k, v in (config.get("env") or {}).items():
        flags.extend(["--ae", f"{k}={v}"])
    if mode == "review":
        rubric = (ROOT / "rubrics/task-implementation.toml").read_text()
        Path("rubric.toml").write_text(rubric.replace("{{TASK_PATH}}", task).replace("{{TASK_SLUG}}", path.name))
        cmd = ["harbor", "check", str(path), "-r", "rubric.toml"]
    else:
        cmd = ["harbor", "run", "-p", str(path), "-k", str(attempts)]
    subprocess.run(cmd + common + flags, check=True)


def results(mode, attempts):
    root = Path("jobs") / mode
    if mode == "run":
        trials = [json.loads(p.read_text()) for p in sorted(root.glob("*/result.json"))]
        if len(trials) != attempts:
            raise ValueError("Incomplete Harbor trials")
        scores = []
        for trial in trials:
            rewards = (trial.get("verifier_result") or {}).get("rewards") or {}
            score = rewards.get("reward")
            if trial.get("exception_info") or type(score) not in (int, float) or not math.isfinite(score):
                raise ValueError("Harbor did not return a valid trial reward")
            scores.append(str(score))
        return "Trial rewards: " + ", ".join(scores)
    report = json.loads((root / "check_report.json").read_text())["results"]
    expected = [c["name"] for c in tomllib.loads(Path("rubric.toml").read_text())["criteria"]]
    if len(report) != 1 or report[0].get("error") or set(report[0]["checks"]) != set(expected):
        raise ValueError("Incomplete Harbor rubric report")
    lines = []
    for name in expected:
        check = report[0]["checks"][name]
        if check["outcome"] not in {"pass", "fail", "not_applicable"}:
            raise ValueError("Unknown rubric outcome")
        explanation = " ".join(check["explanation"].split()).replace("@", "＠")
        lines.append(f"{name} [{check['outcome']}]  {explanation[:750]}")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "execute"])
    args = parser.parse_args()
    env = os.environ
    mode = env["MODE"]
    if args.command == "plan":
        plan(env["GITHUB_REPOSITORY"], int(env["PR"]), env["ACTOR"], mode, env["DEFAULT_BRANCH"])
    else:
        cfg = json.loads(env["AGENT_CONFIG"])
        attempts = int(env["ATTEMPTS"])
        execute(env["TASK"], mode, cfg, attempts)
        Path("result.txt").write_text(results(mode, attempts))
