"""Read the current manifests of tasks touched by the pull request."""

import base64
import json
import subprocess
import sys
try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib
from urllib.parse import quote

from classify_task_pr import pr_files


def requests_gpu(repo, number, head):
    tasks = set()
    for change in pr_files(repo, number):
        parts = change["filename"].split("/")
        if len(parts) >= 5 and parts[0] == "tasks" and change["status"] != "removed":
            tasks.add("/".join(parts[:4]))
    for task in sorted(tasks):
        url = f"repos/{repo}/contents/{quote(task)}/task.toml?ref={head}"
        result = subprocess.run(["gh", "api", url], text=True, capture_output=True)
        if result.returncode and "(HTTP 404)" in result.stderr:
            continue  # Scientific proposals can arrive before they have a manifest.
        result.check_returncode()
        data = tomllib.loads(base64.b64decode(json.loads(result.stdout)["content"]).decode())
        if any((env.get("gpus") or 0) > 0 for env in (
            data.get("environment", {}), data.get("verifier", {}).get("environment", {})
        )):
            return True
    return False


if __name__ == "__main__":
    print(str(requests_gpu(*sys.argv[1:])).lower())
