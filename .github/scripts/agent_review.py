"""Resolve an approved PR revision and its configured Harbor models."""

import json
import os
from pathlib import Path

import yaml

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


if __name__ == "__main__":
    env = os.environ
    plan(env["GITHUB_REPOSITORY"], int(env["PR"]), env["ACTOR"], env["MODE"], env["DEFAULT_BRANCH"])
