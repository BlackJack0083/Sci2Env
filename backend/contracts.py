"""Describe submitted Python tools without importing or executing their code."""

import ast
from pathlib import Path


def describe_tool(path: Path, filename: str, digest: str) -> dict:
    """Extract public function signatures for expert and sandbox review.

    Args:
        path: Temporary file containing the original submission.
        filename: Expert-supplied name of the tool.
        digest: SHA-256 of the original bytes.

    Returns:
        A versioned descriptor with a separate runtime-validation status.
    """
    result = dict(schema_version=1, source_sha256=digest, runtime_status="待沙箱验证")
    if Path(filename).suffix.lower() != ".py" or path.stat().st_size > 128 * 1024:
        return dict(result, status="需补充入口说明")
    try:
        tree = ast.parse(path.read_bytes(), filename="tool.py")
    except (SyntaxError, ValueError, RecursionError):
        return dict(result, status="无法解析 Python 源码")
    functions = [
        {"name": node.name, "signature": ast.unparse(node.args)}
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not node.name.startswith("_")
    ]
    return dict(
        result, functions=functions, status="待确认" if functions else "需补充入口说明"
    )
