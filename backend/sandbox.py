"""Build and check the bundled reference task on a local Docker daemon."""

import argparse
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from .app import get_task, persist, record
from .storage import ROOT, engine, write


def docker(*args: str, timeout: int = 90) -> str:
    """Run one bounded Docker command and return its standard output."""
    return subprocess.check_output(
        ["docker", *args], text=True, timeout=timeout
    ).strip()


def run_container(image: str, mounts: list[str], command: list[str]) -> None:
    """Run one disposable container without network and reclaim it on timeout."""
    name = "science-env-" + uuid4().hex
    try:
        docker(
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            "--cpus",
            "1",
            "--memory",
            "512m",
            "--pids-limit",
            "64",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            *mounts,
            image,
            *command,
        )
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20)


def check(
    task_id: str, cached_base: str | None = None, version: int | None = None
) -> dict:
    """Build both trusted images and verify the candidate selected by the expert."""
    with engine.connect() as db:
        task = get_task(db, task_id, version)
    candidate = task["candidate"]
    if task["state"] != "confirm" or not candidate or candidate["kind"] != "reference":
        raise ValueError("仅支持待专家确认的内置参考题")
    workspace = (
        ROOT / "candidates" / task_id / candidate["commit"] / "workspace" / task_id
    )
    base_args = []
    if cached_base:
        # Image configuration digest of the Dockerfiles' pinned linux/amd64 manifest.
        expected = (
            "sha256:d497f3e5689c500c07dd6c13dee73cd21ed4da604e09ecd99059843c09ab8cd6"
        )
        if docker("image", "inspect", "--format", "{{.Id}}", cached_base) != expected:
            raise ValueError("缓存镜像与内置样例固定的基础镜像不符")
        base_args = ["--build-arg", "PYTHON_BASE=" + cached_base]
    images = {}
    for component, context in [("solver", "environment"), ("verifier", "tests")]:
        image = f"science-env/{component}:{candidate['commit'][:12]}"
        docker(
            "build",
            "--network=none",
            *base_args,
            "-t",
            image,
            str(workspace / context),
            timeout=240,
        )
        images[component] = docker("image", "inspect", "--format", "{{.Id}}", image)
    scores = {}
    with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
        artifacts = Path(scratch) / "artifacts"
        logs = Path(scratch) / "verifier"
        artifacts.mkdir()
        logs.mkdir()
        answer = artifacts / "mean.txt"
        for case in ("oracle", "wrong", "nop"):
            if case == "oracle":
                run_container(
                    images["solver"],
                    [
                        "-v",
                        f"{workspace / 'solution'}:/solution:ro",
                        "-v",
                        f"{artifacts}:/logs/artifacts:rw",
                    ],
                    ["sh", "/solution/solve.sh"],
                )
            elif case == "wrong":
                answer.write_text("4")
            else:
                answer.unlink()
            run_container(
                images["verifier"],
                [
                    "-v",
                    f"{artifacts}:/logs/artifacts:ro",
                    "-v",
                    f"{logs}:/logs/verifier:rw",
                ],
                ["sh", "/tests/test.sh"],
            )
            scores[case] = int((logs / "reward.txt").read_text())
    report = dict(
        provider="docker", commit=candidate["commit"], image_ids=images, scores=scores
    )
    with write() as db:
        current = get_task(db, task_id, task["version"])
        current["candidate"] = {**candidate, "sandbox": report}
        persist(db, current)
        record(db, current, "工程人员", "本机容器验证", str(scores), evidence=report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id")
    parser.add_argument(
        "--cached-base", help="Local tag of the verified, pinned base image"
    )
    args = parser.parse_args()
    print(check(args.task_id, args.cached_base))
