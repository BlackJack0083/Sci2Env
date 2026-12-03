# /// script
# requires-python = ">=3.10"
# dependencies = ["boto3>=1.38,<2", "requests>=2.32,<3", "tomli>=2; python_version<'3.11'"]
# ///
"""Submit a pinned task to the Lab CPU review sandbox and collect its report."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
from render_agent_result import format_review

WORKER = ROOT / "tools/lab_review"
LIFETIME_MINUTES = 30
START_TIMEOUT = 180


class Store:
    def __init__(self, namespace="reviews"):
        url = urlsplit(os.environ["SCI2ENV_TRIAL_STORE"])
        if url.scheme != "s3" or not url.netloc:
            raise ValueError("Expected SCI2ENV_TRIAL_STORE=s3://bucket/prefix")
        self.bucket = url.netloc
        self.prefix = f"{url.path.strip('/')}/{namespace}/".lstrip("/")
        self.client = boto3.client("s3", endpoint_url=os.environ["SCI2ENV_S3_ENDPOINT"],
                                   region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
                                   config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))

    def target(self, key):
        return {"Bucket": self.bucket, "Key": self.prefix + key}

    def put(self, key, body, **options):
        self.client.put_object(**self.target(key), Body=body, **options)

    def read(self, key):
        try:
            return self.client.get_object(**self.target(key))["Body"].read()
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return None
            raise

    def url(self, action, key, *, minutes=LIFETIME_MINUTES):
        return self.client.generate_presigned_url(action, Params=self.target(key),
                                                 ExpiresIn=minutes * 60 + START_TIMEOUT)

    def keys(self, prefix):
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=self.prefix + prefix)
        return (i["Key"][len(self.prefix):] for p in pages for i in p.get("Contents", []))

    def requests(self, prefix):
        return [key.removesuffix("/request.json") for key in self.keys(prefix)
                if key.endswith("/request.json")]

    def remove(self, key):
        self.client.delete_object(**self.target(key))


class Sandbox:
    def __init__(self):
        self.base = os.environ["SANDBOX_BASE_URL"].rstrip("/")
        self.project = os.environ["SANDBOX_PROJECT"]
        self.auth = (os.environ["SANDBOX_AK"], os.environ["SANDBOX_SK"])

    def api(self, method, path, **kwargs):
        return requests.request(method, self.base + path, auth=self.auth, params={"project": self.project},
                                allow_redirects=False, timeout=25, **kwargs)

    def create(self, name, *, minutes=LIFETIME_MINUTES):
        r = self.api("POST", "/sandboxes", json={
            "name": name, "image": {"uri": os.environ["SCI2ENV_SANDBOX_IMAGE"]},
            "entrypoint": ["sleep", "infinity"], "extensions": {"runtime": "sysbox"},
            "resources": {"cpu": "2", "memory": "4Gi"}, "lifecycleMinutes": minutes,
        })
        r.raise_for_status()
        return r.json()["id"]

    def ready(self, sid):
        until = time.monotonic() + START_TIMEOUT
        while time.monotonic() < until:
            r = self.api("GET", f"/sandboxes/{sid}")
            r.raise_for_status()
            data = r.json()
            state = data["status"]["state"]
            if state == "Running":
                return {"X-Sandbox-Access-Token": data["endpoints"]["accessToken"]}
            if state in {"Failed", "Stopped", "Terminated"}:
                raise RuntimeError(f"Sandbox startup: {state}")
            time.sleep(3)
        raise TimeoutError("Sandbox startup timed out")

    def start(self, sid, files):
        headers = self.ready(sid)
        proxy = f"{self.base}/sandboxes/{sid}/proxy/44772"
        setup = requests.post(proxy + "/command", headers=headers, timeout=20, json={
            "command": "install -d -m 700 /tmp/scienv-review /dev/shm/scienv-review && echo ready"})
        setup.raise_for_status()
        if not any(json.loads(line).get("text") == "ready" for line in setup.iter_lines() if line):
            raise RuntimeError("Could not prepare private worker directories")
        for name, content in files.items():
            parts = {"metadata": ("metadata.json", json.dumps({"path": name}), "application/json"),
                     "file": ("part", content, "application/octet-stream")}
            for attempt in range(7):
                r = requests.post(proxy + "/files/upload", headers=headers, files=parts, timeout=45)
                if r.ok:
                    break
                if r.status_code not in (500, 502, 503, 504) or attempt == 6:
                    raise RuntimeError(f"Sandbox file upload {name}: HTTP {r.status_code}")
                time.sleep(3)
        cmd = "nohup bash /tmp/scienv-review/worker.sh </dev/null >/tmp/scienv-worker.log 2>&1 & echo submitted"
        r = requests.post(proxy + "/command", headers=headers, json={"command": cmd}, timeout=20)
        r.raise_for_status()
        events = [json.loads(line) for line in r.iter_lines() if line]
        if not any(e.get("text") == "submitted" and e["type"] == "stdout" for e in events):
            raise RuntimeError("No acknowledgement from sandbox worker")

    def state(self, sid):
        r = self.api("GET", f"/sandboxes/{sid}")
        if r.status_code in (404, 410):
            return "Deleted"
        r.raise_for_status()
        return r.json()["status"]["state"]

    def release(self, sid):
        r = self.api("DELETE", f"/sandboxes/{sid}")
        if r.status_code not in (404, 410):
            r.raise_for_status()


def git(*args):
    return subprocess.check_output(["git", "-C", ROOT, *args])


def pin(pr, sha, head_ref=None):
    remote = git("ls-remote", "origin", head_ref or f"refs/pull/{pr}/head").decode().split()
    if not remote or remote[0] != sha:
        raise ValueError("PR head differs from the requested SHA")


def package(sha, task, *, proposal=False):
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not re.fullmatch(r"[a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*", task):
        raise ValueError("Invalid SHA or task directory")
    entries = git("ls-tree", "-rz", f"{sha}:{task}").split(b"\0")[:-1]
    names = set()
    for entry in entries:
        meta, name = entry.split(b"\t", 1)
        if meta.split()[0] not in (b"100644", b"100755"):
            raise ValueError("Task inputs must be regular files")
        names.add(name)
    if b"instruction.md" not in names:
        raise ValueError("Missing instruction.md")
    if not proposal and (b"task.toml" not in names or not any(n.startswith(b"tests/") for n in names)):
        raise ValueError("Expected an implemented Harbor task at the pinned SHA")
    return git("archive", "--format=tar.gz", f"{sha}:{task}")


def reserve(key, job, store):
    """Serialize admission across submitters on the same Lab lock volume."""
    default = Path.home() / ".local/state/scienv/locks"
    directory = Path(os.getenv("SCI2ENV_LOCK_DIR", default))
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (key.replace("/", "-") + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = store.read(key + "/request.json")
        if existing:
            previous = json.loads(existing)
            if any(previous[k] != job[k] for k in ("sha", "task", "model")):
                raise ValueError("Request ID already used for different inputs")
            return False
        store.put(key + "/request.json", json.dumps(job).encode())
        return True


def submit(args, store, h, *, head_ref=None):
    key = f"{args.pr}/{args.request}"
    pin(args.pr, args.sha, head_ref)
    archive = package(args.sha, args.task)
    rubric = (ROOT / "rubrics/task-implementation.toml").read_text().replace(
        "{{TASK_SLUG}}", args.task.split("/")[-1]).replace("{{TASK_PATH}}", args.task)
    settings = {"MODEL": os.environ["SCI2ENV_REVIEW_MODEL"], "MODEL_URL": os.environ["SCI2ENV_MODEL_URL"],
                "OPENAI_API_KEY": os.environ["SCI2ENV_MODEL_KEY"], "MAX_TURNS": "24", "JUDGE_TIMEOUT": "1200",
                "BOOTSTRAP": str(int(args.bootstrap))}
    job = {"pr": args.pr, "request": args.request, "sha": args.sha, "task": args.task, "model": settings["MODEL"],
           "expires": int(time.time()) + LIFETIME_MINUTES * 60 + START_TIMEOUT}
    if not reserve(key, job, store):
        print(f"Already submitted {key}")
        return
    sid = None
    try:
        store.put(key + "/task.tar.gz", archive)
        store.put(key + "/rubric.toml", rubric.encode())
        settings.update(INPUT_URL=store.url("get_object", key + "/task.tar.gz"),
                        REPORT_URL=store.url("put_object", key + "/check_report.json"),
                        COMPLETE_URL=store.url("put_object", key + "/complete.json"))
        sid = h.create(f"scienv-review-{args.pr}-{args.request}")
        store.put(key + "/sandbox.json", json.dumps({"id": sid}).encode())
        env = "".join(f"{k}={shlex.quote(v)}\n" for k, v in settings.items())
        h.start(sid, {"/tmp/scienv-review/worker.sh": (WORKER / "worker.sh").read_bytes(),
                      "/tmp/scienv-review/bootstrap.sh": (WORKER / "bootstrap.sh").read_bytes(),
                      "/tmp/scienv-review/rubric.toml": rubric.encode(), "/dev/shm/scienv-review/model.env": env.encode()})
    except Exception as exc:
        store.put(key + "/complete.json", json.dumps({"stage": "submission", "exit_code": 1,
                                                     "error": type(exc).__name__}).encode())
        if sid:
            h.release(sid)
        raise
    print(f"Submitted {key} ({sid})")


def collect(key, store, h):
    job = json.loads(store.read(key + "/request.json"))
    complete = store.read(key + "/complete.json")
    record = store.read(key + "/sandbox.json")
    if complete:
        done = json.loads(complete)
    elif time.time() >= job["expires"]:
        done = {"stage": "timeout", "exit_code": 124}
    else:
        state = h.state(json.loads(record)["id"]) if record else "Starting"
        if state not in {"Deleted", "Failed", "Stopped", "Terminated"}:
            return {"run_id": key, "status": "pending"}
        done = {"stage": f"sandbox-{state}", "exit_code": 1}
    if record:
        h.release(json.loads(record)["id"])
    status = "error"
    feedback = f"执行失败，阶段 {done['stage']}，退出码 {done['exit_code']}。"
    raw = store.read(key + "/check_report.json")
    if not raw and done["exit_code"] == 0:
        feedback = "执行已退出，未取得 Harbor 评审报告。"
    if raw:
        try:
            report = json.loads(raw)["results"]
            if len(report) == 1 and report[0].get("error"):
                feedback += "\n" + str(report[0]["error"]).splitlines()[0][:300]
            elif done["exit_code"] == 0:
                feedback = format_review(report, store.read(key + "/rubric.toml").decode())
                status = "findings" if any(c["outcome"] == "fail" for c in report[0]["checks"].values()) else "pass"
        except (ValueError, KeyError, TypeError):
            feedback = "Harbor 返回的 rubric 报告不完整。"
    return {"run_id": key, "sha": job["sha"], "pr": job["pr"], "model": job["model"],
            "status": status, "feedback": feedback}


def comment_body(result):
    titles = {"pass": "评审完成", "findings": "评审完成，有待核对项", "error": "执行失败"}
    feedback = "\n".join("    " + line for line in result["feedback"].splitlines())
    return (f"<!-- sci2env-lab-review -->\n### H 沙盒实现评审 · {titles[result['status']]}\n\n"
            f"受检提交 `{result['sha']}` · 模型 `{result['model']}` · 运行 `{result['run_id']}`\n\n"
            + feedback)


def publish(result, repo, comment):
    """Update only the linked review placeholder on an open, current GitHub PR."""
    if not result.get("current"):
        return
    api = requests.Session()
    api.headers.update(Authorization="Bearer " + os.environ["GH_TOKEN"])
    base = f"https://api.github.com/repos/{repo}"
    pr = api.get(f"{base}/pulls/{result['pr']}", timeout=20)
    pr.raise_for_status()
    if pr.json()["state"] != "open" or pr.json()["head"]["sha"] != result["sha"]:
        return
    url = f"{base}/issues/comments/{comment}"
    response = api.get(url, timeout=20)
    response.raise_for_status()
    obj = response.json()
    if (obj["issue_url"] != f"{base}/issues/{result['pr']}"
            or not obj["body"].startswith("<!-- sci2env-lab-review -->")
            or f"`{result['sha']}`" not in obj["body"]):
        raise ValueError("Comment is not the review placeholder for this PR revision")
    body = comment_body(result)
    if obj["body"] != body:
        api.patch(url, json={"body": body}, timeout=20).raise_for_status()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    for name in ("submit", "collect"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--pr", type=int, required=True)
        cmd.add_argument("--request", type=int, required=name == "submit")
        if name == "submit":
            cmd.add_argument("--sha", required=True)
            cmd.add_argument("--task", required=True)
            cmd.add_argument("--bootstrap", action="store_true")
        else:
            cmd.add_argument("--comment-id", type=int, help="PR comment to update (default: request ID)")
            cmd.add_argument("--publish", metavar="OWNER/REPO",
                             help="Update the review placeholder identified by --request")
    args = parser.parse_args()
    store, h = Store(), Sandbox()
    if args.cmd == "submit":
        submit(args, store, h)
        return
    if args.publish and not args.request:
        parser.error("--publish requires the placeholder comment ID via --request")
    keys = store.requests(f"{args.pr}/")
    target = f"{args.pr}/{args.request}" if args.request else None
    latest = max((int(k.split("/")[1]) for k in keys), default=None)
    for key in keys:
        if target and target != key:
            continue
        result = collect(key, store, h)
        if result["status"] != "pending":
            result["current"] = (int(key.split("/")[1]) == latest and
                                 git("ls-remote", "origin", f"refs/pull/{args.pr}/head").decode().split()[:1] == [result["sha"]])
        if args.publish:
            publish(result, args.publish, args.comment_id or args.request)
        print(json.dumps(result, ensure_ascii=False))
    if target and target not in keys:
        parser.error("Request does not exist")


if __name__ == "__main__":
    main()
