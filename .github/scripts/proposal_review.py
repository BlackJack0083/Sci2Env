"""Review an existing PR and publish its versioned decisions."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import yaml

from inspect_materials import DRAFTS, PACKAGE_FILES, TASK_FILE
from proposal_feedback import feedback, judge_identity, review_model


REVIEWER_POOL = yaml.safe_load((Path(__file__).resolve().parents[1] / "reviewer-pool.yml").read_text())
MARKER = "<!-- sci2env-proposal "
VERDICTS = {"/approve": "approved", "/revise": "revision-requested", "/decline": "declined"}


def api(endpoint, *args):
    raw = subprocess.check_output(["gh", "api", endpoint, *args])
    return json.loads(raw)


def items(endpoint):
    pages = api(endpoint + "?per_page=100", "--paginate", "--slurp")
    return [item for page in pages for item in page]


def records(comments):
    for comment in comments:
        line = comment["body"].partition("\n")[0]
        if (comment["user"]["login"] == "github-actions[bot]"
                and line.startswith(MARKER) and line.endswith(" -->")):
            yield {**json.loads(line[len(MARKER):-4]), "posted_at": comment["created_at"]}


def post(endpoint, message, record=None):
    """Render the public comment and preserve the machine-readable version marker."""
    headings = {"feedback": "提案自检通过", "needs-materials": "提案需要修订",
                "inspection-error": "材料预检未完成", "feedback-error": "暂时无法完成审核", "submitted": "已送人工评审"}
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
    for names in (REVIEWER_POOL["reviewers_by_field"].get(field, []), REVIEWER_POOL["reviewers_domain_backup"]):
        eligible = {name.lower() for name in names} - {author}
        if eligible:
            return sorted(eligible)
    return []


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


def material_report():
    return json.loads(Path("report/materials.json").read_text())


def same_materials(repo, record, head, task):
    """Reuse a review when GitHub shows only unrelated or build-file changes."""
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
            if name.startswith(prefix) and name[len(prefix):] not in PACKAGE_FILES:
                return False
    return True


def self_check(endpoint, revision, seen, allow_model, report, emit):
    """Require a sourced scientific review and successful material preflight."""
    if "feedback" in seen:
        return True
    if "needs-materials" in seen:
        return False
    head = revision["head"]
    if not any(report["sources"].get(name, {}).get("excerpt", "").strip() for name in DRAFTS):
        emit(endpoint, "请填写专家原稿；提交新版本后会自动重新检查。")
        return False
    issues = report["issues"]
    config = review_model()
    if not allow_model or not config["endpoint"] or not config["model"]:
        if "pending-model" not in seen:
            notes = "\n".join("    " + issue for issue in issues)
            emit(endpoint, f"材料预检完成。本次模型未获授权或配置不全，暂不能进入人工审核。\n\n{notes}",
                 {**revision, "state": "pending-model"})
        return False
    try:
        passed, answer = feedback(report)
    except (KeyError, TypeError, OSError, ValueError) as error:
        if "feedback-error" not in seen:
            emit(endpoint, f"`{head}` 的 Agent 自检未完成，请维护者核对网关后重跑。",
                 {**revision, "state": "feedback-error"})
        raise RuntimeError("Scientific review unavailable") from error
    passed = passed and not issues
    heading = "可转领域专家评审。" if passed else "请专家查看科学评审和材料核验意见，修订后推送。"
    body = "\n".join("    " + line for line in ("\n".join(issues) + "\n" + answer).splitlines())
    emit(endpoint, f"`{head}` · {heading}\n\n{body}",
         {**revision, "state": "feedback" if passed else "needs-materials"})
    return passed


def process(event, repo, emit=post, pinned_head=None, inspection_failed=False):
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
            return emit(endpoint, "材料或审核配置已变更，请等待新版材料检查和自动分派。")
        return decide(endpoint, event, review, task, author, reviewer_pool(task, author), emit)
    if inspection_failed:
        if not any(r["state"] == "inspection-error" and r.get("head") == head for r in cycle):
            emit(endpoint, f"提交 `{head}` 的预检作业失败，请维护者查看 Actions 运行日志后重试。",
                 {"state": "inspection-error", "head": head})
        return
    report = material_report()
    if not report:
        return emit(endpoint, "请在任务目录中提供专家原稿 instruction.md 或 instruction.docx。")
    if report["task"] != task or report["head"] != head:
        raise ValueError("Inspection report does not match the submitted revision")
    sample = json.dumps([report["sources"], report["issues"]], sort_keys=True).encode()
    evidence = hashlib.sha256(sample).hexdigest()
    revision = {"head": head, "path": task, "evidence": evidence, "judge": judge}
    # A manual retry may revisit an automated revision request on this version.
    # Start a fresh cycle so an older verdict cannot authorize a later decision.
    retry_revision = manual and not review and any(r["state"] == "needs-materials" for r in cycle)
    if (retry_revision or registered.get("evidence") != evidence or registered.get("judge") != judge
            or not same_materials(repo, registered, head, task)):
        emit(endpoint, f"已登记专家材料 `{task}/`，提交 `{head}`。"
             f"审核标准 `{judge['rubric_sha256'][:12]}`，模型 `{judge['model'] or '未配置'}`。",
             {**revision, "state": "registered"})
        cycle, review = [], {}
    seen = {r["state"] for r in cycle}

    allow_model = (event["repository"]["private"] or
                   pr["author_association"] in {"MEMBER", "OWNER", "COLLABORATOR"})
    if not self_check(endpoint, revision, seen, allow_model, report, emit):
        return
    if api(f"{repo}/pulls/{number}")["head"]["sha"] != head:
        return
    if review:
        return
    candidates = reviewer_pool(task, author)
    if not candidates:
        return emit(endpoint, "当前科学领域缺少独立评审人。请维护者补充名单后重跑此工作流。")
    previous = next((r["reviewer"] for r in reversed(log) if r["state"] == "submitted"), None)
    reviewer = previous if previous in candidates else candidates[(number - 1) % len(candidates)]
    round_number = 1 + sum(r["state"] == "submitted" and r.get("head") == head for r in log)
    submitted = {**revision, "state": "submitted", "reviewer": reviewer, "round": round_number}
    ref = decision_ref(submitted)
    emit(endpoint, f"请 @{reviewer} 审核 `{task}`（`{head}`）。在评论首行使用 `/approve {ref}`、"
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
        process(event, repo, collect, pinned_head=head,
                inspection_failed=os.environ.get("INSPECT_RESULT") == "failure")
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("evaluate", "publish"))
    step = parser.parse_args().step
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    handler = evaluate if step == "evaluate" else publish
    handler(event, f"repos/{os.environ['GITHUB_REPOSITORY']}", int(os.environ["PR_NUMBER"]),
            os.environ["REVIEW_HEAD"], Path(os.environ["RUNNER_TEMP"]) / "proposal-comments.json")
