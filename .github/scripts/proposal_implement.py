"""Resolve an approved proposal and publish its verified runtime files."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from proposal_review import TASK_FILE, api, current_verdict

GATES = {"static_check", "fixture_check", "build", "oracle", "nop", "determinism", "verifier_output"}
PROVENANCE = {"authoring/provenance/node3_manifest.json", "authoring/provenance/node3_task_spec.yaml"}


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


def verified(report, task):
    if (report["task"] != task.split("/")[-1] or report["profile"] != "sci2env"
            or report["sandbox"] != "docker" or report["verdict"] != "VERIFIED"):
        raise ValueError("需要 sci2env 任务在 Docker 中取得 VERIFIED。")
    gates = report["gates"]
    if ({g["gate"] for g in gates} != GATES
            or any(g["status"] not in ("PASS", "WARN") for g in gates)
            or any(g["mode"] != "docker" for g in gates if g["gate"] != "static_check")
            or not any(s["stage"] == "WriteBack" and s["status"] == "ok" for s in report["stages"])):
        raise ValueError("验证或工作副本写入未完成。")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def validate_index(repo, head, approval, report):
    """Inspect Git's actual indexed changes before a write credential can publish them."""
    task = approval["path"]
    changes = git(repo, "diff", "--cached", "--raw", "--no-renames", "-z", head).split(b"\0")[:-1]
    manifest = "authoring/provenance/node3_manifest.json"
    owned = {}
    if git(repo, "ls-tree", head, "--", f"{task}/{manifest}"):
        owned = json.loads(git(repo, "show", f"{head}:{task}/{manifest}"))["generated"]
    written = []
    for meta, raw in zip(changes[::2], changes[1::2]):
        path = raw.decode()
        rel = Path(path).relative_to(task).as_posix()
        old_mode, mode, _, _, status = meta.decode().lstrip(":").split()
        if (not (rel == "task.toml" or rel.startswith(("environment/", "solution/", "tests/")) or rel in PROVENANCE)
                or rel.lower().endswith(".md") or any(p.startswith(".git") for p in Path(rel).parts)
                or path in approval.get("image_paths", ())
                or ("image_paths" not in approval and rel.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")))
                or old_mode not in ("000000", "100644", "100755") or mode not in ("000000", "100644", "100755")):
            raise ValueError(f"不允许写回此文件：{path}")
        if old_mode != "000000" and rel != manifest:
            digest = hashlib.sha256(git(repo, "show", f"{head}:{path}")).hexdigest()
            if owned.get(rel) != digest:
                raise ValueError(f"不能覆盖专家文件或手工修改的实现：{path}")
        written.append(("-" if status == "D" else "") + rel)
    if sorted(written) != sorted(report["written_back"]):
        raise ValueError("Git 差异与 node3 写回清单不一致。")
    # same_materials() uses the cumulative, repository-wide GitHub comparison.
    paths = git(repo, "diff", "--cached", "--name-only", "--no-renames", "-z", approval["head"]).split(b"\0")[:-1]
    if len(paths) >= 300:
        raise ValueError("累计改动达到 GitHub 提案比较上限，请人工核对。")
    return bool(written)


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
