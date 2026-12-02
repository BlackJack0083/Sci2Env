"""Review an existing PR and publish its versioned decisions."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

import yaml

from pick_reviewer import candidates as role_candidates, least_loaded

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ci_checks"))
from rubric_review import judge_identity, review_model

SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
TASK_FILE = re.compile(rf"(tasks/{SLUG}/{SLUG}/{SLUG})/(.+)")


REVIEWER_POOL = yaml.safe_load((Path(__file__).resolve().parents[1] / "reviewer-pool.yml").read_text())
MARKER = "<!-- sci2env-proposal "
VERDICTS = {"/approve": "approved", "/revise": "revision-requested", "/decline": "declined"}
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
        return json.loads(line[len(MARKER):-4])
    return None


def records(comments):
    for comment in comments:
        if record := proposal_record(comment):
            yield {**record, "posted_at": comment["created_at"]}


def post(endpoint, message, record=None):
    """Render the public comment and preserve the machine-readable version marker."""
    headings = {"feedback": "提案科学评审意见",
                "feedback-error": "暂时无法完成审核", "submitted": "已送人工评审"}
    if record and record["state"] in headings:
        message = f"### {headings[record['state']]}\n\n{message}"
    if record is not None:
        message = f"{MARKER}{json.dumps(record)} -->\n{message}"
    api(endpoint, "-f", f"body={message}")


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
    if command not in VERDICTS:
        return
    actor = event["comment"]["user"]["login"].lower()
    if record.get("state") != "submitted" or actor != record["reviewer"] or actor == author or actor not in eligible:
        return post(endpoint, "当前没有分配给你的待审提案。")
    if args != decision_ref(record).split() or record["path"] != path:
        return post(endpoint, "版本不匹配，请使用有效的送审记录。提案已修改时，请使用新版本的自动送审记录。")
    if not "\n".join(lines[1:]).strip():
        return post(endpoint, "请在命令下一行写明人工评审理由。")
    result = {**record, "state": VERDICTS[command], "source_comment": event["comment"]["id"]}
    post(endpoint, f"提案 `{record['path']}`（`{record['head']}`）的裁决为 **{result['state']}**。", result)
    return result["state"]


def proposal_markdown(repo, head, task):
    """Read regular Markdown blobs from the pinned task tree, including unchanged files."""
    sha = api(f"{repo}/git/commits/{head}")["tree"]["sha"]
    for part in task.split("/"):
        entries = api(f"{repo}/git/trees/{sha}")["tree"]
        sha = next((e["sha"] for e in entries if e["type"] == "tree" and e["path"] == part), None)
        if not sha:
            return ""
    listing = api(f"{repo}/git/trees/{sha}?recursive=1")
    if listing["truncated"]:
        raise ValueError("GitHub returned an incomplete proposal tree")
    docs = {}
    for entry in listing["tree"]:
        if entry["mode"] in {"100644", "100755"} and entry["path"].lower().endswith(".md"):
            blob = api(f"{repo}/git/blobs/{entry['sha']}")
            docs[entry["path"]] = base64.b64decode(blob["content"]).decode("utf-8-sig")
    instruction = docs.pop("instruction.md", "").strip()
    if not instruction:
        return ""
    sections = [instruction, *(f"## {path}\n\n{docs[path]}" for path in sorted(docs))]
    return "\n\n".join(sections)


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
    prefix = task + "/"
    for change in files:
        for name in (change["filename"], change.get("previous_filename", "")):
            if name.startswith(prefix) and name.lower().endswith(".md"):
                return False
    return True


def active_pr(event, repo, number, head):
    """Return the PR while it is open for proposals at the selected revision."""
    pr = api(f"{repo}/pulls/{number}")
    if (pr["state"] == "open" and pr["draft"] and pr["head"]["sha"] == head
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
    if "pull_request" in event and (event.get("action") not in {"opened", "reopened", "converted_to_draft", "synchronize"}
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
    seen = {r["state"] for r in cycle}
    if latest_review(cycle):
        return {}
    previous = next((r["reviewer"] for r in reversed(log) if r["state"] == "submitted"), None)
    round_number = 1 + sum(r["state"] == "submitted" and r.get("head") == head for r in log)
    plan = {"revision": revision, "register": fresh, "seen": sorted(seen),
            "previous": previous, "round": round_number, "author": pr["user"]["login"].lower()}
    if "feedback" not in seen:
        model = review_model()
        allowed = event["repository"]["private"] or pr["author_association"] in {"MEMBER", "OWNER", "COLLABORATOR"}
        plan["action"] = "review" if allowed and model["endpoint"] and model["model"] else "pending-model"
    return plan


def publish(event, repo, number, head, plan, result):
    """Publish a current scientific review and assign one reviewer after feedback exists."""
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
    if plan.get("action") == "review":
        if result is None:
            if "feedback-error" not in plan["seen"]:
                post(endpoint, f"`{head}` 的文本评审未完成，请维护者查看工作流日志后重试。", {**revision, "state": "feedback-error"})
            return
        answer = result["review"]
        if result.get("author_fit_review"):
            answer += "\n\n" + result["author_fit_review"]
        body = "\n".join("    " + line for line in answer.splitlines())
        post(endpoint, f"`{head}` · **{result['decision']}**\n\n{body}", {**revision, "state": "feedback"})
    candidates = reviewer_pool(task, plan["author"])
    if not candidates:
        return post(endpoint, "当前科学领域缺少独立评审人。请维护者补充名单后重跑此工作流。")
    previous = plan["previous"]
    reviewer = previous if previous in candidates else least_loaded(repo.removeprefix("repos/"), candidates)
    submitted = {**revision, "state": "submitted", "reviewer": reviewer, "round": plan["round"],
                 "native_request": "open"}
    ref = decision_ref(submitted)
    post(endpoint, f"本轮提案评审人：`{reviewer}`。请审核 `{task}`（`{head}`）。在评论首行使用 `/approve {ref}`、"
         f"`/revise {ref}` 或 `/decline {ref}`，下一行写明理由。", submitted)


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
    if active_pr(event, repo, number, head):
        return decide(endpoint, event, latest_review(cycle), task, author, reviewer_pool(task, author))


def sync_proposal_request(repo, number, pr):
    """Keep the assigned reviewer requested until a proposal command settles the round."""
    issue = f"{repo}/issues/{number}"
    endpoint = f"{repo}/pulls/{number}/requested_reviewers"
    submissions = []
    latest = None
    for comment in items(f"{issue}/comments"):
        record = proposal_record(comment)
        if not record:
            continue
        if record["state"] in {"submitted", "registered", *VERDICTS.values()}:
            latest = record
        if record["state"] == "submitted":
            submissions.append((comment, record))

    pending = None
    if (pr["draft"] and latest and latest["state"] == "submitted"
            and same_materials(repo, latest, pr["head"]["sha"], latest["path"])):
        pending = latest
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
    if wanted and wanted not in requested:
        api(endpoint, "-X", "POST", "-f", f"reviewers[]={wanted}")
    return versioned_verdict(repo, latest or {}, pr["head"]["sha"])


def versioned_verdict(repo, latest, head):
    if latest.get("state") in VERDICTS.values() and same_materials(repo, latest, head, latest["path"]):
        return latest
    return {}


def current_verdict(repo, number, head):
    """Return the last human decision if its round still covers this commit."""
    history = list(records(items(f"{repo}/issues/{number}/comments")))
    latest = next((r for r in reversed(history)
                   if r["state"] in {"registered", "submitted", *VERDICTS.values()}), {})
    return versioned_verdict(repo, latest, head)


def sync_labels(event, repo, number, head):
    """Reflect the last human verdict for this revision in the PR sidebar."""
    pr = api(f"{repo}/pulls/{number}")
    if (pr["state"] != "open" or pr["head"]["sha"] != head
            or pr["base"]["ref"] != event["repository"]["default_branch"]):
        return
    latest = sync_proposal_request(repo, number, pr)
    issue = f"{repo}/issues/{number}"
    current = {label["name"] for label in pr["labels"]} & set(VERDICT_LABELS.values())
    # A registration starts a new round. Keep the old decision in the timeline,
    # but remove its label even if the new model review hasn't finished.
    wanted = VERDICT_LABELS.get(latest.get("state"))
    for name in current - {wanted}:
        api(f"{issue}/labels/{quote(name, safe='')}", "-X", "DELETE")
    if wanted and wanted not in current:
        if not any(label["name"] == wanted for label in items(f"{repo}/labels")):
            # Two different PRs may need the same repository label for the first time.
            color = "1a7f37" if latest["state"] == "approved" else "cf222e"
            subprocess.run(["gh", "label", "create", wanted, "--repo", repo.removeprefix("repos/"),
                            "--color", color, "--force"], check=True)
        api(f"{issue}/labels", "-F", f"labels[]={wanted}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("prepare", "materials", "publish", "decision", "labels"))
    step = parser.parse_args().step
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repo = f"repos/{os.environ['GITHUB_REPOSITORY']}"
    number = int(os.environ["PR_NUMBER"])
    head = os.environ["REVIEW_HEAD"]
    work = Path(os.environ["RUNNER_TEMP"])
    state = work / "proposal-round.json"
    if step == "prepare":
        plan = prepare(event, repo, number, head)
        state.write_text(json.dumps(plan))
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            print("review=" + str(plan.get("action") == "review").lower(), file=stream)
    elif step == "materials":
        plan = json.loads(state.read_text())
        task = plan["revision"]["path"]
        text = proposal_markdown(repo, head, task)
        if not text:
            plan["action"] = "missing-instruction"
            state.write_text(json.dumps(plan))
            raise SystemExit(f"Missing or empty {task}/instruction.md")
        (work / "proposal.md").write_text(text)
    elif step == "publish":
        result = None
        if os.environ["RUBRIC_OUTCOME"] == "success":
            result = json.loads((work / "proposal-result.json").read_text())
        publish(event, repo, number, head, json.loads(state.read_text()), result)
    elif step == "decision":
        verdict = record_decision(event, repo, number, head)
        if verdict:
            with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
                print(f"verdict={verdict}", file=stream)
    else:
        sync_labels(event, repo, number, head)


if __name__ == "__main__":
    main()
