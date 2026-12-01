"""Handle automatic draft intake, reviewer assignment and human proposal decisions."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from .task_layout import DRAFTS, TASK_FILE, material_version
from .proposal_feedback import feedback, judge_identity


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
    if record is not None:
        message = f"{MARKER}{json.dumps(record)} -->\n{message}"
    api(endpoint, "-f", f"body={message}")


def reviewer_pool(task):
    field = task.split("/")[2]
    by_field = json.loads(os.environ.get("SCI2ENV_REVIEWERS_BY_FIELD") or "{}")
    pools = {key.casefold(): value for key, value in by_field.items()}
    names = pools.get(field, pools.get("*", [])) if pools else (
        os.environ.get("SCI2ENV_REVIEWERS", "").replace(",", " ").split())
    return sorted({name.lower() for name in names})


def decision_ref(record):
    number = record.get("round", 1)
    return record["head"] if number == 1 else f"{record['head']} r{number}"


def decide(endpoint, event, record, path, tree, author, eligible):
    lines = event["comment"]["body"].strip().splitlines()
    command, *args = lines[0].split()
    if command not in VERDICTS:
        return
    actor = event["comment"]["user"]["login"].lower()
    if record.get("state") != "submitted" or actor != record["reviewer"] or actor == author or actor not in eligible:
        return post(endpoint, "当前没有分配给你的待审提案。")
    if args != decision_ref(record).split() or record["path"] != path or record.get("tree") != tree:
        return post(endpoint, "版本不匹配，请使用有效的送审记录。提案已修改时，请使用新版本的自动送审记录。")
    if not "\n".join(lines[1:]).strip():
        return post(endpoint, "请在命令下一行写明人工评审理由。")
    result = {**record, "state": VERDICTS[command], "source_comment": event["comment"]["id"]}
    post(endpoint, f"提案 `{record['path']}`（`{record['head']}`）的裁决为 **{result['state']}**。", result)


def material_report():
    return json.loads(Path("report/materials.json").read_text())


def proposal_tree(repo, head, task):
    """Resolve the committed proposal directory, including every nested attachment."""
    sha = head
    for part in task.split("/"):
        entries = api(f"{repo}/git/trees/{sha}")["tree"]
        sha = next((e["sha"] for e in entries if e["path"] == part and e["type"] == "tree"), None)
        if not sha:
            return None
    listing = api(f"{repo}/git/trees/{sha}?recursive=1")
    if listing.get("truncated"):
        raise ValueError("Cannot verify an incomplete file listing")
    return material_version((e["path"], e["mode"], e["sha"]) for e in listing["tree"] if e["type"] != "tree")


def self_check(endpoint, revision, seen, allow_model, report):
    """Require a sourced scientific review and successful material preflight."""
    if "feedback" in seen:
        return True
    if "needs-materials" in seen:
        return False
    head = revision["head"]
    originals = [report["sources"].get(name, {}).get("excerpt", "").strip() for name in DRAFTS]
    template = Path("templates/instruction.md").read_text().strip()
    if not any(text and text != template for text in originals):
        post(endpoint, "请填写专家原稿；提交新版本后会自动重新检查。")
        return False
    issues = report["issues"]
    if not allow_model or not os.environ.get("SCI2ENV_MODEL_URL") or not os.environ.get("SCI2ENV_MODEL"):
        if "pending-model" not in seen:
            notes = "\n".join("    " + issue for issue in issues)
            post(endpoint, f"材料预检完成。本次模型未获授权或配置不全，暂不能进入人工审核。\n\n{notes}",
                 {**revision, "state": "pending-model"})
        return False
    try:
        passed, answer = feedback(report)
    except (KeyError, TypeError, OSError, ValueError) as error:
        if "feedback-error" not in seen:
            post(endpoint, f"`{head}` 的 Agent 自检未完成，请维护者核对网关后重跑。",
                 {**revision, "state": "feedback-error"})
        raise RuntimeError("Scientific review unavailable") from error
    passed = passed and not issues
    heading = "可转领域专家评审。" if passed else "请专家查看科学评审和材料核验意见，修订后推送。"
    body = "\n".join("    " + line for line in ("\n".join(issues) + "\n" + answer).splitlines())
    post(endpoint, f"`{head}` · {heading}\n\n{body}",
         {**revision, "state": "feedback" if passed else "needs-materials"})
    return passed


def process(event, repo):
    comment_event = "comment" in event
    trigger = event["issue"] if comment_event else event["pull_request"]
    number = trigger["number"]
    pr = api(f"{repo}/pulls/{number}")
    head = pr["head"]["sha"]
    if not pr["draft"] or pr["state"] != "open" or pr["base"]["ref"] != event["repository"]["default_branch"]:
        return
    author = pr["user"]["login"].lower()
    if not comment_event and (event["action"] not in {"opened", "reopened", "converted_to_draft", "synchronize"}
                              or head != trigger["head"]["sha"]):
        return
    endpoint = f"{repo}/issues/{number}/comments"
    changes = items(f"{repo}/pulls/{number}/files")
    tasks = {match[1] for f in changes if (match := TASK_FILE.fullmatch(f["filename"]))}
    if len(tasks) != 1:
        if tasks:
            post(endpoint, "每条提案 PR 请提交一个任务的材料。")
        return
    task = tasks.pop()
    log = list(records(items(endpoint)))
    start = next((i for i in reversed(range(len(log))) if log[i]["state"] == "registered"), len(log))
    cycle = log[start:]
    registered = cycle[0] if cycle else {}
    judge = judge_identity()
    review = next((r for r in reversed(cycle) if r["state"] in {"submitted", *VERDICTS.values()}), {})
    if comment_event:
        tree = proposal_tree(repo, head, task)
        if tree is None:
            return post(endpoint, "当前提交缺少对应的提案材料。")
        if registered.get("judge") != judge or registered.get("tree") != tree:
            return post(endpoint, "材料或审核配置已变更，请等待新版材料检查和自动分派。")
        return decide(endpoint, event, review, task, tree, author, reviewer_pool(task))
    report = material_report()
    if not report:
        return post(endpoint, "请在任务目录中提供专家原稿 instruction.md 或 instruction.docx。")
    if report["task"] != task or report["head"] != head:
        raise ValueError("Inspection report does not match the submitted revision")
    tree = report["tree"]
    sample = json.dumps([report["sources"], report["issues"]], sort_keys=True).encode()
    evidence = hashlib.sha256(sample).hexdigest()
    revision = {"head": head, "path": task, "tree": tree, "evidence": evidence, "judge": judge}
    if any(registered.get(key) != revision[key] for key in ("path", "tree", "evidence", "judge")):
        post(endpoint, f"已登记专家材料 `{task}/`，提交 `{head}`。"
             f"审核标准 `{judge['rubric_sha256'][:12]}`，模型 `{judge['model'] or '未配置'}`。",
             {**revision, "state": "registered"})
        cycle, review = [], {}
    seen = {r["state"] for r in cycle}

    allow_model = (event["repository"]["private"] or
                   pr["author_association"] in {"MEMBER", "OWNER", "COLLABORATOR"})
    if not self_check(endpoint, revision, seen, allow_model, report):
        return
    if api(f"{repo}/pulls/{number}")["head"]["sha"] != head:
        return
    if review:
        return
    candidates = [login for login in reviewer_pool(task) if login != author]
    if not candidates:
        return post(endpoint, "当前科学领域缺少独立评审人。请维护者补充名单后重跑此工作流。")
    previous = next((r["reviewer"] for r in reversed(log) if r["state"] == "submitted"), None)
    reviewer = previous if previous in candidates else candidates[(number - 1) % len(candidates)]
    round_number = 1 + sum(r["state"] == "submitted" and r.get("head") == head for r in log)
    submitted = {**revision, "state": "submitted", "reviewer": reviewer, "round": round_number}
    ref = decision_ref(submitted)
    post(endpoint, f"请 @{reviewer} 审核 `{task}`（`{head}`）。在评论首行使用 `/approve {ref}`、"
         f"`/revise {ref}` 或 `/decline {ref}`，下一行写明理由。", submitted)


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    process(event, f"repos/{os.environ['GITHUB_REPOSITORY']}")
