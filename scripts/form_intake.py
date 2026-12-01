"""Turn an expert form export into a task directory and an expert-authored Draft PR."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .task_layout import DRAFTS, SLUG


TEXT_PATHS = {"instruction": "instruction.md", "environment": "environment/env_requirements.md",
              "downloads": "data/download.md", "solution": "solution/solution.md",
              "verification": "tests/verification.md", "hint": "authoring/hint.md"}
FOLDERS = {"data": "data", "tool": "tools", "solution": "solution", "expected": "solution/expected",
           "test": "tests", "reference": "tests/reference", "provenance": "authoring/provenance",
           "evidence": "authoring/evidence"}


def relative(name):
    parts = name.split("/")
    if any(not part or part.startswith(".") or "\\" in part or not part.isprintable() for part in parts):
        raise ValueError(f"Invalid attachment path: {name!r}")
    return Path(*parts)


def prepare(manifest, output):
    """Materialize an export inside a new task directory, preserving expert content."""
    data = json.loads(manifest.read_text())
    slugs = [data[key] for key in ("domain", "field", "task")]
    if not all(re.fullmatch(SLUG, slug) for slug in slugs):
        raise ValueError("Invalid domain, field or task slug")
    task = Path("tasks", *slugs)
    root = output / task
    if root.exists():
        raise FileExistsError(root)
    files = {TEXT_PATHS[key]: value for key, value in data.get("text", {}).items() if value.strip()}
    executable = set()
    uploads = (manifest.parent / "uploads").absolute()
    for attachment in data.get("attachments", []):
        upload = relative(attachment["upload"])
        source = uploads / upload
        if not source.is_file() or source.resolve() != source or source.stat().st_size > 100 * 1024**2:
            raise ValueError(f"Expected a regular upload up to 100 MiB: {upload}")
        name = relative(attachment.get("name", upload.name))
        role = attachment["role"]
        if role == "instruction":
            dest = "instruction" + name.suffix.lower()
            if dest not in DRAFTS:
                raise ValueError("Expected Markdown or DOCX for the expert draft")
        else:
            dest = (Path(FOLDERS[role]) / name).as_posix()
        if dest in files:
            raise ValueError(f"Duplicate form destination: {dest}")
        files[dest] = source
        if dest.endswith(".sh") or attachment.get("executable"):
            executable.add(dest)
    if not any(name in files for name in DRAFTS):
        raise ValueError("Missing expert instruction")
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root.parent) as stage:
        package = Path(stage) / "package"
        for name, value in files.items():
            dest = package / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(value, Path):
                shutil.copyfile(value, dest)
            else:
                dest.write_text(value, encoding="utf-8")
            if name in executable:
                dest.chmod(0o755)
        package.rename(root)
    return task


def github(endpoint, payload=None):
    headers = {"Authorization": "Bearer " + os.environ["SCI2ENV_EXPERT_TOKEN"],
               "Accept": "application/vnd.github+json", "Content-Type": "application/json"}
    req = Request("https://api.github.com/" + endpoint, headers=headers,
                  data=json.dumps(payload).encode() if payload is not None else None)
    with urlopen(req, timeout=90) as response:
        return json.load(response)


def lookup(api, endpoint):
    try:
        return api(endpoint)
    except HTTPError as error:
        if error.code != 404:
            raise
        return None


def publish(output, task, repo, expert, api=github):
    """Create one initial branch and PR; retry without replacing existing submissions."""
    user = api("user")
    if user["type"] != "User" or user["login"].casefold() != expert.casefold():
        raise ValueError("The authorized GitHub identity must match the submitting expert")
    repo_url = f"repos/{repo}"
    base = api(repo_url)["default_branch"]
    branch = f"intake/{user['id']}/" + task.relative_to("tasks").as_posix()
    ref = f"{repo_url}/git/ref/heads/{branch}"
    entry = lookup(api, ref)
    if entry:
        current = api(f"{repo_url}/git/commits/" + entry["object"]["sha"])
        if len(current["parents"]) != 1:
            raise ValueError("The intake branch already has other changes")
        parent = current["parents"][0]["sha"]
    else:
        parent = api(f"{repo_url}/git/ref/heads/{base}")["object"]["sha"]
    if lookup(api, f"{repo_url}/contents/{task.as_posix()}?ref={parent}") is not None:
        raise ValueError("The task already exists at the intake base")
    parent_tree = api(f"{repo_url}/git/commits/{parent}")["tree"]["sha"]
    files = []
    for path in sorted((output / task).rglob("*")):
        if path.is_file():
            content = base64.b64encode(path.read_bytes()).decode("ascii")
            blob = api(f"{repo_url}/git/blobs", {"content": content, "encoding": "base64"})
            files.append({"path": path.relative_to(output).as_posix(), "mode": "100755" if path.stat().st_mode & 0o111 else "100644",
                          "type": "blob", "sha": blob["sha"]})
    tree = api(f"{repo_url}/git/trees", {"base_tree": parent_tree, "tree": files})["sha"]
    if entry:
        if current["tree"]["sha"] != tree:
            raise ValueError("The intake branch contains a different submission")
    else:
        commit = api(f"{repo_url}/git/commits", {"message": f"Submit {task.name}", "tree": tree, "parents": [parent]})
        try:
            api(f"{repo_url}/git/refs", {"ref": "refs/heads/" + branch, "sha": commit["sha"]})
        except HTTPError as error:
            if error.code != 422:
                raise
            other = api(ref)["object"]["sha"]
            if api(f"{repo_url}/git/commits/{other}")["tree"]["sha"] != tree:
                raise
    query = urlencode({"head": repo.split("/")[0] + ":" + branch, "base": base, "state": "all"})
    pulls = f"{repo_url}/pulls"
    matches = api(pulls + "?" + query)
    if not matches:
        try:
            matches = [api(pulls, {"title": task.name, "head": branch, "base": base, "draft": True,
                                   "body": f"专家提交的任务材料位于 `{task.as_posix()}/`。"})]
        except HTTPError as error:
            if error.code != 422:
                raise
            matches = api(pulls + "?" + query)
            if not matches:
                raise
    pr = matches[0]
    if pr["user"]["id"] != user["id"]:
        raise ValueError("PR author does not match the submitting expert")
    return pr["html_url"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="write a local task directory")
    mode.add_argument("--publish", metavar="OWNER/REPO", help="create an expert-authored Draft PR")
    parser.add_argument("--expert", help="GitHub login from the authenticated expert session")
    args = parser.parse_args()
    if args.publish and not args.expert:
        parser.error("--publish requires --expert")
    manifest = args.manifest.resolve()
    if args.output:
        print(prepare(manifest, args.output))
        return
    with TemporaryDirectory() as work:
        task = prepare(manifest, Path(work))
        print(publish(Path(work), task, args.publish, args.expert))


if __name__ == "__main__":
    main()
