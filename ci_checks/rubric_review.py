"""Evaluate Markdown proposals with the Terminal-Bench-Science scientific rubric."""

import argparse
import base64
from contextlib import closing
from html import unescape
from http.client import HTTPException, HTTPSConnection
import ipaddress
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import ssl
import sys
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG = yaml.safe_load((ROOT / ".github/llm-config.yml").read_text())
LLM_CONFIG = CONFIG["proposal_review"]
RUBRIC = (ROOT / "rubrics/task-proposal.md").read_text()
AUTHOR_RUBRIC = (ROOT / "rubrics/author-fit.md").read_text()
DECISIONS = {"Strong Accept", "Accept", "Uncertain", "Reject", "Strong Reject"}


MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES = 20


def detect_image_media_type(data: bytes) -> str | None:
    """Identify the image format from magic bytes. Returns the Anthropic
    media type or None if not a supported format. Source-of-truth check —
    HTTP/Discord-reported content-types have been observed to lie."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[0:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


# Match image references that proposal authors might paste in markdown bodies:
# - markdown:  ![alt](https://...)
# - HTML:      <img src="https://..."> / <img src='https://...'>
# TBS accepts GitHub attachments and HTTPS links with supported image extensions.
_GITHUB_ATTACHMENT_HOSTS = (
    r"github\.com/user-attachments/assets/[A-Za-z0-9-]+"
    r"|user-images\.githubusercontent\.com/[^\s\"'<>)]+"
    r"|private-user-images\.githubusercontent\.com/[^\s\"'<>)]+"
)
_DIRECT_IMAGE_EXT = r"\S+\.(?:png|jpe?g|gif|webp)(?:\?[^\s\"'<>)]*)?"
_IMAGE_URL_PATTERN = (
    rf"https://(?:{_GITHUB_ATTACHMENT_HOSTS}|{_DIRECT_IMAGE_EXT})"
)
_HTML_IMG_RE = re.compile(r"""<img\b[^>]*?\s+src\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))""", re.I)


def extract_image_urls(text: str) -> list[str]:
    """Read embedded images in document order, including Markdown reference definitions."""
    from markdown_it import MarkdownIt

    urls = []
    for token in MarkdownIt("commonmark").parse(text):
        for child in token.children or [token]:
            if child.type == "image":
                urls.append(child.attrs["src"])
            elif child.type in {"html_inline", "html_block"}:
                for match in _HTML_IMG_RE.finditer(child.content):
                    urls.append(unescape(next(value for value in match.groups() if value)))
    return list(dict.fromkeys(urls))


def remote_image(url):
    return re.fullmatch(_IMAGE_URL_PATTERN, url, re.I) is not None


def relative_image(url):
    """Return a decoded file reference; ignore web origins and absolute paths."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    path = unquote(parts.path)
    if not parts.scheme and not parts.netloc and path and not path.startswith("/") and "\x00" not in path:
        return path
    return None


def download_image(url):
    """Read a public HTTPS image without forwarding credentials or following private redirects."""
    for _ in range(6):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
            raise ValueError("expected a public HTTPS image")
        host, port = parsed.hostname, parsed.port or 443
        address = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0]
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise ValueError("image host must have a public address")
        # Connect to the checked address while verifying TLS against the original hostname.
        with closing(HTTPSConnection(host, port, timeout=30)) as conn:
            with socket.create_connection((address, port), timeout=30) as sock:
                conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
                target = parsed.path or "/"
                if parsed.query:
                    target += "?" + parsed.query
                conn.request("GET", target, headers={"User-Agent": "Sci2Env-proposal-review"})
                with conn.getresponse() as response:
                    if response.status in {301, 302, 303, 307, 308} and response.getheader("Location"):
                        url = urljoin(url, response.getheader("Location"))
                        continue
                    if response.status != 200:
                        raise ValueError(f"HTTP {response.status}")
                    return response.read(MAX_IMAGE_BYTES + 1)
    raise ValueError("too many image redirects")


def fetch_image_blocks(sources, read_relative):
    """Build TBS-style inline image inputs in the format expected by Chat Completions."""
    blocks = []
    for src in sources[:MAX_IMAGES]:
        try:
            data = download_image(src) if remote_image(src) else read_relative(src)
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError("image exceeds 5 MiB")
            media_type = detect_image_media_type(data)
            if media_type is None:
                raise ValueError("unsupported image format")
        except (OSError, HTTPException, ValueError) as error:
            # An unavailable illustration should not suppress the text review. Hide URL queries.
            print(f"Skipping proposal image {src.partition('?')[0]!r}: {error}", file=sys.stderr)
            continue
        encoded = base64.standard_b64encode(data).decode("ascii")
        blocks.append({"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{encoded}"}})
    if len(sources) > MAX_IMAGES:
        print(f"Only the first {MAX_IMAGES} embedded images were considered.", file=sys.stderr)
    return blocks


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
        "image_input_version": 1,
        "rubric_sha256": hashlib.sha256((RUBRIC + AUTHOR_RUBRIC).encode()).hexdigest(),
        "model": config["model"],
        "model_revision": config["model_revision"],
        "gateway_sha256": hashlib.sha256(config["endpoint"].encode()).hexdigest(),
    }


AUTHOR_SECTION = re.compile(r"^##[ \t]+Author Information[^\n]*\n?.*?(?=^#{1,2}[ \t]+|\Z)", re.I | re.M | re.S)


def strip_author_info(text: str) -> str:
    """Remove the ## Author Information section from a proposal."""
    return AUTHOR_SECTION.sub("", text).strip()


def extract_author_info(text: str) -> str | None:
    """Return the ## Author Information section verbatim, or None if absent.

    Counterpart to strip_author_info: the task review strips this (author-blind),
    while the separate author-fit pass reads it."""
    m = AUTHOR_SECTION.search(text)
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


def assess(text, image_blocks=None, directory=None):
    """Review the proposal blind, then assess author fit separately when provided."""
    instruction = strip_author_info(text)
    if image_blocks is None:
        sources = []
        for url in extract_image_urls(instruction):
            if remote_image(url):
                sources.append(url)
            elif directory is not None and (path := relative_image(url)):
                sources.append(path)

        def read_local(src):
            path = (directory / src).resolve()
            if not path.is_relative_to(directory.resolve()):
                raise ValueError("outside the proposal directory")
            with path.open("rb") as stream:
                return stream.read(MAX_IMAGE_BYTES + 1)

        image_blocks = fetch_image_blocks(list(dict.fromkeys(sources)), read_local)
    user_content = [*image_blocks, {"type": "text", "text": instruction}] if image_blocks else instruction
    review = call_llm(RUBRIC, user_content)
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
    parser.add_argument("--images", type=Path, help="Image blocks prepared from the pinned PR revision.")
    args = parser.parse_args()
    if args.model:
        os.environ["SCI2ENV_MODEL"] = args.model
    blocks = json.loads(args.images.read_text()) if args.images else None
    print(json.dumps(assess(args.proposal.read_text(), blocks, args.proposal.parent), ensure_ascii=False))
