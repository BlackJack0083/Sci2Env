# /// script
# requires-python = ">=3.10"
# dependencies = ["boto3>=1.38,<2", "requests>=2.32,<3", "tomli>=2; python_version < '3.11'"]
# ///
"""Implement an approved GitLab proposal in H and validate the commit written to its MR."""

import argparse
import base64
import json
import os
from pathlib import Path
from urllib.parse import quote
import shlex
import subprocess
import sys
import tempfile
import time

from gitlab_review import GitLab, PROPOSAL, approval_note, approved_task, note_event
import sandbox_jobs as jobs
from implementation_patch import git, validate_index, verified

MINUTES = 90
COMMAND = "/proposal-implement"


def save(store, key, obj):
    store.put(key, json.dumps(obj).encode())


def decision(api, iid):
    bot = int(os.environ.get("SCI2ENV_PROPOSAL_BOT_ID") or api.me())
    return approval_note(api.notes(iid), bot)


def writable(mr, api):
    return (mr["state"] == "opened" and mr["target_branch"] == api.branch
            and mr["source_project_id"] == api.project == mr["target_project_id"]
            and mr["source_branch"] not in {api.branch, os.environ["CI_DEFAULT_BRANCH"]})


def platform_archive(commit):
    paths = ["implement/src", "ci_checks", ".github/scripts/retry_docker_build.py"]
    # Similarity needs only the default branch's instructions, not every dataset.
    names = jobs.git("ls-tree", "-r", "-z", "--name-only", commit, "--", "tasks").split(b"\0")
    paths += [p.decode() for p in names if p.endswith(b"/instruction.md")]
    return jobs.git("archive", "--format=tar.gz", commit, "--", *paths)


def start(phase, sha, job, store, sandbox):
    key = job["key"] + "/" + phase
    task = job["task"]
    # Persist the lease deadline before requesting a sandbox so an interrupted
    # dispatch is recoverable by a later schedule.
    job.update(phase=phase, expires=int(time.time()) + MINUTES * 60 + jobs.START_TIMEOUT)
    save(store, "pending/" + job["key"], job)
    sid = None
    try:
        store.put(key + "/input.tgz", jobs.package(sha, task, proposal=phase == "implement"))
        settings = {"TASK": task, "PHASE": phase,
                    "NODE3_PIP_INDEX_URL": os.getenv("NODE3_PIP_INDEX_URL", ""),
                    "NODE3_PIP_TRUSTED_HOST": os.getenv("NODE3_PIP_TRUSTED_HOST", "")}
        objects = {"INPUT_URL": ("get_object", key + "/input.tgz"),
                   "PLATFORM_URL": ("get_object", job["key"] + "/platform.tgz"),
                   "COMPLETE_URL": ("put_object", key + "/complete.json")}
        if phase == "implement":
            objects.update(REPORT_URL=("put_object", key + "/run.json"), PATCH_URL=("put_object", key + "/runtime.patch"))
            for name in ("SCI2ENV_MODEL", "SCI2ENV_MODEL_KEY", "SCI2ENV_MODEL_URL", "SCI2ENV_MODEL_REVISION"):
                settings[name] = os.environ.get(name, "")
        settings.update({k: store.url(method, path, minutes=MINUTES) for k, (method, path) in objects.items()})
        env = "".join(f"{k}={shlex.quote(v)}\n" for k, v in settings.items())
        # Both phases use the same trusted controller revision even across a deployment.
        worker = jobs.git("show", job["controller"] + ":tools/lab_review/implement.sh")
        sid = sandbox.create(f"scienv-{phase}-{job['iid']}-{job['note']}", minutes=MINUTES)
        save(store, key + "/sandbox.json", {"id": sid})
        sandbox.start(sid, {"/tmp/scienv-review/worker.sh": worker, "/dev/shm/scienv-review/model.env": env.encode()})
    except Exception:
        save(store, key + "/complete.json", {"stage": "submission", "exit_code": 1})
        if sid:
            sandbox.release(sid)
        raise


def submit(payload, api, store, sandbox):
    event = note_event(payload, api.project)
    if not event:
        return
    iid, note_id, sha = event
    body = payload["object_attributes"]["note"].strip()
    if body != COMMAND and not body.startswith(PROPOSAL):
        return
    route = f"merge_requests/{iid}"
    note = api.project_api("GET", f"{route}/notes/{note_id}").json()
    mr = api.project_api("GET", route).json()
    if (not writable(mr, api) or mr["sha"] != sha or note["body"].strip() != body
            or note["system"] or note["author"]["id"] != payload["user"]["id"]):
        return
    latest = decision(api, iid)
    if not latest:
        return
    approved, record = latest
    if body == COMMAND:
        if not api.developer(note["author"]["id"]):
            return
    elif note_id != approved["id"] or record["head"] != sha:
        return
    key = f"{iid}/{note_id}"
    if store.read("pending/" + key) or store.read(key + "/finished.json"):
        return
    jobs.git("fetch", "--quiet", "--no-tags", "origin", f"refs/merge-requests/{iid}/head")
    if jobs.git("rev-parse", "FETCH_HEAD").decode().strip() != sha or not approved_task(record, sha):
        return
    marker = f"<!-- sci2env-implement {key} -->"
    bot = api.me()
    old = next((n for n in api.notes(iid) if n["author"]["id"] == bot and n["body"].splitlines()[:1] == [marker]), None)
    if not old:
        old = api.project_api("POST", route + "/notes", json={"body": f"{marker}\n正在实现已批准的提案 `{sha}`。"}).json()
    job = {"key": key, "iid": iid, "note": note_id, "sha": sha, "task": record["path"], "decision": approved["id"], "approval": record,
           "branch": mr["source_branch"], "feedback": old["id"], "marker": marker, "controller": os.environ["CI_COMMIT_SHA"]}
    store.put(key + "/platform.tgz", platform_archive(job["controller"]))
    start("implement", sha, job, store, sandbox)


def completed(job, store, sandbox):
    key = job["key"] + "/" + job["phase"]
    result = store.read(key + "/complete.json")
    instance = store.read(key + "/sandbox.json")
    sid = json.loads(instance)["id"] if instance else None
    if not result and time.time() < job["expires"]:
        if not sid or sandbox.state(sid) not in {"Deleted", "Failed", "Stopped", "Terminated"}:
            return None
    if sid:
        sandbox.release(sid)
    return json.loads(result) if result else {"stage": "sandbox expired or stopped", "exit_code": 1}


def push(repo, commit, job):
    # Supply Git credentials only to the push process, never in the remote URL
    # or sandbox. The lease prevents overwriting concurrent edits.
    token = os.environ["SCI2ENV_GITLAB_TOKEN"]
    basic = base64.b64encode(f"oauth2:{token}".encode()).decode()
    url = os.environ["CI_PROJECT_URL"] + ".git"
    env = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"http.{url}.extraHeader",
               GIT_CONFIG_VALUE_0="Authorization: Basic " + basic)
    ref = "refs/heads/" + job["branch"]
    subprocess.run(["git", "-C", repo, "push", "--quiet", f"--force-with-lease={ref}:{job['sha']}",
                    url, f"{commit}:{ref}"], env=env, check=True)


def publish(job, record, report, store, api):
    sha = job["sha"]
    verified(report, job["task"])
    patch = store.read(job["key"] + "/implement/runtime.patch")
    if patch is None:
        raise ValueError("缺少已验证的写回补丁。")
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp, "clone", "--quiet", "--shared", "--bare", str(jobs.ROOT), ".")
        git(tmp, "read-tree", sha)
        if patch:
            applied = subprocess.run(["git", "-C", tmp, "apply", "--cached", "--binary", "-"], input=patch)
            if applied.returncode:
                raise ValueError("补丁无法应用到锁定的提交。")
        changed = validate_index(tmp, sha, record, report)
        commit = sha
        if changed:
            tree = git(tmp, "write-tree").decode().strip()
            commit = git(tmp, "-c", "user.name=Sci2Env", "-c", "user.email=ci@localhost", "commit-tree",
                         tree, "-p", sha, "-m", f"Implement approved proposal !{job['iid']}").decode().strip()
        fresh = api.project_api("GET", f"merge_requests/{job['iid']}").json()
        latest = decision(api, job["iid"])
        if (not writable(fresh, api) or fresh["sha"] != sha or fresh["source_branch"] != job["branch"]
                or not latest or latest[0]["id"] != job["decision"] or latest[1] != record):
            raise ValueError("实现期间 MR 或批准轮次已变化。")
        if changed and api.project_api("GET", "repository/branches/" + quote(job["branch"], safe="")).json()["protected"]:
            raise ValueError("不能向受保护的 MR 来源分支写回。")
        # If the push succeeds and the collector stops, the next run can
        # recognize our exact commit and continue directly to validation.
        job["published"] = commit
        save(store, "pending/" + job["key"], job)
        if changed:
            try:
                push(tmp, commit, job)
            except subprocess.CalledProcessError:
                # A transport failure can occur after the server accepted the push.
                remote = jobs.git("ls-remote", "origin", "refs/heads/" + job["branch"]).split()
                if remote[:1] != [commit.encode()]:
                    raise ValueError("推送未成功，请核对 bot 的分支权限和 MR 当前版本后重试。") from None
        return commit


def feedback(api, job, message):
    route = f"merge_requests/{job['iid']}/notes/{job['feedback']}"
    note = api.project_api("GET", route).json()
    if note["author"]["id"] != api.me() or note["body"].splitlines()[:1] != [job["marker"]]:
        raise ValueError("Implementation feedback no longer belongs to this run")
    body = job["marker"] + "\n" + message
    if note["body"] != body:
        api.project_api("PUT", route, json={"body": body})


def advance(job, api, store, sandbox):
    done = completed(job, store, sandbox)
    if done is None:
        return
    route = f"merge_requests/{job['iid']}"
    mr = api.project_api("GET", route).json()
    latest = decision(api, job["iid"])
    phase = job["phase"]
    if (not writable(mr, api) or mr["source_branch"] != job["branch"] or not latest
            or latest[0]["id"] != job["decision"] or latest[1] != job["approval"]
            or mr["sha"] not in {job["sha"], job.get("published")}
            or (phase == "validate" and mr["sha"] != job["published"])):
        return "MR 提交或提案裁决已更新，本轮结果已过期。"
    raw = store.read(job["key"] + "/implement/run.json")
    report = json.loads(raw) if raw else {}
    final_stage = "implemented" if phase == "implement" else "validated"
    if done["exit_code"] or done["stage"] != final_stage:
        lines = [f"{phase} 失败（{done['stage']}），受检提交 `{mr['sha']}`。"]
        if phase == "implement":
            for ticket in report.get("tickets", []):
                text = f"{ticket['audience']} · {ticket['title']}\n{ticket['question']}"
                lines.append("\n".join("> " + line for line in text.splitlines()))
        return "\n\n".join(lines)
    if phase == "validate":
        return f"已验证写回版本 `{job['published']}`。任务包检查通过，Harbor Oracle/NOP 的 reward 分别为 1 和 0。"
    # A branch push can become visible before GitLab refreshes the MR ref.
    # On restart distinguish an accepted push from an interrupted push.
    intended = job.get("published")
    if intended and intended != mr["sha"]:
        tip = jobs.git("ls-remote", "origin", "refs/heads/" + job["branch"]).split()
        if tip[:1] == [intended.encode()]:
            return None
        if tip[:1] != [job["sha"].encode()]:
            return "MR 来源分支已变化，本轮结果已过期。"
    ref = f"refs/merge-requests/{job['iid']}/head"
    jobs.git("fetch", "--quiet", "--no-tags", "origin", ref)
    if jobs.git("rev-parse", "FETCH_HEAD").decode().strip() != mr["sha"]:
        return None  # GitLab MR metadata and ref can briefly differ after pushing.
    if not approved_task(latest[1], mr["sha"]):
        return "提案批准已失效，本轮结果已过期。"
    if mr["sha"] != job.get("published"):
        try:
            commit = publish(job, latest[1], report, store, api)
        except (KeyError, ValueError) as exc:
            return f"实现结果未通过写回校验：{exc}"
        if commit != mr["sha"]:
            return None  # Wait for GitLab to expose the published revision.
    feedback(api, job, f"已写回 `{job['published']}`，正在验证该提交。")
    start("validate", job["published"], job, store, sandbox)


def collect(api, store, sandbox):
    errors = []
    for item in list(store.keys("pending/")):
        try:
            job = json.loads(store.read(item))
            message = advance(job, api, store, sandbox)
            if message:
                feedback(api, job, message)
                save(store, job["key"] + "/finished.json", {**job, "result": message})
                store.remove(item)
        except Exception as exc:
            print(f"{item}: {type(exc).__name__}", file=sys.stderr)
            errors.append(item)
    if errors:
        raise RuntimeError(f"未完成的实现请求将在下次定时作业重试：{errors}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["submit", "collect"])
    action = parser.parse_args().action
    api = GitLab()
    if action == "submit":
        payload = json.loads(Path(os.environ["TRIGGER_PAYLOAD"]).read_bytes())
        body = payload.get("object_attributes", {}).get("note", "").strip()
        if not note_event(payload, api.project) or (body != COMMAND and not body.startswith(PROPOSAL)):
            return
    store = jobs.Store(namespace=f"gitlab/{api.project}/implementations")
    sandbox = jobs.Sandbox()
    if action == "collect":
        collect(api, store, sandbox)
    else:
        submit(payload, api, store, sandbox)


if __name__ == "__main__":
    main()
