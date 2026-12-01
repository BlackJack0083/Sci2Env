"""Record a manual, versioned proposal review in the task's draft PR."""

import json
import os
from pathlib import Path
import re
import subprocess


MARKER = "<!-- sci2env-proposal "
COMMANDS = {"/task-proposal", "/proposal-review", "/approve", "/revise", "/decline"}


def api(endpoint, *args):
    """Call GitHub using the workflow token supplied to gh."""
    raw = subprocess.check_output(["gh", "api", endpoint, *args])
    return json.loads(raw)


def latest_record(comments):
    """Read the latest record written by this GitHub Actions workflow."""
    for comment in reversed(comments):
        first_line = comment["body"].partition("\n")[0]
        if (comment["user"]["login"] == "github-actions[bot]"
                and first_line.startswith(MARKER) and first_line.endswith(" -->")):
            return json.loads(first_line[len(MARKER):-4])
    return {}


def handle(event, repo, eligible):
    """Return the response to a PR command, including its audit record."""
    lines = event["comment"]["body"].strip().splitlines()
    command, *args = lines[0].split()
    actor = event["comment"]["user"]["login"].lower()
    number = event["issue"]["number"]
    pr = api(f"{repo}/pulls/{number}")
    if pr["state"] != "open" or not pr["draft"]:
        return "请在打开的 Draft PR 中提交提案命令。"
    head = pr["head"]["sha"]
    author = pr["user"]["login"].lower()
    if command in {"/task-proposal", "/proposal-review"} and actor != author:
        return "请由本 PR 的提交人确认送审版本。"
    pages = api(f"{repo}/pulls/{number}/files?per_page=100", "--paginate", "--slurp")
    proposals = [f["filename"] for page in pages for f in page
                 if f["status"] != "removed"
                 and re.fullmatch(r"proposals/[a-z0-9]+(?:-[a-z0-9]+)*/proposal\.md", f["filename"])]
    if len(proposals) != 1:
        return "请在本 PR 提交一份 proposals/<task-id>/proposal.md。"
    path = proposals[0]
    if command == "/task-proposal":
        return f"已定位专家原稿 `{path}`，提交版本 `{head}`。送审请评论 `/proposal-review @评审人`。"
    if command == "/proposal-review":
        reviewer = args[0][1:].lower() if len(args) == 1 and args[0].startswith("@") else ""
        if reviewer not in eligible or reviewer == author:
            return "请指定一位独立的领域评审人，例如 `/proposal-review @login`。可选账号由仓库变量 SCI2ENV_REVIEWERS 指定。"
        record = dict(state="submitted", head=head, reviewer=reviewer, path=path)
        message = f"请 @{reviewer} 审核 `{path}`（`{head}`）。请在评论首行使用 `/approve {head}`、`/revise {head}` 或 `/decline {head}`，并在下一行写审核意见。"
    else:
        pages = api(f"{repo}/issues/{number}/comments?per_page=100", "--paginate", "--slurp")
        record = latest_record([c for page in pages for c in page])
        if (record.get("state") != "submitted" or record["reviewer"] != actor
                or actor not in eligible or actor == author):
            return "当前没有分配给你的待审提案。"
        if record["head"] != head or args != [head]:
            return "裁决必须引用当前送审的完整 commit SHA。版本已变化时，请提交人重新送审。"
        if not "\n".join(lines[1:]).strip():
            return "请在命令下一行写明审核意见，然后重新发表评论。"
        record["state"] = {"/approve": "approved", "/revise": "revision-requested",
                           "/decline": "declined"}[command]
        message = f"提案 `{path}` 在 `{head}` 的人工裁决为 **{record['state']}**，评审人为 @{actor}。"
    record["source_comment"] = event["comment"]["id"]
    return f"{MARKER}{json.dumps(record)} -->\n{message}"


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    words = event["comment"]["body"].strip().split()
    if not words or words[0] not in COMMANDS:
        return
    repo = f"repos/{os.environ['GITHUB_REPOSITORY']}"
    eligible = set(os.environ["SCI2ENV_REVIEWERS"].lower().replace(",", " ").split())
    response = handle(event, repo, eligible)
    api(f"{repo}/issues/{event['issue']['number']}/comments", "-f", f"body={response}")


if __name__ == "__main__":
    main()
