"""Reconcile TBS reviewer slots, native reviews and labels on one Sci2Env PR."""

import argparse
import json
import os
import re
import subprocess
from types import SimpleNamespace
from urllib.parse import quote

from pick_reviewer import candidates, least_loaded
from proposal_review import REVIEWER_POOL, api, items, sync_proposal_request
from task_reviewers import lookup
from slot_marker import SLOTS, cmd_set, find_markers, merge_slots

APPROVED = {slot: f"{slot} review ✅" for slot in SLOTS}
WAIT_AUTHOR = "waiting on author"
WAIT_REVIEWER = "waiting on reviewer"
LABELS = {*APPROVED.values(), WAIT_AUTHOR, WAIT_REVIEWER}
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


def package_reviews(timeline, head):
    """Read native decisions from the current Ready period of this PR."""
    latest = {}
    for event in timeline:
        kind = event["event"]
        if kind in {"ready_for_review", "convert_to_draft"}:
            latest.clear()
        elif kind == "reviewed" and event.get("commit_id") == head:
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


def verdict(slots, reviews):
    states = {s: reviews.get(slots[s], {}) for s in SLOTS}
    passed = {s for s in SLOTS[:2] if states[s].get("state") == "APPROVED"}
    parallel = len(passed) == 2
    if parallel and states["final"].get("state") == "APPROVED":
        if review_time(states["final"]) > max(review_time(states[s]) for s in SLOTS[:2]):
            passed.add("final")
    labels = {APPROVED[s] for s in passed}
    active = SLOTS if parallel else SLOTS[:2]
    if any(states[s].get("state") == "CHANGES_REQUESTED" for s in active):
        labels.add(WAIT_AUTHOR)
    elif "final" not in passed:
        labels.add(WAIT_REVIEWER)
    return passed, labels


def update_labels(repo, number, current, wanted):
    issue = f"repos/{repo}/issues/{number}"
    for label in sorted((current & LABELS) - wanted):
        subprocess.run(["gh", "api", "-X", "DELETE", f"{issue}/labels/{quote(label, safe='')}"], check=True)
    missing = wanted - current
    if missing:
        known = {i["name"] for i in items(f"repos/{repo}/labels")}
        for label in sorted(missing - known):
            subprocess.run(["gh", "label", "create", label, "--repo", repo, "--force", "--color",
                            "1a7f37" if label in APPROVED.values() else "dbab09"], check=True)
        api(f"{issue}/labels", *[a for label in sorted(missing) for a in ("-f", f"labels[]={label}")])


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


def assign_initial(repo, number, branch, head):
    """Fill the parallel slots after the automated checks pass, preserving existing picks."""
    endpoint = f"repos/{repo}/pulls/{number}"
    pr = api(endpoint)
    if pr["state"] != "open" or pr["draft"] or pr["base"]["ref"] != branch or pr["head"]["sha"] != head:
        return {}
    proposal = sync_proposal_request(f"repos/{repo}", number, pr)
    if proposal.get("state") != "approved" or not mechanical_checks_pass(repo, head, proposal["path"]):
        return {}
    slots = merge_slots(find_markers(repo, number))
    previous = slots.copy()
    field = proposal["path"].split("/")[2]
    author = pr["user"]["login"].lower()
    original = {}
    if not any(slots.values()) and any(label["name"] == "task fix" for label in pr["labels"]):
        original = lookup(repo, proposal["path"], REVIEWER_POOL)["slots"]
    for slot in SLOTS[:2]:
        if not slots[slot]:
            pool = candidates(REVIEWER_POOL, slot, field, [author, *slots.values()])
            returning = (original.get(slot) or "").lower()
            slots[slot] = returning if returning and returning in pool else least_loaded(repo, pool)
    if slots != previous:
        pr = api(endpoint)
        if pr["state"] != "open" or pr["draft"] or pr["head"]["sha"] != head:
            return {}
        cmd_set(SimpleNamespace(repo=repo, pr=number, **slots))
        api(f"{endpoint}/requested_reviewers", *[f"reviewers[]={slots[s]}" for s in SLOTS[:2] if slots[s] != previous[s]])
    return slots


def reconcile(repo, number, branch, command=""):
    endpoint = f"repos/{repo}/pulls/{number}"
    pr = api(endpoint)
    if pr["state"] != "open" or pr["base"]["ref"] != branch:
        return
    # A submitted native review may clear the proposal invitation while its
    # /approve, /revise or /decline is still outstanding. On hand-off this
    # also retires any proposal invitation before requesting the package slots.
    proposal = sync_proposal_request(f"repos/{repo}", number, pr)
    head = pr["head"]["sha"]
    labels = {label["name"] for label in pr["labels"]}
    markers = find_markers(repo, number)
    active = proposal.get("state") == "approved" and not pr["draft"]
    if not active or not mechanical_checks_pass(repo, head, proposal["path"]):
        if markers or labels & LABELS:
            update_labels(repo, number, labels, set())
            update_check(repo, head, False, "等待有效的提案批准、Ready 状态和本提交的任务包验证。")
        return

    slots = merge_slots(markers)
    previous = slots.copy()
    field = proposal["path"].split("/")[2]
    author = pr["user"]["login"].lower()
    reviews = package_reviews(items(f"repos/{repo}/issues/{number}/timeline"), head)
    if command:
        if not markers:
            raise ValueError("Reviewers have not yet been assigned")
        reassign(command, slots, field, author, repo, reviews, len(verdict(slots, reviews)[0] & set(SLOTS[:2])) == 2)
    if not markers:
        update_check(repo, head, False, "等待为本提交分派领域和技术评审人。")
        return
    if not slots["final"] and verdict(slots, reviews)[0] >= set(SLOTS[:2]):
        pool = candidates(REVIEWER_POOL, "final", field, [author, *slots.values()])
        slots["final"] = least_loaded(repo, pool)
    pr = api(endpoint)
    if pr["head"]["sha"] != head or pr["draft"]:
        return
    passed, wanted = verdict(slots, reviews)
    summary = " · ".join(f"{s}: {slots[s] or '待配置'} {'✅' if s in passed else ''}".strip() for s in SLOTS)
    if "final" not in passed:
        update_check(repo, head, False, summary)
    if slots != previous:
        cmd_set(SimpleNamespace(repo=repo, pr=number, **slots))
    requested = {r["login"].lower() for r in pr["requested_reviewers"]}
    removed = (set(previous.values()) - set(slots.values())) & requested
    if removed:
        api(f"{endpoint}/requested_reviewers", "-X", "DELETE",
            *[v for login in sorted(removed) for v in ("-f", f"reviewers[]={login}")])
    pending = []
    for slot in SLOTS:
        if slot == "final" and not all(s in passed for s in SLOTS[:2]):
            continue
        login = slots[slot]
        if (login and slot not in passed and login not in requested
                and reviews.get(login, {}).get("state") != "CHANGES_REQUESTED"):
            pending.extend(["-f", f"reviewers[]={login}"])
    if pending:
        api(f"{endpoint}/requested_reviewers", *pending)
    update_labels(repo, number, labels, wanted)
    if "final" in passed:
        update_check(repo, head, True, summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("--assign-initial", metavar="HEAD")
    args = parser.parse_args()
    if args.assign_initial:
        slots = assign_initial(os.environ["GITHUB_REPOSITORY"], args.pr, os.environ["DEFAULT_BRANCH"], args.assign_initial)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for role in SLOTS[:2]:
                print(f"{role}={slots.get(role, '')}", file=output)
            print(f"assigned={'true' if any(slots.values()) else 'false'}", file=output)
        raise SystemExit(0)
    body = os.environ.get("REASSIGN", "").strip()
    if body:
        if body.split()[0] != "/reassign":
            raise SystemExit(0)
        access = api(f"repos/{os.environ['GITHUB_REPOSITORY']}/collaborators/{os.environ['ACTOR']}/permission")
        if access["permission"] not in {"admin", "maintain", "write"}:
            raise SystemExit(0)
    reconcile(os.environ["GITHUB_REPOSITORY"], args.pr, os.environ["DEFAULT_BRANCH"], body)
