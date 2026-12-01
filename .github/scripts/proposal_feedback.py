"""Review scientific evidence against the proposal rubric, with source citations."""

from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


import yaml


CONFIG = yaml.safe_load((Path(__file__).resolve().parents[1] / "llm-config.yml").read_text())
LLM_CONFIG = CONFIG["proposal_review"]
RUBRICS = Path(__file__).resolve().parents[2] / "rubrics"
INSTRUCTION = "\n\n".join((RUBRICS / name).read_text(encoding="utf-8") for name in
                          ("proposal-materials.md", "task-proposal.md"))
CRITERIA = {"reference": "专家参考方法与评分依据", "data": "科研数据",
            "tools": "专用工具", "compute": "计算条件"}
SCIENCE_CRITERIA = ("Verifiable", "Well-Specified", "Solvable", "Difficult",
                    "Scientifically Grounded & Interesting", "Scope", "Outcome-Verified")
DECISIONS = {"Strong Reject", "Reject", "Uncertain", "Accept", "Strong Accept"}


def scientific_decision(review):
    """Read the upstream Markdown result and reject incomplete model responses."""
    plain = review.replace("**", "").strip()
    sections = re.split(r"(?m)^##[ \t]+(.+?)[ \t]*$", plain)
    by_title = {title.casefold(): body for title, body in zip(sections[1::2], sections[2::2])}
    for title in SCIENCE_CRITERIA:
        body = by_title.get(title.casefold(), "")
        verdict = re.search(r"(?im)^Judgement:[ \t]*(.+?)[ \t]*$", body)
        if not verdict or verdict[1] not in DECISIONS or not body[:verdict.start()].strip():
            raise ValueError(f"Missing TBS analysis or judgement for {title}")
    for title in ("scientific domain", "problem statement", "final analysis"):
        if not by_title.get(title, "").strip():
            raise ValueError(f"Missing TBS section {title}")
    final = re.search(r"(?im)^Decision-Reason:[ \t]*([^\n]+)\n+Decision:[ \t]*(.+?)\s*\Z", plain)
    if not final or not final[1].strip() or final[2] not in DECISIONS:
        raise ValueError("Invalid TBS final decision")
    return final[2]


def review_model():
    """Resolve repository settings and existing deployment overrides."""
    provider = LLM_CONFIG.get("llm_provider", "lab")
    # An existing full endpoint override belongs to the legacy Sci2Env key.
    endpoint = os.getenv("SCI2ENV_MODEL_URL") or (LLM_CONFIG.get("endpoint") if provider == "lab" else "")
    secret = "SCI2ENV_MODEL_KEY"
    if not endpoint:
        gateway = CONFIG["gateways"][provider]
        if "openai" not in gateway["surfaces"]:
            raise ValueError(f"{provider} does not support Chat Completions")
        base = gateway["base_url"].rstrip("/")
        if base:
            if not urlsplit(base).path:
                base += "/v1"
            endpoint = base + "/chat/completions"
        secret = gateway["api_key_secret"]
    return {
        "model": os.getenv("SCI2ENV_MODEL") or LLM_CONFIG["model"],
        "endpoint": endpoint or "",
        "model_revision": os.getenv("SCI2ENV_MODEL_REVISION") or LLM_CONFIG.get("model_revision", ""),
        "api_key_secret": secret,
    }


def judge_identity():
    """Identify the effective rubric, model deployment and gateway, excluding credentials."""
    config = review_model()
    return {
        "rubric_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
        "model": config["model"],
        "model_revision": config["model_revision"],
        "gateway_sha256": hashlib.sha256(config["endpoint"].encode()).hexdigest(),
    }


@dataclass
class Assessment:
    checks: dict
    passed: bool
    served_model: str
    science_review: str
    decision: str


def assess(report):
    """Run the production judge and enforce the material evidence requirements."""
    config = review_model()
    payload = {"model": config["model"], "messages": [
        {"role": "system", "content": INSTRUCTION},
        {"role": "user", "content": json.dumps(report, ensure_ascii=False)}]}
    headers = {"Content-Type": "application/json"}
    if key := os.getenv("SCI2ENV_REVIEW_API_KEY", os.getenv(config["api_key_secret"], "")):
        headers["Authorization"] = f"Bearer {key}"
    req = Request(config["endpoint"], data=json.dumps(payload).encode(), headers=headers)
    with urlopen(req, timeout=90) as response:
        result = json.load(response)
    raw = result["choices"][0]["message"]["content"].strip()
    review = json.loads(raw.removeprefix("```json").removesuffix("```").strip())
    science = review["science_review"]
    decision = scientific_decision(science)
    rows = review["materials"]
    passed = not report.get("issues") and decision in {"Uncertain", "Accept", "Strong Accept"}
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
                verified = row["source"].startswith("tools/") and item.get("smoke_passed") is True
            if row["required"] and row["status"] == "pass" and not verified:
                row = {**row, "status": "revise", "request":
                       "请在 Node 1 提供可读取的数据及来源。" if key == "data" else
                       "请在 Node 1 提供专用工具的最小调用及预期结果。"}
        if row["status"] == "revise":
            if not row["request"].strip():
                raise ValueError(f"Missing revision request for {key}")
            passed = False
        checks[key] = row
    return Assessment(checks, passed, result.get("model") or "", science, decision)


def feedback(report):
    """Format the production assessment for the author on GitHub."""
    result = assess(report)
    lines = [f"{CRITERIA[key]} [{row['status']}] · {row['source']}\n{row['finding']} {row.get('request', '')}"
             for key, row in result.checks.items()]
    if result.served_model:
        lines.append(f"网关返回模型：{result.served_model}")
    lines.append(result.science_review)
    return result.passed, "\n\n".join(lines)
