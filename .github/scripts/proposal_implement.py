"""Resolve an approved proposal and publish its verified runtime files."""

import json
import os
from pathlib import Path
import sys
import tempfile

from implementation_patch import GATES, git, validate_index, verified
from proposal_review import TASK_FILE, api, current_verdict


def resolve(repo, number, default, expected):
    pr = api(f"repos/{repo}/pulls/{number}")
    head = pr["head"]
    if pr["state"] != "open" or pr["base"]["ref"] != default or (expected and head["sha"] != expected):
        raise ValueError("PR 已关闭、目标分支或提交已变化。请在当前版本重试。")
    if (head["repo"] or {}).get("full_name") != repo or head["ref"] == default:
        raise ValueError("自动写回需要本仓库内的 PR 工作分支。")
    record = current_verdict(f"repos/{repo}", number, head["sha"])
    task = record.get("path", "")
    match = TASK_FILE.fullmatch(task + "/instruction.md")
    if record.get("state") != "approved" or not match or match[1] != task:
        raise ValueError("当前提交没有有效的提案批准记录。")
    return head, record


def publish(repo, number, default, expected, bundle):
    head, approval = resolve(repo, number, default, expected)
    if str(approval["source_comment"]) != os.environ["DECISION"] or approval["path"] != os.environ["TASK"]:
        raise ValueError("提案的批准轮次已变化。")
    report = json.loads((bundle / "run.json").read_text())
    verified(report, approval["path"])
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp, "init", "--bare", "--quiet")
        git(tmp, "remote", "add", "origin", f"https://github.com/{repo}.git")
        git(tmp, "fetch", "--quiet", "--no-tags", "origin", f"refs/pull/{number}/head")
        if git(tmp, "rev-parse", "FETCH_HEAD").decode().strip() != expected:
            raise ValueError("生成期间 PR 已更新。")
        git(tmp, "read-tree", expected)
        patch = bundle / "runtime.patch"
        if patch.stat().st_size:
            git(tmp, "apply", "--cached", "--binary", str(patch))
        if not validate_index(tmp, expected, approval, report):
            return expected
        tree = git(tmp, "write-tree").decode().strip()
        commit = git(tmp, "-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                     "commit-tree", tree, "-p", expected, "-m", f"Implement approved task for PR #{number}").decode().strip()
        ref = "refs/heads/" + head["ref"]
        git(tmp, "push", f"--force-with-lease={ref}:{expected}", "origin", f"{commit}:{ref}")
        return commit


if __name__ == "__main__":
    repo, number, default = (os.environ[key] for key in ("GITHUB_REPOSITORY", "PR", "DEFAULT_BRANCH"))
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        if sys.argv[1] == "resolve":
            head, record = resolve(repo, number, default, os.environ.get("EXPECTED_HEAD"))
            for key, value in (("head", head["sha"]), ("task", record["path"]), ("decision", record["source_comment"])):
                print(f"{key}={value}", file=output)
        else:
            commit = publish(repo, number, default, os.environ["EXPECTED_HEAD"], Path(sys.argv[2]).resolve())
            print(f"head={commit}", file=output)
