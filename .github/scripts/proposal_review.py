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
from rubric_review import assess, judge_identity, review_model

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


def decide(endpoint, event, record, path, author, eligible, emit):
    lines = event["comment"]["body"].strip().splitlines()
    command, *args = lines[0].split()
    if command not in VERDICTS:
        return
    actor = event["comment"]["user"]["login"].lower()
    if record.get("state") != "submitted" or actor != record["reviewer"] or actor == author or actor not in eligible:
        return emit(endpoint, "当前没有分配给你的待审提案。")
    if args != decision_ref(record).split() or record["path"] != path:
        return emit(endpoint, "版本不匹配，请使用有效的送审记录。提案已修改时，请使用新版本的自动送审记录。")
    if not "\n".join(lines[1:]).strip():
        return emit(endpoint, "请在命令下一行写明人工评审理由。")
    result = {**record, "state": VERDICTS[command], "source_comment": event["comment"]["id"]}
    emit(endpoint, f"提案 `{record['path']}`（`{record['head']}`）的裁决为 **{result['state']}**。", result)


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


def self_check(endpoint, revision, seen, allow_model, repo, emit):
    """Post the TBS scientific assessment once for this review round."""
    if "feedback" in seen:
        return True
    head = revision["head"]
    config = review_model()
    if not allow_model or not config["endpoint"] or not config["model"]:
        if "pending-model" not in seen:
            emit(endpoint, "模型未获授权或配置不全，请维护者检查后重跑。",
                 {**revision, "state": "pending-model"})
        return False
    try:
        text = proposal_markdown(repo, head, revision["path"])
        if not text:
            emit(endpoint, "请在任务目录提交非空的 instruction.md。")
            return False
        result = assess(text)
    except (KeyError, IndexError, TypeError, OSError, ValueError, subprocess.CalledProcessError) as error:
        if "feedback-error" not in seen:
            emit(endpoint, f"`{head}` 的文本评审未完成，请维护者查看工作流日志后重试。",
                 {**revision, "state": "feedback-error"})
        raise RuntimeError("Scientific review unavailable") from error
    answer = result["review"]
    if result.get("author_fit_review"):
        answer += "\n\n" + result["author_fit_review"]
    body = "\n".join("    " + line for line in answer.splitlines())
    emit(endpoint, f"`{head}` · **{result['decision']}**\n\n{body}", {**revision, "state": "feedback"})
    return True


def process(event, repo, emit=post, pinned_head=None):
    comment_event = "comment" in event
    manual = "inputs" in event and not comment_event and "pull_request" not in event
    if manual:
        number = int(event["inputs"]["pr_number"])
    else:
        trigger = event["issue"] if comment_event else event["pull_request"]
        number = trigger["number"]
    pr = api(f"{repo}/pulls/{number}")
    head = pr["head"]["sha"]
    if not pr["draft"] or pr["state"] != "open" or pr["base"]["ref"] != event["repository"]["default_branch"]:
        return
    if pinned_head and head != pinned_head:
        return
    author = pr["user"]["login"].lower()
    if not (comment_event or manual) and (
            event["action"] not in {"opened", "reopened", "converted_to_draft", "synchronize"}
            or head != trigger["head"]["sha"]):
        return
    endpoint = f"{repo}/issues/{number}/comments"
    changes = items(f"{repo}/pulls/{number}/files")
    tasks = {match[1] for f in changes if (match := TASK_FILE.fullmatch(f["filename"]))}
    if len(tasks) != 1:
        if tasks:
            emit(endpoint, "每条提案 PR 请提交一个任务的材料。")
        return
    task = tasks.pop()
    log = list(records(items(endpoint)))
    start = next((i for i in reversed(range(len(log))) if log[i]["state"] == "registered"), len(log))
    cycle = log[start:]
    registered = cycle[0] if cycle else {}
    judge = judge_identity()
    review = next((r for r in reversed(cycle) if r["state"] in {"submitted", *VERDICTS.values()}), {})
    if comment_event:
        if any(r.get("source_comment") == event["comment"]["id"] for r in log):
            return
        if registered.get("judge") != judge or not same_materials(repo, registered, head, task):
            return emit(endpoint, "提案正文或评审配置已变更，请等待新一轮评审。")
        return decide(endpoint, event, review, task, author, reviewer_pool(task, author), emit)
    revision = {"head": head, "path": task, "judge": judge}
    if registered.get("judge") != judge or not same_materials(repo, registered, head, task):
        emit(endpoint, f"已登记专家材料 `{task}/`，提交 `{head}`。"
             f"审核标准 `{judge['rubric_sha256'][:12]}`，模型 `{judge['model'] or '未配置'}`。",
             {**revision, "state": "registered"})
        cycle, review = [], {}
    seen = {r["state"] for r in cycle}

    allow_model = (event["repository"]["private"] or
                   pr["author_association"] in {"MEMBER", "OWNER", "COLLABORATOR"})
    if not self_check(endpoint, revision, seen, allow_model, repo, emit):
        return
    if api(f"{repo}/pulls/{number}")["head"]["sha"] != head:
        return
    if review:
        return
    candidates = reviewer_pool(task, author)
    if not candidates:
        return emit(endpoint, "当前科学领域缺少独立评审人。请维护者补充名单后重跑此工作流。")
    previous = next((r["reviewer"] for r in reversed(log) if r["state"] == "submitted"), None)
    reviewer = previous if previous in candidates else least_loaded(repo.removeprefix("repos/"), candidates)
    round_number = 1 + sum(r["state"] == "submitted" and r.get("head") == head for r in log)
    submitted = {**revision, "state": "submitted", "reviewer": reviewer, "round": round_number,
                 "native_request": "open"}
    ref = decision_ref(submitted)
    emit(endpoint, f"本轮提案评审人：`{reviewer}`。请审核 `{task}`（`{head}`）。在评论首行使用 `/approve {ref}`、"
         f"`/revise {ref}` 或 `/decline {ref}`，下一行写明理由。", submitted)


def evaluate(event, repo, number, head, output):
    """Collect trusted comments on the runner, including a gateway failure notice."""
    comments = []
    endpoint = f"{repo}/issues/{number}/comments"

    def collect(target, body, record=None):
        if target != endpoint:
            raise ValueError("Comment target differs from the selected PR")
        comments.append({"message": body, "record": record})

    try:
        process(event, repo, collect, pinned_head=head)
    finally:
        output.write_text(json.dumps(comments))


def publish(event, repo, number, head, output):
    comments = json.loads(output.read_text())
    if not comments:
        return
    pr = api(f"{repo}/pulls/{number}")
    if (pr["state"] != "open" or not pr["draft"] or pr["head"]["sha"] != head
            or pr["base"]["ref"] != event["repository"]["default_branch"]):
        return
    for comment in comments:
        post(f"{repo}/issues/{number}/comments", **comment)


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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("evaluate", "publish", "labels"))
    step = parser.parse_args().step
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    repo = f"repos/{os.environ['GITHUB_REPOSITORY']}"
    number = int(os.environ["PR_NUMBER"])
    head = os.environ["REVIEW_HEAD"]
    if step == "labels":
        sync_labels(event, repo, number, head)
    else:
        handler = evaluate if step == "evaluate" else publish
        handler(event, repo, number, head, Path(os.environ["RUNNER_TEMP"]) / "proposal-comments.json")
