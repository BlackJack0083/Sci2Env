"""Review scientific evidence against the proposal rubric, with source citations."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen


try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


RUBRIC_PATH = Path(__file__).resolve().parents[1] / "rubrics/task-proposal.toml"
RUBRIC_BYTES = RUBRIC_PATH.read_bytes()
RUBRIC = tomllib.loads(RUBRIC_BYTES.decode())
CRITERIA = {key: item["label"] for key, item in RUBRIC["criteria"].items()}


def judge_identity():
    """Identify the effective rubric, model deployment and gateway, excluding credentials."""
    return {
        "rubric_sha256": hashlib.sha256(RUBRIC_BYTES).hexdigest(),
        "model": os.environ.get("SCI2ENV_MODEL", ""),
        "model_revision": os.environ.get("SCI2ENV_MODEL_REVISION", ""),
        "gateway_sha256": hashlib.sha256(os.environ.get("SCI2ENV_MODEL_URL", "").encode()).hexdigest(),
    }


@dataclass
class Assessment:
    checks: dict
    passed: bool
    served_model: str


def assess(report):
    """Run the production judge and enforce the material evidence requirements."""
    instruction = "\n".join([
        RUBRIC["role"], RUBRIC["response"],
        *(f"{key} · {item['label']}：{item['guidance']}" for key, item in RUBRIC["criteria"].items()),
    ])
    payload = {"model": os.environ["SCI2ENV_MODEL"], "messages": [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(report, ensure_ascii=False)}]}
    headers = {"Content-Type": "application/json"}
    if key := os.environ.get("SCI2ENV_MODEL_KEY"):
        headers["Authorization"] = f"Bearer {key}"
    req = Request(os.environ["SCI2ENV_MODEL_URL"], data=json.dumps(payload).encode(), headers=headers)
    with urlopen(req, timeout=90) as response:
        result = json.load(response)
    raw = result["choices"][0]["message"]["content"].strip()
    rows = json.loads(raw.removeprefix("```json").removesuffix("```").strip())
    passed = not report.get("issues")
    checks = {}
    for key in CRITERIA:
        row = rows[key]
        if row["status"] not in {"pass", "revise"} or row["source"] not in report["sources"] or not row["finding"].strip():
            raise ValueError(f"Invalid or unsourced finding for {key}")
        if key in {"data", "tools"}:
            if not isinstance(row.get("required"), bool):
                raise ValueError(f"Missing applicability decision for {key}")
            item = report["sources"][row["source"]]
            if key == "data":
                verified = item.get("samples") or (row["source"].startswith("data/") and item.get("sample"))
            else:
                verified = row["source"].startswith("tools/") and item.get("sample")
            if row["required"] and row["status"] == "pass" and not verified:
                row = {**row, "status": "revise", "request":
                       "请在 Node 1 提供可读取的数据及来源。" if key == "data" else
                       "请在 Node 1 提供专用工具的最小调用及预期结果。"}
        if row["status"] == "revise":
            if not row["request"].strip():
                raise ValueError(f"Missing revision request for {key}")
            passed = False
        checks[key] = row
    return Assessment(checks, passed, result.get("model") or "")


def feedback(report):
    """Format the production assessment for the author on GitHub."""
    result = assess(report)
    lines = [f"{CRITERIA[key]} [{row['status']}] · {row['source']}\n{row['finding']} {row.get('request', '')}"
             for key, row in result.checks.items()]
    if result.served_model:
        lines.append(f"网关返回模型：{result.served_model}")
    return result.passed, "\n\n".join(lines)
