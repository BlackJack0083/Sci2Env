"""Regression tests for proposal revisions, candidate identity and demo hand-off."""

import hashlib
import io
import json
from zipfile import ZipFile

import pyarrow.parquet as pq

from backend import advisor, execution
from backend.snapshot import publish
from backend.storage import ROOT


class Workflow:
    def __init__(self, client, draft):
        self.client = client
        response = client.post("/api/tasks", json=draft)
        assert response.status_code == 201
        self.path = "/api/tasks/" + response.json()["id"]
        self.reload()

    def reload(self):
        self.task = self.client.get(self.path).json()

    def act(self, action, role, *, mode="blind", note="", status=200):
        result = self.client.post(
            f"{self.path}/actions/{action}",
            json={
                "version": self.task["version"],
                "role": role,
                "mode": mode,
                "note": note,
            },
        )
        assert result.status_code == status, result.text
        self.reload()

    def approve(self):
        self.act("check", "专家")
        self.act("submit", "专家")
        self.act("approve", "领域评审", note="可独立验证")
        self.act("prepare", "工程人员")


def test_signed_revision_roundtrip(client, tmp_path):
    flow = Workflow(client, execution.SAMPLE)
    flow.approve()
    first = flow.task["candidate"]["commit"]
    assert flow.task["candidate"]["checks"] == {"oracle": 1, "wrong": 0, "nop": 0}
    assert client.get(flow.path + "/export").status_code == 409
    assert client.get(flow.path + "/source").status_code == 200
    flow.act("confirm", "专家")
    flow.act("release", "维护者", status=409)
    flow.act("return", "技术评审", note="复核评分说明")
    flow.act("prepare", "工程人员")
    commit = flow.task["candidate"]["commit"]
    repo = ROOT / "candidates" / flow.task["id"] / commit
    assert execution.git(repo, "rev-parse", "HEAD^") == first

    flow.act("confirm", "专家")
    flow.act("technical", "技术评审", note="通过", status=409)
    for mode in ("blind", "hint", "cheat"):
        flow.act("run", "技术评审", mode=mode)
    flow.act("review", "技术评审")
    assert flow.task["candidate"]["review"]["passed"]
    flow.act("science", "领域评审", note="科学口径一致")
    flow.act("science", "领域评审", note="重复", status=409)
    flow.act("technical", "技术评审", note="已核对候选提交")
    flow.act("release", "维护者")

    assert execution.git(repo, "rev-parse", "main") == commit
    assert execution.git(repo, "rev-parse", "demo-v1") == commit
    task_id = flow.task["id"]
    row = lambda text: json.loads(text)
    with ZipFile(io.BytesIO(client.get(flow.path + "/export").content)) as bundle:
        manifest = row(bundle.read("manifest.json"))
        assert manifest["version"] == commit and manifest["demo_only"]
        for name, digest in manifest["files"].items():
            assert hashlib.sha256(bundle.read(name)).hexdigest() == digest
        evidence = row(bundle.read("evidence.json"))
        assert len(evidence["runs"]) == 3 and all(
            r["reward"] is None for r in evidence["runs"]
        )
        assert any(
            h["commit_id"] == first and h["evidence"] for h in evidence["history"]
        )
    downloaded = client.get(flow.path + "/training-index")
    assert downloaded.status_code == 200
    assert (
        pq.read_table(io.BytesIO(downloaded.content)).to_pylist()[0]["version"]
        == commit
    )
    snapshot = publish(task_id, tmp_path)
    assert publish(task_id, tmp_path) == snapshot
    sample = pq.read_table(snapshot / "training/index.parquet").to_pylist()[0]
    assert sample["version"] == commit and sample["image_digest"] is None
    assert (snapshot / sample["instruction_path"]).is_file()
    assert (snapshot / sample["verifier_path"]).is_file()
    assert (
        row((snapshot / "jsonl/index.jsonl").read_text())["workspace_path"]
        == sample["workspace_path"]
    )


def test_custom_tool_revision_and_unconfigured_agent(client, monkeypatch):
    flow = Workflow(client, dict(title="定标题"))
    flow.act("approve", "专家", status=403)
    flow.act("check", "专家")
    assert flow.task["state"] == "revise"
    assert flow.task["history"][-1]["snapshot"]["title"] == "定标题"
    version = flow.task["version"]

    def save(v):
        return client.put(
            flow.path + "/draft",
            params=dict(version=v, role="专家"),
            json=execution.SAMPLE,
        )

    assert save(version).status_code == 200 and save(version).status_code == 409
    flow.reload()
    monkeypatch.delenv("SCIENCE_ENV_MODEL_BASE_URL", raising=False)
    params = {"role": "专家", "version": flow.task["version"]}
    assert client.post(flow.path + "/advice", json=params).status_code == 503
    monkeypatch.setattr(
        advisor, "review", lambda draft: dict(model="test", feedback="请说明输入量纲")
    )
    assert client.post(flow.path + "/advice", json=params).status_code == 200
    flow.reload()
    assert flow.task["draft"] == execution.SAMPLE
    assert flow.task["history"][-1]["note"] == "请说明输入量纲"
    response = client.post(
        flow.path + "/assets",
        params=dict(version=flow.task["version"], role="专家", kind="工具源码"),
        files={
            "file": ("metrics.py", b"raise RuntimeError()\ndef mean(x): return x\n")
        },
    )
    assert response.status_code == 201
    assert response.json()["contract"]["functions"] == [
        {"name": "mean", "signature": "x"}
    ]
    flow.reload()
    flow.act("check", "专家")
    flow.act("submit", "专家")
    flow.act("decline", "领域评审", note="补交原始数据")
    flow.approve()
    assert flow.task["rev"] == 3 and flow.task["candidate"]["kind"] == "scaffold"
    flow.act("confirm", "专家", status=409)
    assert client.get(flow.path + "/export").status_code == 409


def test_model_candidate_is_committed_but_never_run(client, monkeypatch):
    flow = Workflow(client, dict(execution.SAMPLE, title="自定义方案"))
    flow.act("check", "专家")
    flow.act("submit", "专家")
    flow.act("approve", "领域评审", note="评审通过")
    marker = ROOT / "should-never-run"
    files = {name: "example" for name in advisor.PACKAGE_FILES}
    files["solution/solve.sh"] = f"touch {marker}"
    monkeypatch.setattr(
        advisor, "complete", lambda *args: ("fixture-model", json.dumps(files))
    )
    params = {"version": flow.task["version"], "role": "工程人员"}
    result = client.post(flow.path + "/implementation", json=params)
    assert (
        result.status_code == 200 and result.json()["candidate"]["kind"] == "generated"
    )
    assert not marker.exists()
    flow.reload()
    flow.act("confirm", "专家", status=409)
    flow.act("return", "专家", note="方法复核")
    monkeypatch.setattr(
        advisor, "complete", lambda *args: ("fixture-model", '{"../x":"text"}')
    )
    params["version"] = flow.task["version"]
    assert client.post(flow.path + "/implementation", json=params).status_code == 503
    flow.reload()
    assert flow.task["state"] == "build"


def test_sandbox_failure_preserves_candidate(client, monkeypatch):
    import subprocess
    from backend import sandbox

    flow = Workflow(client, execution.SAMPLE)
    flow.approve()
    commit = flow.task["candidate"]["commit"]

    def unavailable(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "docker")

    monkeypatch.setattr(sandbox, "docker", unavailable)
    result = client.post(
        flow.path + "/sandbox",
        json={"role": "工程人员", "version": flow.task["version"]},
    )
    assert result.status_code == 503
    flow.reload()
    assert (
        flow.task["state"] == "confirm" and flow.task["candidate"]["commit"] == commit
    )
    assert "sandbox" not in flow.task["candidate"]
    assert flow.task["history"][-1]["action"] == "容器验证失败"


def test_workbench_projections_and_source_reader(client):
    flow = Workflow(client, {**execution.SAMPLE, "resources": "CPU 1 核"})
    flow.approve()
    summary = next(
        row
        for row in client.get("/api/workspace").json()["tasks"]
        if row["id"] == flow.task["id"]
    )
    assert summary["resources"] == "CPU 1 核" and summary["state"] == "confirm"
    commit = flow.task["candidate"]["commit"]
    url = flow.path + "/files"
    assert "tests/test.sh" in client.get(url, params={"commit": commit}).json()["files"]
    assert (
        "reward"
        in client.get(url, params={"commit": commit, "path": "tests/test.sh"}).json()[
            "text"
        ]
    )
    assert (
        client.get(
            url, params={"commit": commit, "path": "../proposal.json"}
        ).status_code
        == 404
    )
    assert client.get(url, params={"commit": "outdated"}).status_code == 409
    assert client.get(flow.path + "/manifest").status_code == 409
