"""HTTP API for the expert environment production demo."""

import hashlib
import os
import subprocess
from pathlib import Path
import tempfile
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import advisor, execution
from .contracts import describe_tool
from .workspace import router as workspace_router
from .storage import ROOT, assets, engine, events, tasks, write

app = FastAPI(title="科研环境工作台", version="0.1.0")
app.include_router(workspace_router)
Role = Literal["工程人员", "专家", "领域评审", "技术评审", "维护者"]
EDITABLE = {"draft", "revise"}


class Draft(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    domain: str = ""
    question: str = ""
    method: str = ""
    rubric: str = ""
    resources: str | None = None


class Command(BaseModel):
    version: int
    role: Role
    note: str = Field(default="", max_length=4000)
    mode: Literal["blind", "hint", "cheat"] = "blind"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record(db, task, role, action, note="", snapshot=None, evidence=None):
    db.execute(
        events.insert().values(
            task_id=task["id"],
            at=now(),
            actor=role,
            action=action,
            note=note,
            rev=task["rev"],
            commit_id=(task.get("candidate") or {}).get("commit"),
            snapshot=snapshot,
            evidence=evidence,
        )
    )


def get_task(db, task_id, version=None):
    task = db.execute(select(tasks).where(tasks.c.id == task_id)).mappings().first()
    if task is None:
        raise HTTPException(404, "任务不存在")
    if version is not None and task["version"] != version:
        raise HTTPException(409, "任务已更新，请刷新后再操作")
    return dict(task)


def related(db, table, task_id):
    return [
        dict(r)
        for r in db.execute(
            select(table).where(table.c.task_id == task_id).order_by(table.c.id)
        ).mappings()
    ]


def persist(db, task):
    task["version"] += 1
    db.execute(tasks.update().where(tasks.c.id == task["id"]).values(**task))


@app.get("/api/sample")
def sample():
    return execution.SAMPLE


@app.get("/api/tasks")
def list_tasks():
    with engine.connect() as db:
        rows = db.execute(select(tasks).order_by(tasks.c.id)).mappings()
        return [
            {
                "id": t["id"],
                "title": t["draft"]["title"],
                "domain": t["draft"]["domain"],
                "state": t["state"],
                "rev": t["rev"],
            }
            for t in rows
        ]


@app.post("/api/tasks", status_code=201)
def create(draft: Draft):
    task = dict(
        id=uuid4().hex[:16],
        version=1,
        state="draft",
        rev=0,
        draft=draft.model_dump(exclude_none=True),
        candidate=None,
        runs=[],
        votes=[],
    )
    with write() as db:
        db.execute(tasks.insert().values(**task))
        record(db, task, "专家", "创建草稿")
    return task


@app.get("/api/tasks/{task_id}")
def detail(task_id: str):
    with engine.connect() as db:
        return {
            **get_task(db, task_id),
            "assets": related(db, assets, task_id),
            "history": related(db, events, task_id),
        }


@app.put("/api/tasks/{task_id}/draft")
def save_draft(task_id: str, draft: Draft, version: int, role: Role):
    with write() as db:
        task = get_task(db, task_id, version)
        if role != "专家" or task["state"] not in EDITABLE:
            raise HTTPException(409, "当前身份或状态不可编辑草稿")
        task["draft"] = draft.model_dump(exclude_none=True)
        persist(db, task)
        record(db, task, role, "保存草稿")
    return task


@app.post("/api/tasks/{task_id}/advice")
def advice(task_id: str, cmd: Command):
    """Attach model feedback to the saved draft the expert explicitly selected."""
    with engine.connect() as db:
        task = get_task(db, task_id, cmd.version)
    if cmd.role != "专家" or task["state"] not in EDITABLE:
        raise HTTPException(403, "仅可在专家草稿中请求评议")
    if not task["draft"]["question"].strip():
        raise HTTPException(422, "请先独立撰写并保存科研问题")
    try:
        feedback = advisor.review(task["draft"])
    except advisor.AdvisorUnavailable as error:
        raise HTTPException(503, str(error)) from error
    with write() as db:
        task = get_task(db, task_id, cmd.version)
        persist(db, task)
        record(
            db,
            task,
            "评议 Agent",
            "草稿评议",
            feedback["feedback"],
            evidence={**feedback, "draft_version": cmd.version},
        )
    return feedback


@app.post("/api/tasks/{task_id}/implementation")
def implement(task_id: str, cmd: Command):
    """Create a reviewable source commit without executing model-generated code."""
    with engine.connect() as db:
        task = get_task(db, task_id, cmd.version)
        if cmd.role != "工程人员" or task["state"] != "build":
            raise HTTPException(403, "仅可在实现阶段生成候选")
        materials = related(db, assets, task_id)
        notes = [
            e["note"] for e in related(db, events, task_id) if e["action"] == "实现返修"
        ]
    try:
        model, files = advisor.implement(task["draft"], materials, notes)
    except advisor.AdvisorUnavailable as error:
        raise HTTPException(503, str(error)) from error
    with write() as db:
        task = get_task(db, task_id, cmd.version)
        candidate = execution.prepare(
            task_id,
            task["rev"],
            task["version"],
            task["draft"],
            materials,
            task["candidate"],
            generated=files,
        )
        task.update(
            candidate={**candidate, "author_model": model},
            runs=[],
            votes=[],
            state="confirm",
        )
        persist(db, task)
        record(
            db, task, cmd.role, "Agent 生成候选源码", model, evidence=task["candidate"]
        )
    return task


@app.post("/api/tasks/{task_id}/assets", status_code=201)
def upload(
    task_id: str,
    file: UploadFile,
    version: int,
    role: Role,
    kind: Literal["科研数据", "方法文档", "工具源码"],
):
    """Store an immutable local blob and attach its descriptor to this draft."""
    folder = ROOT / "blobs"
    folder.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder) as tmp:
        digest = hashlib.sha256()
        size = 0
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > 32 * 1024 * 1024:
                raise HTTPException(413, "演示版单文件上限为 32 MiB")
            tmp.write(chunk)
            digest.update(chunk)
        tmp.flush()
        item = dict(
            id=uuid4().hex,
            task_id=task_id,
            name=file.filename or "asset",
            kind=kind,
            digest=digest.hexdigest(),
            size=size,
        )
        if kind == "工具源码":
            item["contract"] = describe_tool(
                Path(tmp.name), item["name"], item["digest"]
            )
        with write() as db:
            task = get_task(db, task_id, version)
            if role != "专家" or task["state"] not in EDITABLE:
                raise HTTPException(409, "仅可在专家草稿中附加材料")
            dst = folder / item["digest"]
            if not dst.exists():
                os.link(tmp.name, dst)
            db.execute(assets.insert().values(**item))
            persist(db, task)
            record(db, task, role, "上传材料", item["name"])
    return item


# Allowed source states, demo actor and destination of each business command.
RULES = {
    "check": (EDITABLE, "专家", "checked"),
    "submit": ({"checked"}, "专家", "review"),
    "revise": ({"checked"}, "专家", "revise"),
    "approve": ({"review"}, "领域评审", "build"),
    "decline": ({"review"}, "领域评审", "revise"),
    "prepare": ({"build"}, "工程人员", "confirm"),
    "confirm": ({"confirm"}, "专家", "eval"),
    "review": ({"eval"}, "技术评审", "eval"),
    "run": ({"eval"}, "技术评审", "eval"),
    "science": ({"eval"}, "领域评审", "eval"),
    "technical": ({"eval"}, "技术评审", "eval"),
    "return": ({"eval", "confirm"}, None, "build"),
    "release": ({"eval"}, "维护者", "released"),
}
LABELS = dict(
    check="提交版本并自检",
    submit="送审",
    revise="继续修订",
    approve="立项通过",
    decline="退回提案",
    prepare="生成本地候选",
    confirm="确认产物并送独立评审",
    review="生成候选结构审查",
    run="记录试跑演练",
    science="领域签字",
    technical="技术签字",
    release="登记演示版本",
)
LABELS["return"] = "实现返修"


@app.post("/api/tasks/{task_id}/actions/{action}")
def act(task_id: str, action: str, cmd: Command):
    """Apply a versioned transition and append its evidence in one transaction."""
    if action not in RULES:
        raise HTTPException(404, "未知操作")
    states, role, target = RULES[action]
    with write() as db:
        t = get_task(db, task_id, cmd.version)
        if role and cmd.role != role:
            raise HTTPException(403, "此角色无权执行该动作")
        if t["state"] not in states:
            raise HTTPException(409, "当前状态不支持此动作")
        if action == "return" and cmd.role not in (
            {"专家"} if t["state"] == "confirm" else {"领域评审", "技术评审"}
        ):
            raise HTTPException(403, "当前角色不能返修")
        if (
            action in {"approve", "decline", "return", "science", "technical"}
            and not cmd.note.strip()
        ):
            raise HTTPException(422, "请填写评审依据")
        note = cmd.note.strip()
        snapshot = None
        evidence = None
        if action == "check":
            t["rev"] += 1
            snapshot = {**t["draft"], "assets": related(db, assets, task_id)}
            labels = {
                "domain": "学科",
                "question": "科学问题",
                "method": "方法",
                "rubric": "评分依据",
            }
            missing = [
                label for key, label in labels.items() if not t["draft"][key].strip()
            ]
            if missing:
                target = "revise"
                note = "规则自检：请补充" + "、".join(missing)
            else:
                note = "规则自检通过：问题、方法、评分依据及学科均已填写"
        elif action == "prepare":
            t["candidate"] = execution.prepare(
                task_id,
                t["rev"],
                t["version"],
                t["draft"],
                related(db, assets, task_id),
                t["candidate"],
            )
            t["runs"], t["votes"] = [], []
            evidence = t["candidate"]
        elif action == "confirm":
            if t["candidate"]["kind"] != "reference":
                raise HTTPException(
                    409, "自定义任务已生成源码草案，待接入实现与构建服务后送审"
                )
            if t["candidate"]["checks"] != {"oracle": 1, "wrong": 0, "nop": 0}:
                raise HTTPException(409, "参考解与反例未通过")
            if (
                "sandbox" in t["candidate"]
                and t["candidate"]["sandbox"]["scores"] != t["candidate"]["checks"]
            ):
                raise HTTPException(409, "沙箱与本地评分不一致，请返修")
            note = cmd.note or "专家确认候选的科学口径及参考解报告"
        elif action == "review":
            evidence = execution.review(task_id, t["candidate"]["commit"])
            t["candidate"] = {**t["candidate"], "review": evidence}
            t["votes"] = []
            note = "静态规则核对任务入口与隔离目录"

        elif action == "run":
            trial = {
                "id": uuid4().hex,
                "mode": cmd.mode,
                "engine": "demo",
                "at": now(),
                "commit": t["candidate"]["commit"],
                "reward": None,
                "inputs": ["instruction", "observations"]
                + (["expert_method"] if cmd.mode == "hint" else []),
            }
            evidence = trial
            t["runs"] = [*t["runs"], trial]
            t["votes"] = []
            note = f"{cmd.mode} · 记录输入交接，无模型调用与实测 reward"
        elif action in {"science", "technical"}:
            if (
                not isinstance(t["candidate"]["review"], dict)
                or not t["candidate"]["review"]["passed"]
            ):
                raise HTTPException(409, "需要当前候选的结构审查报告")
            if {r["mode"] for r in t["runs"]} != {"blind", "hint", "cheat"}:
                raise HTTPException(409, "请先完成三组演练")
            if cmd.role in t["votes"]:
                raise HTTPException(409, "此角色已签字")
            t["votes"] = [*t["votes"], cmd.role]
        elif action == "release":
            if set(t["votes"]) != {"领域评审", "技术评审"}:
                raise HTTPException(409, "需要两类评审均签字")
            commit = t["candidate"]["commit"]
            repo = ROOT / "candidates" / task_id / commit
            execution.git(repo, "update-ref", "refs/heads/main", commit)
            execution.git(repo, "update-ref", f"refs/tags/demo-v{t['rev']}", commit)
            evidence = {"commit": commit, "tag": f"demo-v{t['rev']}"}
        t["state"] = target
        persist(db, t)
        record(db, t, cmd.role, LABELS[action], note, snapshot, evidence)
    return t


@app.get("/api/tasks/{task_id}/source")
def source(task_id: str):
    with engine.connect() as db:
        task = get_task(db, task_id)
        if not task["candidate"]:
            raise HTTPException(409, "尚未生成候选")
        content = execution.export_bytes(task, [], [])
    return Response(
        content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{task_id}-candidate.zip"'
        },
    )


@app.get("/api/tasks/{task_id}/export")
def export(task_id: str):
    with engine.connect() as db:
        task = get_task(db, task_id)
        if task["state"] != "released":
            raise HTTPException(409, "仅可导出已登记的演示版本")
        content = execution.export_bytes(
            task, related(db, events, task_id), related(db, assets, task_id)
        )
    return Response(
        content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{task_id}-source.zip"'},
    )


def registered_snapshot(task_id: str) -> Path:
    from .snapshot import publish

    try:
        return publish(task_id, ROOT / "snapshots")
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@app.get("/api/tasks/{task_id}/manifest")
def manifest(task_id: str):
    """Serve the manifest belonging to this registered environment."""
    return FileResponse(
        registered_snapshot(task_id) / "manifest.json", media_type="application/json"
    )


@app.get("/api/tasks/{task_id}/training-index")
def training_index(task_id: str):
    """Download the Parquet row from the same immutable internal snapshot."""
    snapshot = registered_snapshot(task_id)
    return FileResponse(
        snapshot / "training/index.parquet",
        filename=f"{task_id}-{snapshot.name[:12]}.parquet",
        media_type="application/octet-stream",
    )


@app.post("/api/tasks/{task_id}/sandbox")
def verify_container(task_id: str, cmd: Command):
    """Build and run the trusted reference candidate in a pair of local sandboxes."""
    from .sandbox import check

    if cmd.role != "工程人员":
        raise HTTPException(403, "仅工程人员可运行容器验证")
    try:
        return check(task_id, os.getenv("SCIENCE_ENV_CACHED_BASE"), cmd.version)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except (OSError, subprocess.SubprocessError) as error:
        with write() as db:
            task = get_task(db, task_id, cmd.version)
            persist(db, task)
            record(db, task, cmd.role, "容器验证失败", type(error).__name__)
        raise HTTPException(
            503, "容器验证失败，请刷新查看事件，并核对服务端构建日志"
        ) from error


@app.get("/api/tasks/{task_id}/files")
def candidate_files(task_id: str, commit: str, path: str | None = None):
    """Inspect a tracked text file from the current candidate's exact Git tree."""
    with engine.connect() as db:
        candidate = get_task(db, task_id)["candidate"]
    if not candidate or candidate["commit"] != commit:
        raise HTTPException(409, "候选版本已变更，请刷新任务")
    repo = ROOT / "candidates" / task_id / commit
    tree = f"{commit}:workspace/{task_id}"
    result = subprocess.check_output(
        ["git", "-C", repo, "ls-tree", "-rz", "--name-only", tree]
    )
    names = [name.decode() for name in result.split(b"\0") if name]
    if path is None:
        return {"files": names}
    if path not in names:
        raise HTTPException(404, "候选中没有此文件")
    obj = f"{tree}/{path}"
    if int(execution.git(repo, "cat-file", "-s", obj)) > 65536:
        return {"text": None}
    raw = subprocess.check_output(["git", "-C", repo, "show", obj])
    try:
        return {"text": raw.decode()}
    except UnicodeDecodeError:
        return {"text": None}
