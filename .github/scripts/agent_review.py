"""Resolve an approved PR revision and its configured Harbor models."""

import json
import os
from pathlib import Path

import yaml

from pr_review import validated
from proposal_review import api
from validation_route import approved_implementation

ROOT = Path(__file__).resolve().parents[2]


def plan(repo, number, actor, mode, branch):
    endpoint = f"repos/{repo}"
    allowed = api(f"{endpoint}/collaborators/{actor}/permission")["permission"]
    if allowed not in {"write", "maintain", "admin"}:
        return
    package = approved_implementation(endpoint, number, branch)
    if not package:
        return
    head, task = package["head"], package["task"]
    runner = os.environ.get("SCI2ENV_CPU_RUNNER") or "ubuntu-latest"
    if mode == "run":
        if package["backend"] == "manual":
            raise ValueError("This task requires a backend other than Docker")
        if package["backend"] == "docker-gpu":
            runner = os.environ.get("GPU_RUNNER")
            if not runner:
                raise ValueError("Set the repository variable SCI2ENV_GPU_RUNNER to a Linux NVIDIA runner label")
        if not validated(repo, head, task):
            raise ValueError("Run /validate on this PR head before starting model trials")
    entries, attempts = model_entries(mode)
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        for k, v in {"task": task, "head": head, "runner": runner, "backend": package["backend"], "matrix": json.dumps(entries),
                     "attempts": attempts}.items():
            print(f"{k}={v}", file=stream)


def model_entries(mode):
    config = yaml.safe_load((ROOT / ".github/llm-config.yml").read_text())
    run = config["harbor_run"]
    if mode == "analyze" and not config["analyze"].get("enabled", True):
        raise ValueError("Trial analysis is disabled in llm-config.yml")
    entries = [config[mode]] if mode in {"analyze", "review"} else [e for e in run["agents"] if e.get("run")]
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
    return entries, run["trials"] if mode == "run" else 1


if __name__ == "__main__":
    env = os.environ
    plan(env["GITHUB_REPOSITORY"], int(env["PR"]), env["ACTOR"], env["MODE"], env["DEFAULT_BRANCH"])
