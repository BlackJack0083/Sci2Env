"""Model-assisted proposal review and candidate authoring."""

import json
import os

import httpx

PACKAGE_FILES = (
    "instruction.md",
    "task.toml",
    "environment/Dockerfile",
    "solution/solve.sh",
    "tests/Dockerfile",
    "tests/test.sh",
)


class AdvisorUnavailable(RuntimeError):
    """A model gateway is missing or returned unusable output."""


def complete(model_variable: str, system: str, material: dict) -> tuple[str, str]:
    """Send selected material to the configured gateway and return model and text."""
    base = os.getenv("SCIENCE_ENV_MODEL_BASE_URL")
    model = os.getenv(model_variable)
    if not base or not model:
        raise AdvisorUnavailable("尚未配置此步骤的模型网关")
    headers = {}
    key = os.getenv("SCIENCE_ENV_MODEL_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(material, ensure_ascii=False)},
    ]
    try:
        response = httpx.post(
            base.rstrip("/") + "/chat/completions",
            headers=headers,
            json={"model": model, "messages": messages},
            timeout=90,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty completion")
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
        raise AdvisorUnavailable("模型网关未返回可用结果，请检查配置或重试") from error
    return model, content.strip()


def review(draft: dict) -> dict:
    """Return feedback separately so that only the expert can edit the proposal."""
    model, feedback = complete(
        "SCIENCE_ENV_REVIEW_MODEL",
        "你是科研提案的评议助手。只提出最多五条供专家核对的问题，关注输入、可复现性和评分口径。"
        "禁止代写正文、参考答案或替专家决策。",
        draft,
    )
    return {"model": model, "feedback": feedback}


def implement(
    draft: dict, materials: list[dict], feedback: list[str]
) -> tuple[str, dict[str, str]]:
    """Generate an allowlisted source tree for subsequent inspection in isolation."""
    model, content = complete(
        "SCIENCE_ENV_IMPLEMENT_MODEL",
        "根据已批准的科学提案和返修意见起草 Harbor 任务包。仅返回一个 JSON 对象，键必须恰为 "
        + ", ".join(PACKAGE_FILES)
        + "，值为各文件的完整文本。solver 镜像严禁包含评分器和参考解。"
        "评分脚本从 /logs/artifacts 读解题输出，在 /logs/verifier/reward.txt 写数值。"
        "材料描述只包含元数据，不能假设已经取得材料。不得虚构实测结果。",
        {"proposal": draft, "materials": materials, "revision_requests": feedback},
    )
    try:
        files = json.loads(content)
        if not isinstance(files, dict) or files.keys() != set(PACKAGE_FILES):
            raise ValueError("unexpected package layout")
        if not all(isinstance(body, str) and body.strip() for body in files.values()):
            raise ValueError("empty source file")
    except ValueError as error:
        raise AdvisorUnavailable("实现模型未返回六个约定文件，请重新生成") from error
    return model, files
