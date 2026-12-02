"""Select the approved package and the validation backend for this PR head."""

import argparse
import base64
import json

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from proposal_review import TASK_FILE, api, current_verdict, same_materials


def runtime_file(path, task):
    """Which files from this push can affect the packaged environment or its score?"""
    prefix = task + "/"
    if not path.startswith(prefix):
        return False
    name = path[len(prefix):]
    return name == "task.toml" or (
        name.startswith(("environment/", "solution/", "tests/", "data/", "tools/"))
        and not name.lower().endswith(".md")
    )


def route(repo, pr, before, head, branch):
    """Classify one synchronized PR revision before checking the package and starting a runner."""
    info = api(f"{repo}/pulls/{pr}")
    if (info["state"] != "open" or info["head"]["sha"] != head or info["base"]["ref"] != branch):
        return {}
    verdict = current_verdict(repo, pr, head)
    if verdict.get("state") != "approved":
        return {}
    # Only a package write after approval starts validation. An approval on
    # this head cannot turn an earlier, unapproved upload into a write-back.
    task = verdict["path"]
    if not same_materials(repo, verdict, before, task):
        return {}
    changes = api(f"{repo}/compare/{before}...{head}?per_page=1")
    if changes["status"] != "ahead":
        return {}
    paths = (name for f in changes["files"] for name in (f["filename"], f.get("previous_filename", "")))
    if not any(runtime_file(name, task) for name in paths):
        if len(changes["files"]) >= 300:
            raise ValueError("GitHub truncated the write-back diff")
        return {}
    if not (match := TASK_FILE.fullmatch(task + "/task.toml")) or match[1] != task:
        raise ValueError(f"Invalid task directory: {task}")
    return {"task": task, "backend": package_backend(repo, task, head)}


def package_backend(repo, task, head):
    """Read the solver and verifier requirements for a pinned task revision."""
    entries = api(f"{repo}/contents/{task}?ref={head}")
    config = next((e for e in entries if e["name"] == "task.toml" and e["type"] == "file"), None)
    if not config:
        # Route incomplete write-backs to the required-files check for a precise error.
        return "docker"
    blob = api(f"{repo}/git/blobs/{config['sha']}")
    cfg = tomllib.loads(base64.b64decode(blob["content"]).decode())
    for env in (cfg.get("environment", {}), cfg.get("verifier", {}).get("environment", {})):
        backend = env.get("backend") or env.get("validate_env") or "docker"
        if backend != "docker" or env.get("gpus") or env.get("tpus"):
            return "manual"
    return "docker"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "pr", "before", "head", "branch"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args()
    print(json.dumps(route(f"repos/{args.repo}", args.pr, args.before, args.head, args.branch)))
