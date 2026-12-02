"""Store Harbor jobs under an immutable GitHub run/attempt and restore them locally."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile

from scrub_harbor_secrets import scrub_file, secret_values


def digest(path):
    with path.open("rb") as stream:
        checksum = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
        return checksum.hexdigest()


def transfer(key, path, upload=False):
    prefix = os.environ["SCI2ENV_TRIAL_STORE"].rstrip("/")
    if not re.fullmatch(r"s3://[^/]+(?:/[^/]+)*", prefix):
        raise ValueError("Set SCI2ENV_TRIAL_STORE to s3://bucket/prefix")
    uri = f"{prefix}/{key}"
    cmd = ["aws"]
    if endpoint := os.getenv("SCI2ENV_S3_ENDPOINT"):
        cmd += ["--endpoint-url", endpoint]
    cmd += ["s3", "cp", "--only-show-errors"]
    subprocess.run(cmd + ([str(path), uri] if upload else [uri, str(path)]), check=True)


def prefix(run_id, attempt):
    return f"runs/{int(run_id)}/{int(attempt)}"


def results(job):
    paths = sorted(job.glob("*/result.json"))
    if not paths:
        raise ValueError(f"No recorded trials in {job}")
    return [json.loads(path.read_text()) for path in paths]


def pack(job, archive):
    results(job)
    values = secret_values()
    # Preserve empty directories, but never follow links out of the trial.
    with tarfile.open(archive, "w:gz", dereference=True) as tar:
        for path in sorted(job.rglob("*")):
            rel = path.relative_to(job)
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise ValueError(f"Unsupported entry: {rel}")
            if path.is_file():
                status = scrub_file(str(path), values)
                if status == "deleted" or (status == "redacted" and "artifacts" in rel.parts):
                    raise ValueError(f"Cannot archive a complete, unchanged scientific output: {rel}")
            tar.add(path, arcname=str(rel), recursive=False)


def restore(archive, expected, job):
    if digest(archive) != expected:
        raise ValueError("Archived job checksum mismatch")
    job.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not (member.isdir() or member.isreg()):
                raise ValueError(f"Unsupported archive member: {member.name}")
            tar.extract(member, job, filter="data")
    results(job)


def publish(directory, matrix, key, meta):
    jobs = []
    for i, model in enumerate(matrix):
        receipt = json.loads((directory / f"receipt-{i}.json").read_text())
        if receipt["index"] != i or receipt["source"] != key:
            raise ValueError("Receipt belongs to another run or model")
        jobs.append({**receipt, "agent": model["agent"], "model": model["model"]})
    manifest = Path("manifest.json")
    manifest.write_text(json.dumps({**meta, "source": key, "version": 1, "jobs": jobs}, indent=2))
    transfer(f"{key}/manifest.json", manifest, upload=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["pack", "put", "publish", "get", "report"])
    args = parser.parse_args()
    e = os.environ
    key = prefix(e.get("SOURCE_RUN") or e["GITHUB_RUN_ID"], e.get("SOURCE_ATTEMPT") or e["GITHUB_RUN_ATTEMPT"])
    archive = Path("job.tar.gz")
    index = int(e.get("JOB_INDEX", "0"))
    if args.operation == "pack":
        job = Path("jobs/run")
        if len(results(job)) != int(e["ATTEMPTS"]):
            raise ValueError("Expected all configured trial results before publishing an archive")
        pack(job, archive)
    elif args.operation == "put":
        transfer(f"{key}/jobs/{index}.tar.gz", archive, upload=True)
        Path(f"receipt-{index}.json").write_text(json.dumps({"index": index, "source": key, "sha256": digest(archive)}))
    elif args.operation == "publish":
        publish(Path("receipts"), json.loads(e["MATRIX"]), key, {
            "repo": e["GITHUB_REPOSITORY"], "pr": int(e["PR"]), "task": e["TASK"], "head": e["HEAD_SHA"]})
    elif args.operation == "get":
        transfer(f"{key}/jobs/{index}.tar.gz", archive)
        restore(archive, e["DIGEST"], Path("recorded"))
    else:
        report = Path("report.json")
        dest = f"{key}/{e['MODE']}/{e['GITHUB_RUN_ID']}/{e['GITHUB_RUN_ATTEMPT']}/{index}.json"
        transfer(dest, report, upload=True)


if __name__ == "__main__":
    main()
