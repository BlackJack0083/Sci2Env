"""Render links to the files at the expert's pinned PR revision."""

import html
import json
import os
import re
import subprocess
from urllib.parse import quote

from classify_task_pr import pr_files


def overview(repo, number, head, server):
    slug = r"[a-z0-9]+(?:-[a-z0-9]+)*"
    task_file = re.compile(rf"(tasks/{slug}/{slug}/{slug})/.+")
    changed = pr_files(repo, number)
    tasks = sorted({m[1] for f in changed if f["status"] != "removed"
                    and (m := task_file.fullmatch(f["filename"]))})
    if not tasks:
        return
    print(f"### Task Overview · `{head[:7]}`")
    for task in tasks:
        parent, name = task.rsplit("/", 1)
        entries = json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/contents/{parent}?ref={head}"]))
        entry = next((e for e in entries if e["name"] == name and e["type"] == "dir"), None)
        if not entry:
            continue
        url = f"{server}/{repo}"
        print(f"\n[{task}]({url}/tree/{head}/{task})\n")
        tree = json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/git/trees/{entry['sha']}?recursive=1"]))
        files = [e["path"] for e in tree["tree"] if e["type"] == "blob"]
        print("<pre>")
        for path in files[:50]:
            link = f"{url}/blob/{head}/{task}/{quote(path)}"
            print(f'<a href="{link}">{html.escape(path)}</a>')
        print("</pre>")
        if len(files) > 50 or tree["truncated"]:
            print("Showing the first 50 files available. Open the task directory for the complete listing.")


if __name__ == "__main__":
    env = os.environ
    overview(env["GITHUB_REPOSITORY"], env["PR"], env["HEAD"], env["GITHUB_SERVER_URL"])
