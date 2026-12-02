"""Evaluate Markdown proposals with the Terminal-Bench-Science scientific rubric."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG = yaml.safe_load((ROOT / ".github/llm-config.yml").read_text())
LLM_CONFIG = CONFIG["proposal_review"]
RUBRIC = (ROOT / "rubrics/task-proposal.md").read_text()
AUTHOR_RUBRIC = (ROOT / "rubrics/author-fit.md").read_text()
DECISIONS = {"Strong Accept", "Accept", "Uncertain", "Reject", "Strong Reject"}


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
        "rubric_sha256": hashlib.sha256((RUBRIC + AUTHOR_RUBRIC).encode()).hexdigest(),
        "model": config["model"],
        "model_revision": config["model_revision"],
        "gateway_sha256": hashlib.sha256(config["endpoint"].encode()).hexdigest(),
    }


def strip_author_info(text: str) -> str:
    """Remove the ## Author Information section from a proposal."""
    return re.sub(r"(?im)^## Author Information.*?(?=^##|\Z)", "", text, flags=re.DOTALL).strip()


def extract_author_info(text: str) -> str | None:
    """Return the ## Author Information section verbatim, or None if absent.

    Counterpart to strip_author_info: the task review strips this (author-blind),
    while the separate author-fit pass reads it."""
    m = re.search(r"(?im)^## Author Information.*?(?=^##|\Z)", text, flags=re.DOTALL)
    return m.group(0).strip() if m else None


def extract_decision(review_text: str) -> str | None:
    """Extract the final decision from the review text.

    Looks for a line matching ``Decision: <value>`` with optional bold markdown.
    The rubric must instruct the LLM to output this line.  Expected values:
    Strong Reject, Reject, Uncertain, Accept, Strong Accept.
    """
    for line in review_text.strip().splitlines():
        line = line.strip()
        m = re.match(
            r"\*{0,2}Decision:\*{0,2}\s*\*{0,2}(.+?)\*{0,2}\s*$",
            line,
            re.IGNORECASE,
        )
        if m:
            return m.group(1).strip()
    return None


def extract_scientific_domain(review_text: str) -> str | None:
    """Extract ``Domain > Field > Subfield`` from the review's Scientific Domain
    section (the ``**Domain:** / **Field:** / **Subfield:**`` lines)."""
    parts: list[str] = []
    for key in ("Domain", "Field", "Subfield"):
        m = re.search(rf"(?im)^\*{{0,2}}{key}:\*{{0,2}}\s*(.+?)\s*$", review_text)
        if m:
            value = m.group(1).strip().strip("*").strip()
            if value:
                parts.append(value)
    return " > ".join(parts) or None


def _extract_section(review_text: str, *names: str) -> str | None:
    """Return the first non-empty markdown section body matching any of
    ``names`` (stops at the next header or a ``Decision:`` line)."""
    for name in names:
        m = re.search(
            rf"(?ims)^#+\s*{re.escape(name)}\s*\n+(.+?)(?:\n#+\s|\nDecision:|\Z)",
            review_text,
        )
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def extract_summary(review_text: str) -> str | None:
    """The review's Problem Statement section — the one-paragraph task summary."""
    return _extract_section(review_text, "Problem Statement")


def _extract_labeled_line(review_text: str, label: str) -> str | None:
    """Extract the value of a ``<label>: <value>`` line (case-insensitive,
    tolerates bold markdown). Used for the one-line Fit-Reason / COI-Reason."""
    pat = re.compile(
        rf"\*{{0,2}}{re.escape(label)}:\*{{0,2}}\s*\*{{0,2}}(.+?)\*{{0,2}}\s*$",
        re.IGNORECASE,
    )
    for line in review_text.strip().splitlines():
        m = pat.match(line.strip())
        if m:
            return m.group(1).strip()
    return None


def call_llm(system, text):
    config = review_model()
    payload = {"model": config["model"], "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": text}]}
    headers = {"Content-Type": "application/json"}
    if key := os.getenv("SCI2ENV_REVIEW_API_KEY", os.getenv(config["api_key_secret"], "")):
        headers["Authorization"] = f"Bearer {key}"
    request = Request(config["endpoint"], data=json.dumps(payload).encode(), headers=headers)
    with urlopen(request, timeout=90) as response:
        return json.load(response)["choices"][0]["message"]["content"]


def assess(text):
    """Review the proposal blind, then assess author fit separately when provided."""
    review = call_llm(RUBRIC, strip_author_info(text))
    decision = extract_decision(review or "")
    if decision not in DECISIONS:
        raise ValueError("Missing or invalid scientific decision")
    result = {"decision": decision, "decision_reason": _extract_labeled_line(review, "Decision-Reason"),
              "review": review}
    author = extract_author_info(text)
    if author:
        context = "\n\n".join(filter(None, [extract_scientific_domain(review), extract_summary(review), author]))
        try:
            fit_review = call_llm(AUTHOR_RUBRIC, context)
            if not fit_review:
                raise ValueError("Empty author-fit response")
            result.update(author_fit_review=fit_review,
                          author_fit=_extract_labeled_line(fit_review, "Author-Fit"),
                          author_fit_reason=_extract_labeled_line(fit_review, "Fit-Reason"),
                          coi=_extract_labeled_line(fit_review, "COI"),
                          coi_reason=_extract_labeled_line(fit_review, "COI-Reason"))
        except (ValueError, KeyError, OSError, TypeError, IndexError):
            result["author_fit_review"] = "作者匹配度评估未完成。"
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proposal", type=Path)
    parser.add_argument("--model", help="Use this model on the configured gateway for this run.")
    args = parser.parse_args()
    if args.model:
        os.environ["SCI2ENV_MODEL"] = args.model
    print(json.dumps(assess(args.proposal.read_text()), ensure_ascii=False))
