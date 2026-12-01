"""Inspect one expert submission at a pinned commit on a read-only CI runner."""

import argparse
import ast
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile


SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
TASK_FILE = re.compile(rf"(tasks/{SLUG}/{SLUG}/{SLUG})/(.+)")
PACKAGE_FILES = {"task.toml", "environment/Dockerfile", "tests/Dockerfile"}
DRAFTS = ("instruction.md", "instruction.docx")


SAMPLE_BYTES = 65536
TEXT_LIMIT = 5000
URL = re.compile(r"https?://[^\s<>()\[\]]+")
TEXT = {".md", ".txt", ".py", ".r", ".sh", ".yml", ".yaml", ".toml"}
MASK_QUERY = re.compile(r"(https?://[^\s?#<>]+)\?[^\s<>)]+")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()


def data_sample(name, raw, partial=False):
    """Parse a bounded sample; distinguish readability from scientific validity."""
    suffix = Path(name).suffix.lower()
    if not raw:
        raise ValueError("空文件")
    if raw.startswith(b"version https://git-lfs.github.com/spec/"):
        raise ValueError("只有 Git LFS 指针，需提供可读取的数据样例")
    if raw.lstrip()[:20].lower().startswith((b"<!doctype html", b"<html")):
        raise ValueError("读到 HTML 页面，请核实下载或登录权限")
    if suffix in {".csv", ".tsv", ".jsonl"}:
        if partial:
            raw = raw.rpartition(b"\n")[0]
        text = raw.decode("utf-8-sig")
        if suffix == ".jsonl":
            rows = [json.loads(line) for line in text.splitlines()[:10] if line.strip()]
            if not rows:
                raise ValueError("缺少可解析记录")
            return f"解析 JSONL 样例 {len(rows)} 条"
        reader = csv.reader(io.StringIO(text), delimiter="\t" if suffix == ".tsv" else ",", strict=True)
        header = next(reader, [])
        if not header or not all(col.strip() for col in header):
            raise ValueError("缺少非空列名")
        count = 0
        for row in reader:
            if len(row) != len(header):
                raise ValueError(f"第 {reader.line_num} 行列数与表头不一致")
            count += 1
        if not count:
            raise ValueError("缺少可解析数据行")
        return f"已解析样例 {count} 行；列名 " + ", ".join(header)[:400]
    if suffix == ".pdb":
        records = raw.rpartition(b"\n")[0] if partial else raw
        atoms = [line for line in records.splitlines() if line.startswith((b"ATOM  ", b"HETATM"))]
        if not atoms:
            raise ValueError("PDB 样例内没有可核验的原子坐标")
        for atom in atoms[:8]:
            for start in (30, 38, 46):
                float(atom[start:start + 8])
        return f"PDB 样例含 {len(atoms)} 条原子记录，已解析前 {min(8, len(atoms))} 条坐标"
    if suffix == ".json" and not partial:
        value = json.loads(raw)
        keys = list(value)[:20] if isinstance(value, dict) else []
        return f"JSON 可解析，顶层类型 {type(value).__name__}，字段 {', '.join(keys)[:400]}"
    if suffix in {".fits", ".fit"}:
        if len(raw) < 2880 or not raw.startswith(b"SIMPLE  ="):
            raise ValueError("FITS 主头或首块无效")
        return "已读取 FITS 主头及首个标准块；未检查全部数据单元"
    raise ValueError("该格式需要专用读取器或可核验的小样例")


def probe_url(url, hosts):
    """Read a public sample only from operator-configured HTTPS origins."""
    def allowed(link):
        u = urlsplit(link)
        return u.scheme == "https" and u.hostname in hosts and not u.username and not u.password and u.port in (None, 443)

    class Redirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not allowed(newurl):
                raise ValueError("重定向地址未获准读取")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    if not allowed(url):
        raise ValueError("该来源未配置只读访问；请提供可读样例或由维护者接入来源")
    req = Request(url, headers={"Range": f"bytes=0-{SAMPLE_BYTES}"})
    with build_opener(Redirect()).open(req, timeout=12) as response:
        raw = response.read(SAMPLE_BYTES + 1)
        partial = len(raw) > SAMPLE_BYTES
        span = response.headers.get("Content-Range")
        if response.status == 206 and span:
            total = span.partition("/")[2]
            partial |= not total.isdigit() or int(total) > len(raw)
    sample = raw[:SAMPLE_BYTES]
    return data_sample(urlsplit(url).path, sample, partial) + f"；抽样字节 SHA256 {hashlib.sha256(sample).hexdigest()}"


def numpy_summary(path):
    """Read public array metadata without loading arrays or deserializing objects."""
    def header(stream):
        if stream.read(6) != b"\x93NUMPY":
            raise ValueError("无效的 NPY 标识")
        version = stream.read(2)
        if len(version) != 2 or version[0] not in {1, 2, 3}:
            raise ValueError("未知的 NPY 版本")
        length = int.from_bytes(stream.read(2 if version[0] == 1 else 4), "little")
        if not 0 < length <= SAMPLE_BYTES:
            raise ValueError("无效的数组头长度")
        fields = ast.literal_eval(stream.read(length).decode("utf-8" if version[0] == 3 else "latin1").strip())
        if not isinstance(fields, dict) or not {"shape", "descr", "fortran_order"} <= fields.keys():
            raise ValueError("数组头缺少 shape/dtype/order")
        return f"{fields['shape']} {fields['descr']}"
    if path.suffix.lower() == ".npy":
        with path.open("rb") as stream:
            return "已读取数组头 " + header(stream)
    with zipfile.ZipFile(path) as archive:
        arrays = [f for f in archive.infolist() if f.filename.endswith(".npy")]
        if not arrays:
            raise ValueError("NPZ 中无数组")
        summaries = []
        for f in arrays[:8]:
            with archive.open(f) as stream:
                summaries.append(f.filename + " " + header(stream))
        return f"NPZ 含 {len(arrays)} 个数组，已读头部 " + ", ".join(summaries)[:800]


def excerpt(path):
    if path.suffix.lower() == ".docx":
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > 4_000_000:
                raise ValueError("Word 正文过大，请提供文本摘要")
            root = ET.fromstring(archive.read(info))
            value = " ".join(el.text or "" for el in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"))
    else:
        with path.open("rb") as file:
            value = file.read(TEXT_LIMIT * 4).decode("utf-8-sig", errors="replace")
    return MASK_QUERY.sub(r"\1?[redacted]", value[:TEXT_LIMIT])


def smoke(root, image, args_in_container):
    """Run the contributor's sample in an isolated disposable container."""
    name = "sci2env-smoke-" + uuid.uuid4().hex
    args = ["docker", "run", "--rm", "--name", name, "--network", "none",
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--user", "65534:65534", "--pids-limit", "64", "--memory", "512m",
            "--cpus", "1", "--tmpfs", "/tmp:rw,size=64m", "--log-driver", "none",
            "--workdir", "/work"]
    for folder in ("data", "tools"):
        if (root / folder).is_dir():
            args.extend(["--mount", f"type=bind,src={root / folder},dst=/work/{folder},readonly"])
    try:
        result = subprocess.run([*args, "--entrypoint", "/bin/sh", image, *args_in_container],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if result.returncode:
            raise ValueError(f"工具样例退出码 {result.returncode}，请核实样例断言、依赖及运行镜像")
    finally:
        subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def tool_example(root, tool_files):
    if "tools/smoke.sh" in tool_files:
        return "tools/smoke.sh", ["/work/tools/smoke.sh"]
    if "tools/README.md" in tool_files:
        doc = excerpt(root / "tools/README.md")
        example = re.search(r"^## 调用示例\s*\n```(?:sh|bash|shell)\n(.+?)\n```\s*\n## 预期输出\s*\n```(?:text)?\n(.*?)\n```", doc, re.MULTILINE | re.DOTALL)
        if example:
            script = 'set -e; /bin/sh -ec "$1" >/tmp/actual; printf "%s\\n" "$2" >/tmp/expected; cmp /tmp/actual /tmp/expected'
            return "tools/README.md", ["-ec", script, "example", example[1], example[2]]
    raise ValueError("请在 tools/README.md 给出最小调用示例及预期输出，或随附 tools/smoke.sh")


def data_urls(name, text):
    if name == "data/download.md":
        return URL.findall(text)
    if name != "instruction.md":
        return []
    links = []
    dataset_section = False
    for line in text.splitlines():
        if line.startswith("#"):
            dataset_section = bool(re.search(r"数据集|输入数据|dataset", line, re.I))
        if dataset_section or re.match(r"^[- *]*(?:数据集|数据下载|dataset)[：:]", line, re.I):
            links.extend(URL.findall(line))
    return links


def material_role(name):
    if name in DRAFTS:
        return "instruction"
    for folder, role in (("solution/expected/", "expected"), ("tests/reference/", "reference"),
                         ("solution/", "solution"), ("tests/", "verification"),
                         ("environment/", "environment"), ("data/", "input"),
                         ("tools/", "tool"), ("authoring/", "authoring")):
        if name.startswith(folder):
            return role
    return "attachment"


def inspect(repo, task, head, hosts, image):
    root = repo / task
    entries = git(repo, "ls-tree", "-rz", f"{head}:{task}").rstrip("\0").split("\0")
    tracked = []
    for entry in entries:
        meta, name = entry.split("\t", 1)
        mode = meta.split()[0]
        if name not in PACKAGE_FILES:
            tracked.append((name, mode))
    report = dict(head=head, task=task, sources={}, issues=[])
    sources, issues = report["sources"], report["issues"]
    # Only regular committed files. Do not follow submitted symlinks or submodules.
    tool_files = []
    count = 0
    core_docs = {*DRAFTS, "environment/env_requirements.md", "solution/solution.md",
                 "tests/verification.md", "data/download.md", "tools/README.md", "authoring/hint.md"}
    for name, mode in sorted(tracked, key=lambda row: (row[0] not in core_docs, row[0])):
        path = root / name
        if mode not in ("100644", "100755") or not path.is_file() or path.resolve() != path:
            issues.append(f"{name}：材料必须是实际文件或受控数据引用")
            continue
        source = sources[name] = {"bytes": path.stat().st_size, "role": material_role(name)}
        suffix = path.suffix.lower()
        try:
            if path.stat().st_size == 0:
                raise ValueError("空文件")
            if name.startswith("tools/"):
                tool_files.append(name)
            if name in {"data/download.md", "instruction.md"}:
                with path.open(encoding="utf-8-sig") as link_file:
                    links = data_urls(name, link_file.read(SAMPLE_BYTES))
                if name == "data/download.md" and not links:
                    raise ValueError("需要可访问的数据地址或实际样例")
                for link in dict.fromkeys(links):
                    try:
                        source.setdefault("samples", []).append(probe_url(link, hosts))
                    except (ValueError, OSError, csv.Error) as error:
                        issues.append(f"{name}：{error if isinstance(error, ValueError) else '无法读取下载样例'}")
                source["excerpt"] = excerpt(path)
                source["excerpt_limited"] = len(source["excerpt"]) >= TEXT_LIMIT
                count += len(source["excerpt"])
            elif suffix == ".txt" and name.startswith("data/"):
                value = excerpt(path)
                if not value.strip():
                    raise ValueError("数据文本为空")
                source["excerpt"] = value[:800]
                source["sample"] = "已读取非空文本样例，领域格式待核对"
            elif suffix in {".npz", ".npy"}:
                source["sample"] = numpy_summary(path)
            elif (name.startswith(("data/", "solution/expected/", "tests/reference/"))
                  and suffix not in TEXT):
                with path.open("rb") as file:
                    raw = file.read(SAMPLE_BYTES)
                source["sample"] = data_sample(name, raw, source["bytes"] > len(raw))
            elif suffix in TEXT or suffix == ".docx" or suffix == ".json":
                value = excerpt(path)
                source["excerpt"] = value[:max(0, 50000-count)]
                count += len(source["excerpt"])
                if len(source["excerpt"]) < len(value) or source["bytes"] > TEXT_LIMIT:
                    source["excerpt_limited"] = True
            else:
                source["scope"] = "文件清单与大小；语义有待核实"
        except (UnicodeError, OSError, ValueError, SyntaxError, KeyError, csv.Error, ET.ParseError, zipfile.BadZipFile) as error:
            issues.append(f"{name}：{str(error)[:250]}")
    for name, source in sources.items():
        if name in DRAFTS:
            # Only check literal packaged data paths. Runtime paths, patterns and output names
            # can be created later; an external input can instead be named in download.md.
            downloads = sources.get("data/download.md", {}).get("excerpt", "")
            for ref in re.findall(r"`(data/[^`\n]+)`", source.get("excerpt", "")):
                if not re.fullmatch(r"data/(?:[\w.-]+/)*[\w.-]+\.[\w-]+", ref):
                    continue
                if ref not in sources and not re.search(r"(?<![\w.-])" + re.escape(ref[5:]) + r"(?![\w.-])", downloads):
                    issues.append(f"{name}：输入 {ref} 缺少对应文件或下载记录")
        if Path(name).suffix.lower() == ".md":
            for link in re.findall(r"\[[^\]]+\]\(([^)\s]+)\)", source.get("excerpt", "")):
                loc = urlsplit(link.strip("<>"))
                if not loc.scheme and loc.path and not loc.path.startswith("/"):
                    target = ((root / name).parent / unquote(loc.path)).resolve()
                    if not target.is_relative_to(root) or not target.exists():
                        issues.append(f"{name}：所引用的相对路径 {loc.path} 缺少可读材料")
    if tool_files:
        try:
            entry, command = tool_example(root, tool_files)
            if issues:
                sources[entry]["scope"] = "材料存在阻塞，工具样例尚未运行"
            else:
                smoke(root, image, command)
                sources[entry]["smoke_passed"] = True
                sources[entry]["sample"] = "隔离运行专家样例，退出码 0；覆盖范围限于该样例"
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            issues.append(f"tools/：{error}")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("base")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    repo = args.repo.resolve()
    head = git(repo, "rev-parse", "HEAD")
    changes = git(repo, "diff", "--no-renames", "--name-only", "-z", args.base + "...HEAD", "--", "tasks")
    tasks = {m[1] for path in changes.split("\0") if (m := TASK_FILE.fullmatch(path))}
    report = {}
    if len(tasks) == 1:
        task = tasks.pop()
        if any((repo / task / draft).is_file() for draft in DRAFTS):
            hosts = set(os.environ.get("SCI2ENV_DATA_HOSTS", "").lower().replace(",", " ").split())
            report = inspect(repo, task, head, hosts, os.environ.get("SCI2ENV_SMOKE_IMAGE") or "python:3.12-slim")
    args.output.write_text(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
