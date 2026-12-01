"""Check changed proposals and Harbor task directories in a pull request."""

import argparse
from pathlib import Path
import re
import subprocess


SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CHECKS = (
    "check-separate-verifier.sh",
    "check-dockerfile-platform.sh",
    "check-nproc.sh",
    "check-dockerfile-references.sh",
    "check-compose-host-binds.sh",
    "check-verifier-tooling-baked.sh",
    "check-trial-network-fetch.sh",
    "check-pip-pinning.sh",
)


def check_changes(base: str, head: str) -> None:
    """Validate files in the checked-out head relative to its base."""
    changed = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", base, head, "--",
         "proposals/", "tasks/"]
    ).decode().split("\0")
    task_ids = set()
    packages = set()
    for name in filter(None, changed):
        parts = Path(name).parts
        if len(parts) < 3 or not SLUG.fullmatch(parts[1]):
            raise SystemExit(f"Expected <area>/<task-id>/<file>: {name}")
        task_ids.add(parts[1])
        if parts[0] == "tasks":
            packages.add(parts[1])
    if len(task_ids) > 1:
        raise SystemExit("Submit one scientific task per PR.")
    for task_id in task_ids:
        proposal = Path("proposals", task_id, "proposal.md")
        if proposal.is_symlink() or not proposal.is_file():
            raise SystemExit(f"Missing expert proposal: {proposal}")
        content = proposal.read_text().strip()
        if not content or content == Path("templates/proposal.md").read_text().strip():
            raise SystemExit(f"Write the expert proposal before submitting {proposal}")
    for task_id in packages:
        task = Path("tasks", task_id)
        required = ("task.toml", "instruction.md", "environment/Dockerfile",
                    "tests/Dockerfile", "tests/test.sh", "solution/solve.sh")
        if task.is_symlink() or any(path.is_symlink() for path in task.rglob("*")):
            raise SystemExit(f"Package contains a symbolic link: {task}")
        for name in required:
            if not (task / name).is_file():
                raise SystemExit(f"Missing {task / name}")
        for check in CHECKS:
            subprocess.run(["bash", f"ci_checks/{check}", str(task)], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    args = parser.parse_args()
    check_changes(args.base, args.head)
