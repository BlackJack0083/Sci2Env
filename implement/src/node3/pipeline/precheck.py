"""``node3 precheck``: the format check that comes before everything else (proposal review included).

It only reads files: the submission is compiled and audited (spec_compiler), and three things are
added that matter for a pull request: symbolic links, files too large for GitHub, and more data files
than the write-back can handle. No expert code runs, nothing is built, no network is used, so it can run
on an untrusted pull request.

Passed means: nothing is left that only the expert can supply. What the project team has to write
itself (a missing grading script, code for a reference solution given in words) is listed, but does
not fail the check, because it is not Markdown and can be added after the approval.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from node3.agents import AgentBackend
from node3.pipeline.archive import COMPARE_LIMIT, GITHUB_FILE_LIMIT, NODE3_FILES, to_pack, too_many
from node3.pipeline.spec_compiler import SpecError, compile_spec, expert_files, load_owned
from node3.profiles import Profile
from node3.schemas import AuditFinding


@dataclass
class Precheck:
    task: str
    findings: list[AuditFinding]

    def _pick(self, severity: str, owner: str | None = None) -> list[AuditFinding]:
        return [f for f in self.findings if f.severity == severity and owner in (None, f.owner)]

    @property
    def passed(self) -> bool:
        return not self._pick("blocker", "expert")

    def markdown(self) -> str:
        must, ours = self._pick("blocker", "expert"), self._pick("blocker", "engineer")
        hints = self._pick("warning")
        L = [f"# 格式检查：{self.task}", "",
             ("**通过**，可以进入下一步。" if self.passed else f"**没通过**：有 {len(must)} 处必须由专家补充或改正。")
             + (f"另有 {len(ours)} 处由项目组补写，不影响通过。" if ours else ""), ""]
        for title, group in (("必须改（专家）", must), ("项目组要做的", ours), ("建议改（不改也能通过）", hints)):
            if group:
                L += [f"## {title}", ""] + [
                    f"{i}. {f.message}（{f.code}{'，项目组处理' if f.severity == 'warning' and f.owner == 'engineer' else ''}）"
                    for i, f in enumerate(group, 1)] + [""]
        return "\n".join(L).rstrip() + "\n"


def _data_findings(root: Path, mine: list[Path]) -> list[AuditFinding]:
    """Too many data files are packed at write-back; say so only where that does not work."""
    environment = root / "environment"
    sizes = {name: [p.stat().st_size for p in mine if p.relative_to(root).parts[0] == name and p.suffix.lower() != ".md"
                    and not (environment / p.relative_to(root)).exists()] for name in ("data", "tools")}
    packed = to_pack({name: len(s) for name, s in sizes.items()}, environment)
    left = sum(len(s) for name, s in sizes.items() if name not in packed) + len(packed)
    out = []
    if too_many(left):
        own = [f"environment/{name}" for name in ("Dockerfile", "data", "tools") if (environment / name).exists()]
        out.append(AuditFinding(code="A54", severity="warning", field="files", owner="engineer",
                                message=f"写回时要改大约 {left + NODE3_FILES} 个文件。达到 {COMPARE_LIMIT} 个后，Sci2Env 会判定批准失效，"
                                        f"所以 node3 会拒绝写回。专家自带了 {'、'.join(own)}，node3 不能替它把数据打包"))
    for name in sorted(packed):
        size = sum(s + 1024 for s in sizes[name])  # a tar adds about 1 KB per file
        if size > GITHUB_FILE_LIMIT:
            out.append(AuditFinding(code="A54", severity="warning", field="files", owner="engineer",
                                    message=f"{name}/ 有 {len(sizes[name])} 个文件，要打成一个包，但包有 {size / 1048576:.0f} MB。"
                                            "单个文件超过 100 MB GitHub 不收，所以 node3 会拒绝写回"))
    return out


def _repository_findings(root: Path) -> list[AuditFinding]:
    out = []
    links = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_symlink())
    if links:
        out.append(AuditFinding(code="A52", severity="blocker", field="files",
                                message=f"不能用快捷方式（符号链接），请换成文件本身：{'、'.join(links[:8])}"))
    owned = load_owned(root)
    mine = [p for p in expert_files(root) if not p.is_symlink()]
    big = [f"{p.relative_to(root).as_posix()}（{p.stat().st_size / 1048576:.0f} MB）" for p in mine
           if p.stat().st_size > GITHUB_FILE_LIMIT]
    if big:
        out.append(AuditFinding(code="A53", severity="blocker", field="files",
                                message=f"单个文件不能超过 100 MB（GitHub 不收）：{'、'.join(big[:8])}。"
                                        "请把下载地址写进 data/download.md，不要放文件本身"))
    if not owned:
        out += _data_findings(root, mine)
    return out


def precheck(task_dir: Path, profile: Profile, backend: AgentBackend | None = None) -> Precheck:
    root = Path(task_dir).resolve()
    findings = _repository_findings(root)
    if any(f.code == "A52" for f in findings):
        return Precheck(root.name, findings)  # a link may point outside the folder: do not read through it
    try:
        findings += compile_spec(root, profile, backend).audit
    except SpecError as exc:
        findings += exc.findings
    return Precheck(root.name, findings)
