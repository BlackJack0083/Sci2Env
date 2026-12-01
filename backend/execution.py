"""Offline package preparation and clearly identified demo evidence."""

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .storage import ROOT

TEMPLATE = Path(__file__).parent / "mean-distance"
SAMPLE = {
    "title": "距离观测的算术均值",
    "domain": "科研计算",
    "question": "读取 observations.jsonl 中的三条距离观测（毫米），将算术均值写入 /logs/artifacts/mean.txt。",
    "method": "按行解析 JSON，读取 value 字段，以观测条数为分母计算算术均值。",
    "rubric": "提交一个数值，绝对误差不超过 1e-8；空文件和错误结果得 0。",
}


def git(path, *args):
    """Run Git against the local candidate repository."""
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


def check_reference(task):
    """Run only bundled trusted scripts on synthetic data in a temporary directory."""
    import os

    with tempfile.TemporaryDirectory() as tmp:
        env = dict(
            os.environ,
            INPUT_FILE=str(task / "environment/observations.jsonl"),
            OUTPUT_DIR=tmp,
            ARTIFACT_DIR=tmp,
            VERIFIER_DIR=tmp,
        )
        answer = Path(tmp) / "mean.txt"
        results = {}
        for case in ("oracle", "wrong", "nop"):
            if case == "oracle":
                subprocess.run(["sh", task / "solution/solve.sh"], env=env, check=True)
            elif case == "wrong":
                answer.write_text("4")
            else:
                answer.unlink()
            subprocess.run(["sh", task / "tests/test.sh"], env=env, check=True)
            results[case] = int((Path(tmp) / "reward.txt").read_text())
    return results


def prepare(
    task_id, revision, version, draft, materials, previous=None, generated=None
):
    """Commit a reproducible draft; execute the fixture only for its exact inputs."""
    root = ROOT / "candidates" / task_id
    root.mkdir(parents=True, exist_ok=True)
    same_inputs = all(
        draft[k] == SAMPLE[k] for k in ("question", "method", "rubric", "domain")
    )
    sample = same_inputs and not materials and generated is None
    # Stage a fresh candidate so a failed request can be repeated.
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        repo = Path(tmp)
        task = repo / "workspace" / task_id
        if generated:
            for name, content in generated.items():
                destination = task / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content)
                if name.endswith(".sh"):
                    destination.chmod(0o755)
        elif sample:
            shutil.copytree(TEMPLATE, task)
        else:
            task.mkdir(parents=True)
            (task / "instruction.md").write_text(draft["question"])
        (repo / "proposal.json").write_text(
            json.dumps(
                {"revision": revision, **draft, "materials": materials},
                ensure_ascii=False,
                indent=2,
            )
        )
        (repo / "candidate.json").write_text(
            json.dumps({"version": version, "demo_only": True})
        )
        checks = check_reference(task) if sample else {}
        if previous:
            shutil.copytree(root / previous["commit"] / ".git", repo / ".git")
        else:
            git(repo, "init", "-q", "-b", "draft")
        git(repo, "add", "-A")
        git(
            repo,
            "-c",
            "user.name=Science Env Demo",
            "-c",
            "user.email=demo@localhost",
            "commit",
            "-qm",
            f"Prepare {task_id} revision {revision} candidate {version}",
        )
        commit = git(repo, "rev-parse", "HEAD")
        destination = root / commit
        if not destination.exists():
            shutil.copytree(repo, destination)
    return {
        "commit": commit,
        "kind": "generated" if generated else ("reference" if sample else "scaffold"),
        "checks": checks,
        "builder": "not_connected",
        "review": "not_started",
    }


def review(task_id: str, commit: str) -> dict:
    """Check expected entry points in the exact candidate submitted for review."""
    workspace = ROOT / "candidates" / task_id / commit / "workspace" / task_id
    paths = [
        "instruction.md",
        "task.toml",
        "environment/Dockerfile",
        "solution/solve.sh",
        "tests/Dockerfile",
        "tests/test.sh",
    ]
    checks = {name: (workspace / name).is_file() for name in paths}
    checks["solver_context_excludes_verifier_and_solution"] = not any(
        p.name in {"solution", "tests", "solve.sh", "test.sh"}
        for p in (workspace / "environment").rglob("*")
    )
    return {
        "engine": "static",
        "commit": commit,
        "checks": checks,
        "passed": all(checks.values()),
    }


def export_bytes(task, history, materials):
    """Export an internal demo directory; omit credentials and transient workspace paths."""
    from io import BytesIO
    from zipfile import ZipFile, ZIP_DEFLATED

    buf = BytesIO()
    task_id = task["id"]
    candidate = task["candidate"]
    repo = ROOT / "candidates" / task_id / candidate["commit"]
    with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
        files = {}

        def add(name, data):
            raw = data if isinstance(data, bytes) else data.encode()
            archive.writestr(name, raw)
            files[name] = hashlib.sha256(raw).hexdigest()

        for file in sorted((repo / "workspace").rglob("*")):
            if file.is_file():
                add(file.relative_to(repo).as_posix(), file.read_bytes())
        add("proposal.json", (repo / "proposal.json").read_bytes())
        local_images = candidate.get("sandbox", {}).get("image_ids", {})
        record = {
            "environment_id": task_id,
            "version": candidate["commit"],
            "demo_only": True,
            "lifecycle_status": task["state"],
            "workspace_path": f"workspace/{task_id}/",
            "instruction_path": f"workspace/{task_id}/instruction.md",
            "verifier_path": f"workspace/{task_id}/tests/test.sh"
            if candidate["kind"] in {"reference", "generated"}
            else None,
            "image_digest": None,
            "solver_local_image_id": local_images.get("solver"),
            "verifier_local_image_id": local_images.get("verifier"),
            "evidence_path": "evidence.json",
        }
        add("jsonl/index.jsonl", json.dumps(record) + "\n")
        add(
            "evidence.json",
            json.dumps(
                {
                    "candidate": candidate,
                    "runs": task["runs"],
                    "history": history,
                    "assets": materials,
                },
                ensure_ascii=False,
            ),
        )
        archive.writestr(
            "manifest.json", json.dumps({**record, "files": files}, indent=2)
        )
    return buf.getvalue()
