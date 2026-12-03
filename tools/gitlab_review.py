# /// script
# requires-python = ">=3.10"
# dependencies = ["boto3>=1.38,<2", "requests>=2.32,<3", "tomli>=2; python_version<'3.11'"]
# ///
"""Connect GitLab MR notes and scheduled pipelines to the Lab Harbor worker."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

import requests

import sandbox_jobs as jobs

PROPOSAL = "<!-- sci2env-proposal "
DECISIONS = {"registered", "submitted", "model-revision-requested", "approved", "declined", "revision-requested"}
SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"


class GitLab:
    def __init__(self):
        self.base = os.environ["CI_API_V4_URL"].rstrip("/")
        self.project = int(os.environ["CI_PROJECT_ID"])
        self.branch = os.getenv("SCI2ENV_GITLAB_REVIEW_REF") or os.environ["CI_DEFAULT_BRANCH"]
        self.http = requests.Session()
        self.http.headers["PRIVATE-TOKEN"] = os.environ["SCI2ENV_GITLAB_TOKEN"]

    def project_api(self, method, path, **kwargs):
        response = self.http.request(method, f"{self.base}/projects/{self.project}/{path}", timeout=30, **kwargs)
        response.raise_for_status()
        return response

    def notes(self, iid):
        page = 1
        while page:
            response = self.project_api("GET", f"merge_requests/{iid}/notes", params={
                "page": page, "per_page": 100, "order_by": "created_at", "sort": "desc"})
            yield from response.json()
            page = response.headers.get("X-Next-Page")

    def developer(self, user_id):
        try:
            member = self.project_api("GET", f"members/all/{user_id}").json()
        except requests.HTTPError as exc:
            if exc.response.status_code == 404:
                return False
            raise
        return member.get("state", "active") == "active" and member["access_level"] >= 30

    def me(self):
        r = self.http.get(self.base + "/user", timeout=30)
        r.raise_for_status()
        return r.json()["id"]


def note_event(payload, project):
    attr = payload.get("object_attributes", {})
    if (payload.get("object_kind") != "note" or payload.get("project", {}).get("id") != project
            or attr.get("noteable_type") != "MergeRequest" or attr.get("system")
            or attr.get("action", "create") != "create"):
        return None
    mr = payload["merge_request"]
    return int(mr["iid"]), int(attr["id"]), mr["last_commit"]["id"]


def review_event(payload, project):
    if payload.get("object_attributes", {}).get("note", "").strip() == "/review":
        return note_event(payload, project)


def approval_note(notes, proposal_bot):
    """Match the latest trusted proposal round, including a superseding revision."""
    for note in notes:
        line = note["body"].partition("\n")[0]
        if note["author"]["id"] == proposal_bot and line.startswith(PROPOSAL) and line.endswith(" -->"):
            record = json.loads(line[len(PROPOSAL):-4])
            if record["state"] in DECISIONS:
                return (note, record) if record["state"] == "approved" else None
    return None


def approval(notes, proposal_bot):
    latest = approval_note(notes, proposal_bot)
    return latest[1] if latest else None


def approved_task(record, sha):
    if not record:
        return None
    task = record["path"]
    old = record["head"]
    if not re.fullmatch(f"tasks/{SLUG}/{SLUG}/{SLUG}", task) or not re.fullmatch("[0-9a-f]{40}", old):
        return None
    if old != sha:
        try:
            jobs.git("merge-base", "--is-ancestor", old, sha)
        except subprocess.CalledProcessError:
            return None
        paths = jobs.git("diff", "--no-renames", "--name-only", "-z", old, sha).decode().split("\0")
        images = set(record.get("image_paths", []))
        for path in paths:
            if path in images or (path.startswith(task + "/") and path.lower().endswith(".md")):
                return None
            if "image_paths" not in record and path.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
                return None
    return task


def marker(request):
    return f"<!-- sci2env-gitlab-review request={request} -->"


def submit_event(payload, api, store, sandbox):
    event = review_event(payload, api.project)
    if not event:
        print("Skipped: not a new MR /review command")
        return
    iid, request, sha = event
    route = f"merge_requests/{iid}"
    mr = api.project_api("GET", route).json()
    note = api.project_api("GET", f"{route}/notes/{request}").json()
    if (mr["state"] != "opened" or mr["target_branch"] != api.branch or mr["sha"] != sha
            or note["body"].strip() != "/review" or note["system"]
            or note["author"]["id"] != payload["user"]["id"] or not api.developer(note["author"]["id"])):
        print("Skipped: MR revision, command or author is no longer eligible")
        return
    if store.read(f"{iid}/{request}/request.json"):
        print("Already submitted")
        return
    bot = api.me()
    notes = list(api.notes(iid))
    record = approval(notes, int(os.getenv("SCI2ENV_PROPOSAL_BOT_ID", bot)))
    if not record:
        print("Skipped: no human proposal approval")
        return
    head_ref = f"refs/merge-requests/{iid}/head"
    jobs.git("fetch", "--quiet", "--no-tags", "origin", head_ref)
    task = approved_task(record, sha)
    if not task:
        print("Skipped: no applicable human proposal approval")
        return
    # A retry after posting the placeholder must reuse the same bot note.
    header = marker(request)
    placeholder = next((n for n in notes if n["author"]["id"] == bot and
                        n["body"].partition("\n")[0] == header), None)
    if not placeholder:
        placeholder = api.project_api("POST", f"{route}/notes", json={
            "body": f"{header}\nH 沙盒评审已排队。受检提交 `{sha}`。"}).json()
    key = f"{iid}/{request}"
    store.put("pending/" + key, json.dumps({"note": placeholder["id"], "sha": sha}).encode())
    args = argparse.Namespace(pr=iid, request=request, sha=sha, task=task, bootstrap=False)
    jobs.submit(args, store, sandbox, head_ref=head_ref)


def collect_pending(api, store, sandbox):
    # One temporarily unavailable MR must not prevent collection of the others.
    failed = []
    for item in list(store.keys("pending/")):
        try:
            collect_one(item, api, store, sandbox)
        except (requests.RequestException, ValueError) as exc:
            print(f"{item}: {type(exc).__name__}")
            failed.append(item)
    if failed:
        raise RuntimeError(f"Could not publish {len(failed)} review(s); will retry next schedule")


def collect_one(item, api, store, sandbox):
    key = item.removeprefix("pending/")
    iid, request = map(int, key.split("/"))
    receipt = json.loads(store.read(item))
    if store.read(key + "/request.json"):
        result = jobs.collect(key, store, sandbox)
        if result["status"] == "pending":
            return
    else:
        result = {"status": "error", "feedback": "提交未完成，请重发 /review。"}
    route = f"merge_requests/{iid}"
    mr = api.project_api("GET", route).json()
    latest = max((int(k.split("/")[1]) for k in store.requests(f"{iid}/")), default=request)
    header = marker(request)
    if mr["state"] != "opened" or mr["sha"] != receipt["sha"] or request < latest:
        body = f"{header}\n本轮评审已结束，结果已归档。受检提交 `{receipt['sha']}`，此轮已过期。"
    elif "run_id" in result:
        body = header + "\n" + jobs.comment_body(result).partition("\n")[2]
    else:
        body = header + "\n" + result["feedback"]
    url = f"{route}/notes/{int(receipt['note'])}"
    old = api.project_api("GET", url).json()
    if old["body"].partition("\n")[0] != header or old["author"]["id"] != api.me():
        raise ValueError("Feedback note does not match this request and bot")
    if old["body"] != body:
        api.project_api("PUT", url, json={"body": body})
    store.remove(item)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["submit", "collect"])
    action = parser.parse_args().action
    api = GitLab()
    if action == "submit":
        payload = json.loads(Path(os.environ["TRIGGER_PAYLOAD"]).read_text())
        if not review_event(payload, api.project):
            return
    store = jobs.Store(namespace=f"gitlab/{api.project}/reviews")
    sandbox = jobs.Sandbox()
    if action == "submit":
        submit_event(payload, api, store, sandbox)
    else:
        collect_pending(api, store, sandbox)


if __name__ == "__main__":
    main()
