"""Verify a node3 Docker report and its proposed Git index before publication."""

import hashlib
import json
from pathlib import Path
import subprocess

GATES = {"static_check", "fixture_check", "build", "oracle", "nop", "determinism", "verifier_output"}
PROVENANCE = {"authoring/provenance/node3_manifest.json", "authoring/provenance/node3_task_spec.yaml"}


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
