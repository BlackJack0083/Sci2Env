"""Reconcile TBS reviewer slots, native reviews and labels on one Sci2Env PR."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from pick_reviewer import candidates, least_loaded
from proposal_review import REVIEWER_POOL, WAIT_LABELS, api, items, sync_proposal_request
from slot_marker import SLOTS, cmd_set, find_markers, merge_slots

APPROVED = {slot: f"{slot} review ✅" for slot in SLOTS}
LABELS = set(APPROVED.values()) | WAIT_LABELS
CHECK = "scientific-pr-review"


def checks(repo, head, name):
    pages = api(f"repos/{repo}/commits/{head}/check-runs?check_name={quote(name, safe='')}&per_page=100",
                "--paginate", "--slurp")
    return sorted((c for page in pages for c in page["check_runs"]
                   if c["name"] == name and c["app"]["slug"] == "github-actions"),
                  key=lambda c: c["id"], reverse=True)


def reported_success(repo, head, name):
    runs = checks(repo, head, name)
    # Reports written by post_execution_checks.sh link to the validation run.
    # A PR-defined Actions job of the same name has a /job/... URL.
    run_url = re.escape(f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/")
    latest = next((run for run in runs if re.fullmatch(run_url + r"[0-9]+", run.get("details_url") or "")), None)
    return bool(latest and latest["status"] == "completed" and latest["conclusion"] == "success")


def validated(repo, head, task):
    return reported_success(repo, head, f"execution-checks ({task})")


def mechanical_checks_pass(repo, head, task):
    return validated(repo, head, task) and reported_success(repo, head, f"static-checks ({task})")


def review_time(review):
    return review.get("submitted_at") or "", review["id"]


def package_reviews(timeline, start_comments):
    """Read each reviewer's latest decision in this package review period."""
    latest = {}
    for event in timeline:
        kind = event["event"]
        if (kind in {"ready_for_review", "convert_to_draft"}
                or (kind == "commented" and event["id"] in start_comments)):
            latest.clear()
        elif kind == "reviewed":
            state = event["state"].upper()
            if state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
                login = event["user"]["login"].lower()
                if login not in latest or review_time(event) >= review_time(latest[login]):
                    latest[login] = {**event, "state": state}
        elif kind == "review_dismissed":
            for login, review in latest.items():
                if review["id"] == event["dismissed_review"]["review_id"]:
                    latest[login] = {**review, "state": "DISMISSED"}
                    break
    return latest


def verdict(slots, reviews, head):
    states = {s: reviews.get(slots[s], {}) for s in SLOTS}
    passed = {s for s in SLOTS[:2] if states[s].get("state") == "APPROVED"}
    parallel = len(passed) == 2
    if parallel and states["final"].get("state") == "APPROVED" and states["final"].get("commit_id") == head:
        if review_time(states["final"]) > max(review_time(states[s]) for s in SLOTS[:2]):
            passed.add("final")
    active = SLOTS if parallel else SLOTS[:2]
    # Once the author pushes a fix, invite the requester to confirm it. Their
    # role remains unapproved until their next decisive review.
    waiting_on_author = {s for s in active if states[s].get("state") == "CHANGES_REQUESTED"
                         and states[s].get("commit_id") == head}
    return passed, waiting_on_author


def update_check(repo, head, complete, summary):
    conclusion = "success" if complete else "action_required"
    latest = checks(repo, head, CHECK)
    if latest and latest[0]["conclusion"] == conclusion and (latest[0]["output"] or {}).get("summary") == summary:
        return
    endpoint = f"repos/{repo}/check-runs"
    payload = {"name": CHECK, "status": "completed", "conclusion": conclusion,
               "output": {"title": "科研任务包人工验收", "summary": summary}}
    if latest:
        endpoint += f"/{latest[0]['id']}"
    else:
        payload["head_sha"] = head
    subprocess.run(["gh", "api", "-X", "PATCH" if latest else "POST", endpoint, "--input", "-", "--silent"],
                   input=json.dumps(payload), text=True, check=True)


def reassign(command, slots, field, author, repo, reviews, parallel):
    """Support TBS's slot, by-user and refresh forms without changing other slots."""
    words = command.split()[1:]
    if not words:
        targets = [s for s in SLOTS[:2] if slots[s] not in reviews]
        target = ""
    elif len(words) == 1 and words[0].startswith("@"):
        targets = [s for s in SLOTS if slots[s] == words[0][1:].lower()]
        if not targets:
            raise ValueError("This reviewer does not hold a slot")
        target = ""
    else:
        if words[0] not in SLOTS or len(words) > 2 or (len(words) == 2 and not words[1].startswith("@")):
            raise ValueError("Use /reassign [domain|technical|final] [@login], or /reassign @login")
        targets = [words[0]]
        target = words[1][1:].lower() if len(words) == 2 else ""
    for slot in targets:
        if slot == "final" and not parallel:
            raise ValueError("Final assignment requires both parallel approvals")
        pool = candidates(REVIEWER_POOL, slot, field, [author, *slots.values()])
        if target and target not in pool:
            raise ValueError("Replacement is not eligible for this slot")
        replacement = target or least_loaded(repo, pool)
        if not replacement:
            raise ValueError(f"No eligible replacement for {slot}")
        slots[slot] = replacement


def review_state(repo, number, branch, command="", expected_head=None):
    """Calculate the labels, outstanding requests and acceptance check for this revision."""
    endpoint = f"repos/{repo}/pulls/{number}"
    pr = api(endpoint)
    head = pr["head"]["sha"]
    if pr["state"] != "open" or pr["base"]["ref"] != branch or (expected_head and head != expected_head):
        return {}
    proposal = sync_proposal_request(f"repos/{repo}", number, pr)
    current = {label["name"] for label in pr["labels"]} & LABELS
    if proposal.get("state") != "approved":
        current -= WAIT_LABELS  # Proposal review still owns the PR waiting labels.
    markers = find_markers(repo, number)
    slots = merge_slots(markers)
    author = pr["user"]["login"].lower()
    reviewing = False
    changes_requested = False
    passed = set()
    waiting_on_author = set()
    pending = []
    ready = proposal.get("state") == "approved" and not pr["draft"]
    reviews = {}
    if ready and markers:
        # The proposal and the package share a PR. Earlier native reviews belong
        # to the previous round, even when the same person later holds a slot.
        start_comments = {proposal.get("source_comment"), markers[0][0]}
        reviews = package_reviews(items(f"repos/{repo}/issues/{number}/timeline"), start_comments)
        passed, waiting_on_author = verdict(slots, reviews, head)
    if not ready or not mechanical_checks_pass(repo, head, proposal["path"]):
        if not markers and not current:
            return {}
        passed.discard("final")  # Acceptance always requires green checks on the current head.
        summary = "等待有效的提案批准、Ready 状态和本提交的任务包验证。" if markers or current - WAIT_LABELS else ""
    elif not markers:
        if command:
            raise ValueError("Reviewers have not yet been assigned")
        summary = "等待为本提交分派领域和技术评审人。"
        current &= WAIT_LABELS  # Retire the proposal wait before first package assignment.
    else:
        previous = slots.copy()
        if command:
            parallel = passed >= set(SLOTS[:2])
            reassign(command, slots, proposal["path"].split("/")[2], author, repo, reviews, parallel)
            passed, waiting_on_author = verdict(slots, reviews, head)

        # Reading a long timeline or selecting a replacement can span a push.
        latest = api(endpoint)
        if latest["state"] != "open" or latest["draft"] or latest["head"]["sha"] != head or latest["base"]["ref"] != branch:
            return {}
        requested = {r["login"].lower() for r in latest["requested_reviewers"]}
        if slots != previous:
            removed = (set(previous.values()) - set(slots.values())) & requested
            if removed:
                api(f"{endpoint}/requested_reviewers", "-X", "DELETE",
                    *[v for login in sorted(removed) for v in ("-f", f"reviewers[]={login}")])
            cmd_set(SimpleNamespace(repo=repo, pr=number, **slots))
        reviewing = True
        changes_requested = bool(waiting_on_author)
        parallel = passed >= set(SLOTS[:2])
        for slot in SLOTS if parallel else SLOTS[:2]:
            login = slots[slot]
            if login and slot not in passed and login not in requested and slot not in waiting_on_author:
                pending.append(login)
        summary = " · ".join(f"{s}: {slots[s] or '待配置'} {'✅' if s in passed else ''}".strip() for s in SLOTS)
    return {"head": head, "draft": pr["draft"], "author": author, "slots": slots,
            "labels": sorted(current), "passed": sorted(passed), "reviewing": reviewing,
            "changes_requested": changes_requested, "pending": pending,
            "complete": "final" in passed, "summary": summary}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("--head", help="Only return state for this revision")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    body = os.environ.get("REASSIGN", "").strip()
    authorized = True
    if body:
        access = api(f"repos/{repo}/collaborators/{os.environ['ACTOR']}/permission")
        authorized = body.split()[0] == "/reassign" and access["permission"] in {"admin", "maintain", "write"}
    state = review_state(repo, args.pr, os.environ["DEFAULT_BRANCH"], body, args.head) if authorized else {}
    args.output.write_text(json.dumps(state, ensure_ascii=False))
