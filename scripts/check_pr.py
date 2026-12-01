"""Check changed proposals and Harbor task directories in a pull request."""

import argparse
from pathlib import Path
import subprocess


if __package__:
    from .task_layout import DRAFTS, PACKAGE_FILES, TASK_FILE
else:
    from task_layout import DRAFTS, PACKAGE_FILES, TASK_FILE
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
         "tasks/"]
    ).decode().split("\0")
    task_ids = set()
    packages = set()
    for name in filter(None, changed):
        match = TASK_FILE.fullmatch(name)
        if not match:
            if name in {"tasks/README.md", "tasks/dataset.toml"}:
                continue
            raise SystemExit(f"Expected tasks/<domain>/<field>/<task-name>/<file>: {name}")
        task = Path(match[1])
        task_ids.add(task)
        if match[2] in PACKAGE_FILES or (task / "task.toml").is_file():
            packages.add(task)
    if len(task_ids) > 1:
        raise SystemExit("Submit one scientific task per PR.")
    for task in task_ids:
        if not any((task / name).is_file() and not (task / name).is_symlink() for name in DRAFTS):
            raise SystemExit(f"Missing instruction.md or instruction.docx in {task}")
    for task in packages:
        required = sorted(PACKAGE_FILES | {"instruction.md", "tests/test.sh", "solution/solve.sh"})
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
