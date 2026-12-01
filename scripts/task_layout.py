"""Shared task identity and scientific material selection."""

import hashlib
import json
import re


SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
TASK_FILE = re.compile(rf"(tasks/{SLUG}/{SLUG}/{SLUG})/(.+)")
PACKAGE_FILES = {"task.toml", "environment/Dockerfile", "tests/Dockerfile"}
DRAFTS = ("instruction.md", "instruction.docx")


def material_version(entries):
    """Fingerprint the same tracked files from local Git or the GitHub Trees API."""
    files = sorted((path, mode, sha) for path, mode, sha in entries if path not in PACKAGE_FILES)
    return hashlib.sha256(json.dumps(files).encode()).hexdigest()
