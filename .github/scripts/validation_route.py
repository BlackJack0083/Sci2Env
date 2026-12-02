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
    return config_backend(repo, config)


def config_backend(repo, config):
    blob = api(f"{repo}/git/blobs/{config['sha']}")
    cfg = tomllib.loads(base64.b64decode(blob["content"]).decode())
    gpu = False
    for env in (cfg.get("environment", {}), cfg.get("verifier", {}).get("environment", {})):
        backend = env.get("backend") or env.get("validate_env") or "docker"
        if backend != "docker" or env.get("tpu") or env.get("tpus"):
            return "manual"
        gpu = gpu or (env.get("gpus") or 0) > 0
    return "docker-gpu" if gpu else "docker"


def approved_implementation(repo, number, branch):
    """Resolve the approved implementation and resource route at one PR head."""
    pr = api(f"{repo}/pulls/{number}")
    if pr["state"] != "open" or pr["base"]["ref"] != branch:
        return None
    head = pr["head"]["sha"]
    record = current_verdict(repo, number, head)
    if record.get("state") != "approved":
        return None
    task = record["path"]
    match = TASK_FILE.fullmatch(task + "/task.toml")
    if not match or match[1] != task:
        raise ValueError(f"Invalid task directory: {task}")
    files = api(f"{repo}/contents/{task}?ref={head}")
    config = next((f for f in files if f["name"] == "task.toml" and f["type"] == "file"), None)
    if not config:
        raise ValueError("This revision has no task.toml implementation")
    return {"head": head, "task": task, "backend": config_backend(repo, config)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "pr", "before", "head", "branch"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args()
    print(json.dumps(route(f"repos/{args.repo}", args.pr, args.before, args.head, args.branch)))
