"""Handle automatic draft intake, author confirmation and human proposal decisions."""

import base64
import json
import os
from pathlib import Path
import re
import subprocess

from .proposal_feedback import feedback


MARKER = "<!-- sci2env-proposal "
CONFIRM = re.compile(r"^\s*- \[[xX]\] 确认送审\s*$", re.MULTILINE)
PROPOSAL = re.compile(r"proposals/[a-z0-9]+(?:-[a-z0-9]+)*/proposal\.md")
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


def reviewer_pool(body):
    match = re.search(r"^[ \t]*-?[ \t]*科学领域[：:][ \t]*(.*)$", body, re.MULTILINE)
    field = match[1].strip().casefold() if match else ""
    by_field = json.loads(os.environ.get("SCI2ENV_REVIEWERS_BY_FIELD") or "{}")
    pools = {key.casefold(): value for key, value in by_field.items()}
    names = pools.get(field, pools.get("*", [])) if pools else (
        os.environ.get("SCI2ENV_REVIEWERS", "").replace(",", " ").split())
    return sorted({name.lower() for name in names})


def decide(endpoint, event, record, head, path, blob, author, eligible):
    lines = event["comment"]["body"].strip().splitlines()
    command, *args = lines[0].split()
    if command not in VERDICTS:
        return
    actor = event["comment"]["user"]["login"].lower()
    if record.get("state") != "submitted" or actor != record["reviewer"] or actor == author or actor not in eligible:
        return post(endpoint, "当前没有分配给你的待审提案。")
    # Old submissions recorded only the head commit. New ones also pin the proposal file.
    same_version = record["blob"] == blob if "blob" in record else record["head"] == head
    if args != [record["head"]] or record["path"] != path or not same_version:
        return post(endpoint, "版本不匹配，请使用有效的送审记录。提案已修改时，请提交人重新确认送审。")
    if not "\n".join(lines[1:]).strip():
        return post(endpoint, "请在命令下一行写明人工评审理由。")
    result = {**record, "state": VERDICTS[command], "source_comment": event["comment"]["id"]}
    post(endpoint, f"提案 `{record['path']}`（`{record['head']}`）的裁决为 **{result['state']}**。", result)


def self_check(repo, endpoint, revision, seen, allow_model):
    """Check each draft version once before a human may confirm submission."""
    head, blob = revision["head"], revision["blob"]
    configured = bool(os.environ.get("SCI2ENV_MODEL_URL") or os.environ.get("SCI2ENV_MODEL"))
    model_enabled = configured and allow_model
    if not seen.intersection({"feedback"} if model_enabled else {"basic", "feedback"}):
        source = api(f"{repo}/contents/{revision['path']}?ref={head}")
        if source["sha"] != blob:
            return False
        text = base64.b64decode(source["content"]).decode()
        if not text.strip() or text.strip() == Path("templates/proposal.md").read_text().strip():
            post(endpoint, "请填写专家原稿；提交新版本后会自动重新检查。")
            return False
        if model_enabled:
            try:
                answer = feedback(text)
            except (KeyError, OSError, ValueError) as error:
                if "feedback-error" not in seen:
                    post(endpoint, f"`{head}` 的模型自检未完成。请维护者检查模型配置并重跑工作流。",
                         {**revision, "state": "feedback-error"})
                raise RuntimeError("Proposal feedback failed; check gateway configuration.") from error
            # Keep model text inert inside a quoted code block in the bot comment.
            report = "Agent 自检反馈\n\n" + "\n".join("    " + line for line in answer.splitlines())
            state = "feedback"
        else:
            report = "已完成基础文件检查。仓库尚未配置提案自检模型，本版没有 AI 反馈。"
            if configured and not allow_model:
                report = "已完成基础文件检查。公开仓库仅为获授权贡献者自动调用模型，本版没有 AI 反馈。"
            state = "basic"
        post(endpoint, f"`{head}` · {report}\n\n提交人确认本版可送审时，请勾选 PR 描述中的「确认送审」。",
             {**revision, "state": state})
    return True


def process(event, repo):
    comment_event = "comment" in event
    trigger = event["issue"] if comment_event else event["pull_request"]
    number = trigger["number"]
    pr = api(f"{repo}/pulls/{number}")
    head = pr["head"]["sha"]
    if not pr["draft"] or pr["state"] != "open" or pr["base"]["ref"] != event["repository"]["default_branch"]:
        return
    author = pr["user"]["login"].lower()
    confirm = (event["action"] == "edited" and "body" in event.get("changes", {})
               and event["sender"]["login"].lower() == author
               and not CONFIRM.search(event["changes"]["body"]["from"] or "")
               and CONFIRM.search(trigger["body"] or "") and CONFIRM.search(pr["body"] or ""))
    if not comment_event and (head != trigger["head"]["sha"] or (event["action"] == "edited" and not confirm)):
        return
    endpoint = f"{repo}/issues/{number}/comments"
    files = [f for f in items(f"{repo}/pulls/{number}/files")
             if f["status"] != "removed" and PROPOSAL.fullmatch(f["filename"])]
    if len(files) != 1:
        if confirm or files:
            post(endpoint, "请先在 Draft PR 中提交一份 proposals/<task-id>/proposal.md。")
        return
    path, blob = files[0]["filename"], files[0]["sha"]
    log = list(records(items(endpoint)))
    review = next((r for r in reversed(log) if r["state"] in {"submitted", *VERDICTS.values()}), {})
    if comment_event:
        return decide(endpoint, event, review, head, path, blob, author, reviewer_pool(pr["body"] or ""))
    revision = {"head": head, "path": path, "blob": blob}
    seen = {r["state"] for r in log if r.get("path") == path and r.get("blob") == blob}
    if "registered" not in seen:
        post(endpoint, f"已登记专家原稿 `{path}`，版本 `{head}`。", {**revision, "state": "registered"})

    allow_model = (event["repository"]["private"] or
                   pr["author_association"] in {"MEMBER", "OWNER", "COLLABORATOR"})
    if not self_check(repo, endpoint, revision, seen, allow_model):
        return
    if not confirm:
        return
    checked_states = {"feedback"} if allow_model and os.environ.get("SCI2ENV_MODEL_URL") else {"basic", "feedback"}
    saw_feedback = any(r["state"] in checked_states and r.get("blob") == blob and r.get("path") == path
                       and r["posted_at"] <= trigger["updated_at"] for r in log)
    if not saw_feedback:
        return post(endpoint, "当前版本的检查刚完成。请查看反馈，再取消并勾选「确认送审」。")
    if api(f"{repo}/pulls/{number}")["head"]["sha"] != head:
        return
    if review.get("state") in {"submitted", "approved", "declined"} and review.get("blob") == blob and review.get("path") == path:
        return
    candidates = [login for login in reviewer_pool(pr["body"] or "") if login != author]
    if not candidates:
        return post(endpoint, "当前科学领域缺少独立评审人。请维护者补充名单，之后重新勾选送审。")
    previous = review.get("reviewer")
    reviewer = previous if previous in candidates else candidates[(number - 1) % len(candidates)]
    post(endpoint, f"请 @{reviewer} 审核 `{path}`（`{head}`）。在评论首行使用 `/approve {head}`、"
         f"`/revise {head}` 或 `/decline {head}`，下一行写明理由。",
         {**revision, "state": "submitted", "reviewer": reviewer})


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    process(event, f"repos/{os.environ['GITHUB_REPOSITORY']}")
