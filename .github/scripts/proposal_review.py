"""Review an existing PR and publish its versioned decisions."""

import argparse
import base64
from html import escape
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote

import yaml

from pick_reviewer import candidates as role_candidates, least_loaded

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ci_checks"))
from rubric_review import MAX_IMAGES, MAX_IMAGE_BYTES, judge_identity, proposal_image_urls, remote_image, review_model

SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
TASK_FILE = re.compile(rf"(tasks/{SLUG}/{SLUG}/{SLUG})/(.+)")


REVIEWER_POOL = yaml.safe_load((Path(__file__).resolve().parents[1] / "reviewer-pool.yml").read_text())
MARKER = "<!-- sci2env-proposal "
VERDICTS = {"/proposal-approve": "approved", "/proposal-revise": "revision-requested", "/proposal-decline": "declined"}
WAIT_AUTHOR = "waiting on author"
WAIT_REVIEWER = "waiting on reviewer"
WAIT_LABELS = {WAIT_AUTHOR, WAIT_REVIEWER}
HUMAN_REVIEW_GRADES = {"Strong Accept", "Accept", "Uncertain"}
VERDICT_LABELS = {"approved": "proposal-approved ✅", "declined": "proposal-declined ❌"}


def api(endpoint, *args):
    raw = subprocess.check_output(["gh", "api", endpoint, *args])
    return json.loads(raw)


def items(endpoint):
    pages = api(endpoint + "?per_page=100", "--paginate", "--slurp")
    return [item for page in pages for item in page]


def proposal_record(comment):
    line = comment["body"].partition("\n")[0]
    if (comment["user"]["login"] == "github-actions[bot]"
            and line.startswith(MARKER) and line.endswith(" -->")):
        record = json.loads(line[len(MARKER):-4])
        # Older feedback comments kept the grade in the rendered heading only.
        if record["state"] == "feedback" and "grade" not in record:
            match = re.search(r"^`[0-9a-f]{40}` · \*\*([^*\n]+)\*\*$", comment["body"], re.M)
            if match:
                record["grade"] = match[1]
        return record
    return None


def records(comments):
    for comment in comments:
        if record := proposal_record(comment):
            yield {**record, "posted_at": comment["created_at"]}


def comment_body(message, record=None):
    """Render the public comment and preserve the machine-readable version marker."""
    headings = {"feedback": "提案科学评审意见",
                "model-revision-requested": "提案初审需要返修",
                "feedback-error": "暂时无法完成审核", "submitted": "提案人工评审"}
    if record and record["state"] in headings:
        message = f"### {headings[record['state']]}\n\n{message}"
    if record is not None:
        message = f"{MARKER}{json.dumps(record)} -->\n{message}"
    return message


def post(endpoint, message, record=None):
    api(endpoint, "-f", "body=" + comment_body(message, record))


def reviewer_pool(task, author):
    """Return eligible domain reviewers, falling back to the domain backup pool."""
    field = task.split("/")[2]
    legacy_fields = json.loads(os.environ.get("SCI2ENV_REVIEWERS_BY_FIELD") or "{}")
    legacy_names = os.environ.get("SCI2ENV_REVIEWERS", "").replace(",", " ").split()
    if legacy_fields or legacy_names:
        pools = {key.casefold(): value for key, value in legacy_fields.items()}
        names = pools.get(field, pools.get("*", [])) if pools else legacy_names
        return sorted({name.lower() for name in names} - {author})
    return role_candidates(REVIEWER_POOL, "domain", field, [author])


def decision_ref(record):
    number = record.get("round", 1)
    return record["head"] if number == 1 else f"{record['head']} r{number}"


def decide(endpoint, event, record, path, author, eligible):
    lines = event["comment"]["body"].strip().splitlines()
    command, *args = lines[0].split()
    legacy = command in {"/approve", "/revise", "/decline"}
    if legacy:
        command = "/proposal-" + command[1:]
    if command not in VERDICTS:
        return
    actor = event["comment"]["user"]["login"].lower()
    if record.get("state") != "submitted" or actor != record["reviewer"] or actor == author or actor not in eligible:
        return post(endpoint, "当前没有分配给你的待审提案。")
    if legacy and record.get("scoped_commands"):
        return post(endpoint, f"请在 Conversation 新发一条评论，首行复制 `{command} {decision_ref(record)}`，下一行写明理由。")
    if args != decision_ref(record).split() or record["path"] != path:
        return post(endpoint, "版本不匹配，请使用有效的送审记录。提案已修改时，请使用新版本的自动送审记录。")
    if not "\n".join(lines[1:]).strip():
        return post(endpoint, "请在命令下一行写明人工评审理由。")
    result = {**record, "state": VERDICTS[command], "source_comment": event["comment"]["id"]}
    message = f"提案 `{record['path']}`（`{record['head']}`）的裁决为 **{result['state']}**。"
    if command == "/proposal-revise":
        message += f" @{author} 请按评审人在命令下方写明的理由修改提案 Markdown，并推送到本 PR。"
    post(endpoint, message, result)
    return result["state"]


def proposal_materials(repo, head, task, snapshot):
    """Resolve task documents and their embedded images against one immutable commit."""
    root = api(f"{repo}/git/commits/{head}")["tree"]["sha"]
    trees = {}

    def entry_at(path):
        entry = {"type": "tree", "sha": root}
        for part in path.split("/"):
            if not entry or entry["type"] != "tree":
                return None
            sha = entry["sha"]
            if sha not in trees:
                tree = api(f"{repo}/git/trees/{sha}")
                if tree.get("truncated"):
                    raise ValueError("GitHub returned an incomplete tree")
                trees[sha] = {item["path"]: item for item in tree["tree"]}
            entry = trees[sha].get(part)
        return entry

    task_tree = entry_at(task)
    if not task_tree or task_tree["type"] != "tree":
        return None, []
    listing = api(f"{repo}/git/trees/{task_tree['sha']}?recursive=1")
    if listing["truncated"]:
        raise ValueError("GitHub returned an incomplete proposal tree")
    files = {task + "/" + e["path"]: e for e in listing["tree"] if e["mode"] in {"100644", "100755"}}
    docs = {}
    for name, entry in files.items():
        if name.lower().endswith(".md"):
            blob = api(f"{repo}/git/blobs/{entry['sha']}")
            docs[name[len(task) + 1:]] = base64.b64decode(blob["content"]).decode("utf-8-sig")
    instruction = docs.pop("instruction.md", "").strip()
    if not instruction:
        return None, []
    documents = {"instruction.md": instruction, **dict(sorted(docs.items()))}
    target = snapshot / task
    for name, body in documents.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    # Stage only regular local figures from the same Git tree. The reviewer discovers
    # its own inputs from Markdown; remote attachments are fetched only at review time.
    urls = proposal_image_urls(documents, task)
    for path in urls[:MAX_IMAGES]:
        if remote_image(path):
            continue
        entry = files.get(path) if path.startswith(task + "/") else entry_at(path)
        if not entry or entry.get("mode") not in {"100644", "100755"}:
            continue
        if entry["size"] > MAX_IMAGE_BYTES:
            print(f"Skipping oversized proposal image {path!r}", file=sys.stderr)
            continue
        output = snapshot / path
        if not output.exists():
            blob = api(f"{repo}/git/blobs/{entry['sha']}")
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(base64.b64decode(blob["content"]))
    return target, sorted(path for path in urls if not remote_image(path))


def same_materials(repo, record, head, task):
    """Reuse the review while the task Markdown is unchanged."""
    if record.get("path") != task:
        return False
    if record["head"] == head:
        return True
    try:
        comparison = api(f"{repo}/compare/{record['head']}...{head}?per_page=1")
    except subprocess.CalledProcessError:
        # A force-push can make the old commit unavailable. Require a fresh review.
        return False
    files = comparison["files"]
    # GitHub returns at most 300 paths. A partial diff cannot establish equivalence.
    if comparison["status"] != "ahead" or len(files) >= 300:
        return False
    image_paths = set(record.get("image_paths", ()))
    prefix = task + "/"
    for change in files:
        for name in (change["filename"], change.get("previous_filename", "")):
            if name in image_paths or (name.startswith(prefix) and name.lower().endswith(".md")):
                return False
            # Pre-image rounds did not record their dependencies. Recheck on an image change.
            if "image_paths" not in record and name.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
                return False
    return True


def active_pr(event, repo, number, head):
    """Return the PR while it is open for proposals at the selected revision."""
    pr = api(f"{repo}/pulls/{number}")
    if (pr["state"] == "open" and pr["head"]["sha"] == head
            and pr["base"]["ref"] == event["repository"]["default_branch"]):
        return pr
    return None


def read_round(repo, number):
    """Find the task and history since its most recent registration."""
    changes = items(f"{repo}/pulls/{number}/files")
    tasks = {match[1] for f in changes if (match := TASK_FILE.fullmatch(f["filename"]))}
    if len(tasks) != 1:
        return None, [], [], "每条提案 PR 请提交一个任务的材料。" if tasks else ""
    log = list(records(items(f"{repo}/issues/{number}/comments")))
    start = next((i for i in reversed(range(len(log))) if log[i]["state"] == "registered"), len(log))
    return tasks.pop(), log, log[start:], ""


def latest_review(cycle):
    return next((r for r in reversed(cycle) if r["state"] in {"submitted", *VERDICTS.values()}), {})


def prepare(event, repo, number, head):
    """Decide whether this PR revision needs a model call or only a reviewer request."""
    pr = active_pr(event, repo, number, head)
    if not pr:
        return {}
    if "pull_request" in event and (event.get("action") not in {"opened", "reopened", "converted_to_draft", "ready_for_review", "synchronize"}
                                    or event["pull_request"]["head"]["sha"] != head):
        return {}
    task, log, cycle, message = read_round(repo, number)
    if not task:
        return {"message": message} if message else {}
    revision = {"head": head, "path": task, "judge": judge_identity()}
    registered = cycle[0] if cycle else {}
    fresh = registered.get("judge") != revision["judge"] or not same_materials(repo, registered, head, task)
    if fresh:
        cycle = []
    elif "image_paths" in registered:
        revision["image_paths"] = registered["image_paths"]
    seen = {r["state"] for r in cycle}
    latest = latest_review(cycle)
    grade = next((r.get("grade") for r in reversed(cycle) if r["state"] == "feedback"), None)
    # A negative result could already have a pending assignment under the old policy.
    # Keep completed human decisions and retire the obsolete request on the next review.
    legacy_negative = grade in {"Reject", "Strong Reject"}
    if "model-revision-requested" in seen or (latest and not (latest["state"] == "submitted" and legacy_negative)):
        return {}
    previous = next((r["reviewer"] for r in reversed(log) if r["state"] == "submitted"), None)
    round_number = 1 + sum(r["state"] == "submitted" and r.get("head") == head for r in log)
    plan = {"revision": revision, "register": fresh, "seen": sorted(seen),
            "previous": previous, "round": round_number, "author": pr["user"]["login"].lower()}
    plan["grade"] = grade
    if not legacy_negative and grade not in HUMAN_REVIEW_GRADES:
        model = review_model()
        allowed = event["repository"]["private"] or pr["author_association"] in {"MEMBER", "OWNER", "COLLABORATOR"}
        plan["action"] = "review" if allowed and model["endpoint"] and model["model"] else "pending-model"
    return plan


def format_feedback(result, revision, repo, branch):
    """Render the TBS recommendation summary above the two independent rubric reports."""
    grade = result["decision"]
    badge = {"Strong Accept": "🟢", "Accept": "🟢", "Uncertain": "🟡",
             "Reject": "🔴", "Strong Reject": "🔴"}[grade]
    missing = "未能判定" if result.get("author_fit_review") else "未提供作者信息"
    fit = {"Direct": "🟢 Direct", "Adjacent": "🟡 Adjacent", "Unrelated": "🔴 Unrelated"}
    coi = {"None": "未披露利益冲突", "Disclosed": "ℹ️ 已披露利益冲突"}

    def reason(key):
        value = result.get(key)
        return " — " + escape(value).replace("@", "@\u200b") if value and value.lower() != "none" else ""

    details = [result["review"]]
    if result.get("author_fit_review"):
        details.append(result["author_fit_review"])
    # Preserve the rubric's Markdown headings. Model output must not close the
    # surrounding details block or mention additional GitHub users.
    full = "\n\n".join(escape(report).replace("@", "@\u200b") for report in details)
    server = os.getenv("GITHUB_SERVER_URL", "https://github.com")
    rubric = f"{server}/{repo.removeprefix('repos/')}/blob/{branch}/rubrics/task-proposal.md"
    return (f"**模型建议**　{badge} **{grade}**{reason('decision_reason')}\n\n"
            f"**作者与任务的匹配度**　{fit.get(result.get('author_fit'), missing)}{reason('author_fit_reason')}\n\n"
            f"**利益冲突披露**　{coi.get(result.get('coi'), missing)}{reason('coi_reason')}\n\n"
            f"<details>\n<summary>完整评审</summary>\n\n{full}\n\n</details>\n\n"
            f"模型 `{revision['judge']['model']}` · 提案版本 `{revision['head'][:12]}` · [评审标准]({rubric})")


def review_report(event, repo, number, head, plan, result):
    """Register the round and prepare a comment for a new result, or reuse its saved grade."""
    if not plan or not active_pr(event, repo, number, head):
        return
    endpoint = f"{repo}/issues/{number}/comments"
    if "message" in plan:
        return post(endpoint, plan["message"])
    revision = plan["revision"]
    task, judge = revision["path"], revision["judge"]
    if plan["register"]:
        post(endpoint, f"已登记专家材料 `{task}/`，提交 `{head}`。"
             f"审核标准 `{judge['rubric_sha256'][:12]}`，模型 `{judge['model'] or '未配置'}`。",
             {**revision, "state": "registered"})
    if plan.get("action") == "missing-instruction":
        return post(endpoint, "请在任务目录提交非空的 instruction.md。")
    if plan.get("action") == "pending-model":
        if "pending-model" not in plan["seen"]:
            post(endpoint, "模型未获授权或配置不全，请维护者检查后重跑。", {**revision, "state": "pending-model"})
        return
    if plan.get("action") != "review":
        return plan["grade"], None
    if result is None:
        if "feedback-error" not in plan["seen"]:
            message = f"`{head}` 的文本评审未完成。维护者可在 Actions → Proposal review 中重试本 PR。"
            if run_id := os.getenv("GITHUB_RUN_ID"):
                server = os.getenv("GITHUB_SERVER_URL", "https://github.com")
                message += f" [本次运行日志]({server}/{repo.removeprefix('repos/')}/actions/runs/{run_id})"
            post(endpoint, message, {**revision, "state": "feedback-error"})
        return
    grade = result["decision"]
    body = format_feedback(result, revision, repo, event["repository"]["default_branch"])
    return grade, comment_body(body, {**revision, "state": "feedback", "grade": grade})


def assignment_comment(repo, plan):
    """Pick a reviewer and prepare the versioned assignment before issuing the request."""
    revision = plan["revision"]
    task, head = revision["path"], revision["head"]
    candidates = reviewer_pool(task, plan["author"])
    if not candidates:
        if "reviewer-unavailable" in plan["seen"]:
            return None
        return comment_body("当前科学领域缺少独立评审人。请维护者补充名单后重跑此工作流。",
                            {**revision, "state": "reviewer-unavailable"})
    previous = plan["previous"]
    reviewer = previous if previous in candidates else least_loaded(repo.removeprefix("repos/"), candidates)
    submitted = {**revision, "state": "submitted", "reviewer": reviewer, "round": plan["round"],
                 "native_request": "open", "scoped_commands": True}
    ref = decision_ref(submitted)
    return comment_body(
        f"请 `{reviewer}` 审核提案 `{task}`。需要返修时，直接在 **Review changes → Request changes** "
        "填写意见并提交即可。也可以在 **Conversation** 新发一条评论，首行复制命令，下一行写明理由。\n\n"
        f"| 提案裁决 | 本轮命令 |\n| --- | --- |\n"
        f"| 通过提案 | `/proposal-approve {ref}` |\n"
        f"| 请作者修改后重审 | `/proposal-revise {ref}` |\n"
        f"| 拒绝提案并关闭 PR | `/proposal-decline {ref}` |\n\n"
        "通过提案请使用表中的批准命令。", submitted)


def record_decision(event, repo, number, head):
    """Validate the assigned human reviewer's command against the active proposal round."""
    pr = active_pr(event, repo, number, head)
    if not pr:
        return
    task, log, cycle, message = read_round(repo, number)
    endpoint = f"{repo}/issues/{number}/comments"
    if not task:
        if message:
            post(endpoint, message)
        return
    if any(r.get("source_comment") == event["comment"]["id"] for r in log):
        return
    registered = cycle[0] if cycle else {}
    if registered.get("judge") != judge_identity() or not same_materials(repo, registered, head, task):
        return post(endpoint, "提案正文或评审配置已变更，请等待新一轮评审。")
    author = pr["user"]["login"].lower()
    if any(r["state"] == "model-revision-requested" or
           (r["state"] == "feedback" and r.get("grade") in {"Reject", "Strong Reject"}) for r in cycle):
        return post(endpoint, "本轮模型初审要求返修，请更新提案 Markdown 后重新送审。")
    if active_pr(event, repo, number, head):
        return decide(endpoint, event, latest_review(cycle), task, author, reviewer_pool(task, author))


def native_revision(repo, number, pr, assignment):
    """Find a live change request submitted by this round's reviewer after their invitation."""
    notice, record = assignment
    author = pr["user"]["login"].lower()
    if record["reviewer"] not in reviewer_pool(record["path"], author) or record["judge"] != judge_identity():
        return
    timeline = items(f"{repo}/issues/{number}/timeline")
    start = next((i for i, event in enumerate(timeline)
                  if event["event"] == "commented" and event["id"] == notice["id"]), len(timeline))
    dismissed = set()
    for event in reversed(timeline[start + 1:]):
        if event["event"] == "review_dismissed":
            dismissed.add(event["dismissed_review"]["review_id"])
        elif (event["event"] == "reviewed" and event["state"].upper() == "CHANGES_REQUESTED"
              and event["id"] not in dismissed and event["user"]["login"].lower() == record["reviewer"]
              and same_materials(repo, record, event["commit_id"], record["path"])):
            current = api(f"{repo}/pulls/{number}")
            if (current["state"] != "open" or current["head"]["sha"] != pr["head"]["sha"]
                    or current["base"]["ref"] != pr["base"]["ref"]):
                return
            result = {**record, "state": "revision-requested", "source_review": event["id"]}
            link = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo.removeprefix('repos/')}/pull/{number}#pullrequestreview-{event['id']}"
            post(f"{repo}/issues/{number}/comments",
                 f"提案 `{decision_ref(record)}` 已登记返修。@{author} 请按[领域评审人的修改意见]({link})"
                 "更新提案材料，并推送到本 PR 重新送审。", result)
            return result


def reconcile_requests(repo, number, pr, *, read_native_revision=False):
    """Retire outdated proposal requests and identify a missing request for this round."""
    issue = f"{repo}/issues/{number}"
    endpoint = f"{repo}/pulls/{number}/requested_reviewers"
    submissions = []
    latest = None
    returned_by_model = False
    for comment in items(f"{issue}/comments"):
        record = proposal_record(comment)
        if not record:
            continue
        if record["state"] == "registered":
            returned_by_model = False
        elif record["state"] == "feedback":
            returned_by_model = record.get("grade") in {"Reject", "Strong Reject"}
        if record["state"] in {"submitted", "registered", "model-revision-requested", *VERDICTS.values()}:
            latest = record
        if record["state"] == "submitted":
            submissions.append((comment, record))

    pending = None
    if (not returned_by_model and latest and latest["state"] == "submitted"
            and same_materials(repo, latest, pr["head"]["sha"], latest["path"])):
        pending = latest
        if read_native_revision and (revision := native_revision(repo, number, pr, submissions[-1])):
            latest = revision
            pending = None
    requested = {user["login"].lower() for user in pr["requested_reviewers"]}
    wanted = pending["reviewer"] if pending else None
    for comment, record in submissions:
        login = record["reviewer"]
        if record is pending:
            state = "open"
        elif record.get("native_request") == "open":
            state = "closed"
            if login != wanted and login in requested:
                api(endpoint, "-X", "DELETE", "-f", f"reviewers[]={login}")
                requested.remove(login)
        else:
            continue
        # An outstanding request belongs to one round. Retire its marker once,
        # so a later sync cannot remove the same person's package-review request.
        # A pre-migration submission acquires the marker when first reconciled.
        if record.get("native_request") != state:
            body = comment["body"].partition("\n")[2]
            metadata = {**record, "native_request": state}
            api(f"{repo}/issues/comments/{comment['id']}", "-X", "PATCH",
                "-f", f"body={MARKER}{json.dumps(metadata)} -->\n{body}")
    missing = wanted if wanted and wanted not in requested else None
    verdict = versioned_verdict(repo, latest or {}, pr["head"]["sha"])
    # None leaves the waiting labels to their owner (another PR type or package review).
    waiting = "" if latest else None
    if pending:
        waiting = WAIT_REVIEWER
    elif verdict.get("state") == "approved":
        waiting = None
    elif verdict.get("state") == "revision-requested":
        waiting = WAIT_AUTHOR
    elif latest and latest["state"] == "model-revision-requested" and same_materials(repo, latest, pr["head"]["sha"], latest["path"]):
        waiting = WAIT_AUTHOR
    return verdict, missing, waiting


def sync_proposal_request(repo, number, pr):
    """Reconcile proposal requests when called by the package review workflow."""
    verdict, missing, _ = reconcile_requests(repo, number, pr)
    if missing:
        api(f"{repo}/pulls/{number}/requested_reviewers", "-X", "POST", "-f", f"reviewers[]={missing}")
    return verdict


def versioned_verdict(repo, latest, head):
    if latest.get("state") in VERDICTS.values() and same_materials(repo, latest, head, latest["path"]):
        return latest
    return {}


def current_verdict(repo, number, head):
    """Return the last human decision if its round still covers this commit."""
    history = list(records(items(f"{repo}/issues/{number}/comments")))
    latest = next((r for r in reversed(history)
                   if r["state"] in {"registered", "submitted", "model-revision-requested", *VERDICTS.values()}), {})
    return versioned_verdict(repo, latest, head)


def reconcile(event, repo, number, head, outputs=None, *, read_native_revision=False):
    """Reflect the last human verdict for this revision in the PR sidebar."""
    pr = api(f"{repo}/pulls/{number}")
    if (pr["state"] != "open" or pr["head"]["sha"] != head
            or pr["base"]["ref"] != event["repository"]["default_branch"]):
        return
    latest, missing, waiting = reconcile_requests(repo, number, pr, read_native_revision=read_native_revision)
    issue = f"{repo}/issues/{number}"
    managed = set(VERDICT_LABELS.values())
    if waiting is not None:
        managed.update(WAIT_LABELS)
    current = {label["name"] for label in pr["labels"]} & managed
    verdict_label = VERDICT_LABELS.get(latest.get("state"))
    wanted = {name for name in (verdict_label, waiting) if name}
    for name in current - wanted:
        api(f"{issue}/labels/{quote(name, safe='')}", "-X", "DELETE")
    if wanted - current:
        known = {label["name"] for label in items(f"{repo}/labels")}
        for name in sorted(wanted - current):
            if name not in known:
                color = {"approved": "1a7f37", "declined": "cf222e"}.get(latest.get("state"), "dbab09")
                subprocess.run(["gh", "label", "create", name, "--repo", repo.removeprefix("repos/"),
                                "--color", color, "--force"], check=True)
            api(f"{issue}/labels", "-F", f"labels[]={name}")
    if (outputs and event.get("comment") and latest.get("state") == "approved"
            and latest.get("source_comment") == event["comment"]["id"]):
        with open(outputs, "a") as stream:
            print("approved=true", file=stream)
    return missing


def close_declined(event, repo, number, head):
    """Close only the proposal declined by this command, including on workflow retries."""
    verdict = current_verdict(repo, number, head)
    if (verdict.get("state") == "declined" and verdict["source_comment"] == event["comment"]["id"]
            and active_pr(event, repo, number, head)):
        api(f"{repo}/pulls/{number}", "-X", "PATCH", "-f", "state=closed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("prepare", "materials", "format-feedback", "assignment", "decision", "native-revision", "reconcile", "labels", "close", "gate"))
    step = parser.parse_args().step
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repo = f"repos/{os.environ['GITHUB_REPOSITORY']}"
    number = int(os.environ["PR_NUMBER"])
    if step == "native-revision":
        head = api(f"{repo}/pulls/{number}")["head"]["sha"]
        reconcile(event, repo, number, head, read_native_revision=True)
        return
    head = os.environ["REVIEW_HEAD"]
    work = Path(os.environ["RUNNER_TEMP"])
    state = work / "proposal-round.json"
    if step == "gate":
        approved = current_verdict(repo, number, head).get("state") == "approved"
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            print(f"approved={str(approved).lower()}", file=stream)
    elif step == "prepare":
        plan = prepare(event, repo, number, head)
        state.write_text(json.dumps(plan))
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            print("review=" + str(plan.get("action") == "review").lower(), file=stream)
    elif step == "materials":
        plan = json.loads(state.read_text())
        task = plan["revision"]["path"]
        snapshot = Path(tempfile.mkdtemp(prefix="proposal-", dir=work))
        target, image_paths = proposal_materials(repo, head, task, snapshot)
        if target is None:
            plan["action"] = "missing-instruction"
            state.write_text(json.dumps(plan))
            raise SystemExit(f"Missing or empty {task}/instruction.md")
        plan["revision"]["image_paths"] = image_paths
        state.write_text(json.dumps(plan))
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            print(f"target={target}", file=stream)
    elif step == "format-feedback":
        result = None
        if os.environ["RUBRIC_OUTCOME"] == "success":
            result = json.loads((work / "proposal-result.json").read_text())
        plan = json.loads(state.read_text())
        report = review_report(event, repo, number, head, plan, result)
        if report:
            grade, body = report
            if body:
                (work / "proposal-feedback.md").write_text(body)
            with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
                print(f"grade={grade}", file=stream)
                print(f"author={plan['author']}", file=stream)
                revision_record = {**plan["revision"], "state": "model-revision-requested", "grade": grade}
                print("revision_marker=" + MARKER + json.dumps(revision_record) + " -->", file=stream)
                print(f"new_feedback={str(bool(body)).lower()}", file=stream)
    elif step == "assignment":
        if active_pr(event, repo, number, head):
            body = assignment_comment(repo, json.loads(state.read_text()))
            if body:
                (work / "proposal-assignment.md").write_text(body)
    elif step == "decision":
        verdict = record_decision(event, repo, number, head)
        if verdict:
            with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
                print(f"verdict={verdict}", file=stream)
    elif step == "close":
        close_declined(event, repo, number, head)
    elif step in {"reconcile", "labels"}:
        reviewer = reconcile(event, repo, number, head, os.environ.get("GITHUB_OUTPUT") if step == "labels" else None)
        if reviewer and step == "labels":
            api(f"{repo}/pulls/{number}/requested_reviewers", "-X", "POST", "-f", f"reviewers[]={reviewer}")
        elif reviewer:
            with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
                print(f"reviewer={reviewer}", file=stream)


if __name__ == "__main__":
    main()
