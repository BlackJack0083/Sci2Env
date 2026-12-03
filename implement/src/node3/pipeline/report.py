"""Stage 5 - ReportGenerator: GateReport -> plain-language Chinese report + gate_report.json.

The report is written for the submitting scientist first (sections 1-5) and the platform
engineer second (section 6). Host / dry-run results are never described as isolation-verified.
It is written next to run.json in ``<out>/runs/<slug>/``, never into the task directory: in
Sci2Env a new .md file there would void the proposal approval.
"""

from __future__ import annotations

import json
from pathlib import Path

from node3.profiles import Profile
from node3.schemas import GateReport, TaskSpecIR
from node3.schemas.gate_report import REASON_CHARS

VERDICT_TEXT = {
    "VERIFIED": "✅ 已验证：全部门禁都在 docker 隔离环境中通过，任务包可以进入评测与训练。",
    "VERIFIED_PENDING_SANDBOX": "🟡 待沙箱复核：能运行的门禁全部通过，但部分门禁不是在 docker 隔离环境中运行的"
                                "（host 或 dry-run），需在有 docker 的机器上复跑后才算最终通过。",
    "NEEDS_EXPERT": "🔬 需要专家决定：任务在科学或验收口径上存在问题，见第 5 节的问题单。",
    "NEEDS_ENGINEER": "🛠 需要工程处理：流水线或任务包存在工程问题，见第 5 节和第 6 节。",
}
STATUS_ICON = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌", "SKIPPED": "⏭", "ERROR": "💥"}
MODE_TEXT = {"static": "静态", "host": "host，无隔离", "docker": "docker", "dry-run": "dry-run，未执行"}
GATE_TEXT = {"static_check": "G1 静态检查", "fixture_check": "G2 正反例", "build": "G3 镜像构建", "oracle": "G4 参考解",
             "nop": "G5 空交付", "determinism": "G6 可复现", "verifier_output": "G7 reward 文件"}
KIND_TEXT = {"contract": "输出格式", "key_set": "条目齐全", "quantity": "数值精度"}


def _esc(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


DOCKER_HOSTS = {"ssh": "（另一台机器上的 Docker）", "e2b": "（E2B 沙箱里的 Docker）"}


def render_report(rep: GateReport, ir: TaskSpecIR | None, profile: Profile) -> str:
    where = f"`{rep.sandbox}`" + DOCKER_HOSTS.get(rep.docker_host, "")
    L: list[str] = ([f"<!-- {profile.canary} -->"] if profile.canary else []) + [
        f"# 验证报告：{rep.task}", "",
        f"> 档位 `{rep.profile}` · 沙箱 {where} · 生成于 {rep.created_at} · node3 {rep.node3_version}", ""]

    # 1. verdict
    L += ["## 1. 结论", "", VERDICT_TEXT[rep.verdict], ""]
    fails = [g for g in rep.gates if g.status in ("FAIL", "ERROR")]
    if fails:
        L += ["未通过的门禁：" + "；".join(f"{GATE_TEXT.get(g.gate, g.gate)}（{g.summary}）" for g in fails), ""]
    if rep.model:
        roles = {"track_a": "参考解", "track_b": "评分脚本", "examples": "核对评分用的样例", "environment": "软件版本"}
        wrote = "、".join(roles[r] for r in rep.model.get("wrote", []) if r in roles)
        L += [f"用到的模型：`{rep.model.get('name')}`" + (f"（版本 {rep.model['revision']}）" if rep.model.get("revision") else "")
              + f"，请求 {rep.model.get('calls', 0)} 次。" + (f"模型写的内容：{wrote}。" if wrote else "这道题没有需要模型写的内容。"), ""]
    soft = [g for g in rep.gates if g.mode in ("host", "dry-run") and g.status != "SKIPPED"]
    if soft and rep.verdict != "VERIFIED":
        L += ["以下门禁不是在 docker 隔离环境中运行的，结果只说明逻辑正确，不能证明隔离有效：" +
              "、".join(f"{GATE_TEXT.get(g.gate, g.gate)}（{MODE_TEXT[g.mode]}）" for g in soft), ""]

    # 2. what the task tests
    if ir is not None:
        L += ["## 2. 这道题考什么", "", f"**{ir.meta.title}**（{ir.meta.domain} / {ir.meta.field}"
              + (f" · {ir.meta.subfield}" if ir.meta.subfield else "") + "）", "", ir.meta.description, ""]
        for art in ir.deliverables.artifacts:
            L.append(f"- 交付物：`{art.path}`" + (f"（列：{', '.join(c.name for c in art.columns)}；以 {' + '.join(art.key)} 为键）"
                                                 if art.format == "csv" else ""))
        L += [f"- 做题时限：{int(ir.deliverables.agent_timeout_sec)} 秒；做题阶段网络："
              f"{'开放' if ir.environment.agent_network == 'public' else '关闭'}；评分阶段网络：关闭", ""]
        if ir.meta.difficulty_md:
            L += ["难点（专家原话）：", "", "> " + ir.meta.difficulty_md.strip().replace("\n", "\n> "), ""]

        # 3. how it is graded
        L += ["## 3. 怎么判分", "", "评分在一个**全新的、断网的**容器里进行，只能看到交付物本身。", ""]
        script = ir.acceptance.script
        if script is not None and script.generated:
            L += [f"由模型按 `tests/verification.md` 写的评分脚本判分：{'、'.join(f'`{f}`' for f in script.files)}。"
                  "每个测试对应验收标准里的一个得分项，分值照验收标准；交付文件齐全、所有测试都通过得 1 分，"
                  "否则得通过的那些测试的分值之和。它和模型另外写的样例互相核对过（见第 4 节）。", ""]
        elif script is not None and script.kind == "pytest":
            L += [f"由任务自带的评分脚本判分：{'、'.join(f'`{f}`' for f in script.files)}（node3 原样运行，不改动）。"
                  "交付文件齐全、所有测试都通过得 1 分，否则 0 分。", ""]
        elif script is not None:
            L += ["由任务自带的 `tests/test.sh` 判分（node3 原样运行，不改动），分数由它自己写出。", ""]
        else:
            L += ["以下允许误差只给出题专家和审核人看，不会出现在题面里。", "", "| 检查 | 含义 | 允许误差 | 理由 |", "|---|---|---|---|"]
            for c in ir.acceptance.checks:
                tol = c.tolerance.describe("zh") if c.tolerance else "-"
                L.append(f"| `{c.id}` | {KIND_TEXT[c.kind]}：{_esc(c.description)} | {_esc(tol)} | {_esc(c.rationale or '-')} |")
            L += ["", "全部检查通过才算通过（reward = 1）。" + (
                f"未通过时给出 0 到 {ir.acceptance.partial_cap} 之间的部分分：格式不合格为 0；"
                "否则按条目覆盖率与各条目误差打分，误差在允许范围内记满分，误差达到“组中位数”这一平凡基线时记 0。"
                if profile.reward_mode == "structured" else "本档只有 0 / 1 两种 reward。"), ""]

    # 4. evidence
    L += ["## 4. 证据", ""]
    g4 = rep.gate("oracle")
    if g4 and g4.evidence.get("margins"):
        L += ["**参考解的余量**（误差 ÷ 允许误差，越小越稳；> 1 即不通过）：", "", "| 检查 | 条目数 | 最差条目 | 最差 ×允许误差 |",
              "|---|---|---|---|"]
        for cid, m in g4.evidence["margins"].items():
            r = f"{m['max_ratio']:.3f}×" if m["max_ratio"] is not None else "-"
            L.append(f"| `{cid}` | {m['n']} | {m['worst_key'] or '-'} | {r} |")
        L.append("")
    g5 = rep.gate("nop")
    if g5 and g5.status != "SKIPPED":
        L += [f"**空交付**：{STATUS_ICON[g5.status]} {g5.summary}", ""]
    g2 = rep.gate("fixture_check")
    if g2 and g2.evidence.get("matrix"):
        by_script = ir is not None and ir.acceptance.mode == "script"
        L += ["**正反例**（" + ("做错的样例必须判不通过" if by_script else "做错的样例必须恰好被指定的检查拦下") + "）：", "",
              "| 样例 | 来源 | 预期 | 应由谁拦下 | 实际没通过的检查 | reward | 结果 |", "|---|---|---|---|---|---|---|"]
        for r in g2.evidence["matrix"]:
            source = "模型" if str(r["id"]).startswith("node3_") else "自动" if r["auto"] else "专家"
            expect = f"reward = {r['want']:g}" if r.get("want") is not None else r["expect"]
            L.append(f"| `{r['id']}` | {source} | {expect} | "
                     f"{', '.join(r.get('caught_by') or []) or '-'} | {', '.join(r.get('failed') or []) or '-'} | "
                     f"{r.get('reward')} | {'✅' if r['ok'] else '❌ ' + _esc(r['note'])} |")
        L.append("")
        for w in g2.evidence.get("warnings", []):
            L.append(f"- ⚠️ {w}")
        L += ["", f"同一份答案评两次，结果{'一致' if g2.evidence.get('grader_repeat_identical') else '**不一致**'}。", ""]
    g6 = rep.gate("determinism")
    if g6 and g6.status != "SKIPPED":
        L += [f"**可复现**：{STATUS_ICON[g6.status]} {g6.summary}", ""]
    if rep.audit:
        L += ["**提交内容检查**：", ""] + [
            f"- {'⛔' if a.severity == 'blocker' else '⚠️'} [{a.code}] {a.message}{'（项目组处理）' if a.owner == 'engineer' else ''}"
            for a in rep.audit] + [""]

    # 5. decisions
    L += ["## 5. 需要您决定的问题", ""]
    if not rep.tickets:
        L += ["无。", ""]
    for t in rep.tickets:
        who = "出题专家" if t.audience == "expert" else "平台工程"
        L += [f"### {t.id} · {t.title}（{who}）", "", t.question, ""]
        # the question already lists the short reasons; only what did not fit there is shown again in full
        L += [f"- 证据：{_esc(e)[:1500]}" for e in t.evidence if len(" ".join(e.split())) > REASON_CHARS]
        if t.options:
            L += ["", "可选处理：" + "；".join(t.options)]
        L.append("")

    # 6. engineering appendix
    L += ["## 6. 工程附录", "", "| 门禁 | 状态 | 模式 | 用时 | 摘要 |", "|---|---|---|---|---|"]
    for g in rep.gates:
        L.append(f"| {GATE_TEXT.get(g.gate, g.gate)} | {STATUS_ICON[g.status]} {g.status} | {MODE_TEXT[g.mode]} | "
                 f"{g.duration_s:.1f}s | {_esc(g.summary)} |")
    L.append("")
    g1 = rep.gate("static_check")
    if g1 and g1.findings:
        L += ["静态检查发现："] + [f"- `{f.level}` [{f.rule_id}] {_esc(f.message)}" for f in g1.findings] + [""]
    if rep.repairs:
        L += ["修复记录：", "", "| # | 门禁 | 修复器 | 结果 | 改动文件 | 说明 |", "|---|---|---|---|---|---|"]
        for r in rep.repairs:
            L.append(f"| {r.attempt} | {r.gate} | {r.fixer} | {r.outcome} | {', '.join(r.files_changed) or '-'} | {_esc(r.note)} |")
        L.append("")
    if rep.kept:
        L += ["专家自带、原样沿用的文件：" + "、".join(f"`{f}`" for f in rep.kept), ""]
    if rep.packed:
        L += ["数据文件太多，一个个复制会超过 Sci2Env 的 300 个上限，所以打成了包：" + "、".join(f"`{f}`" for f in rep.packed)
              + "。解题者看到的文件和位置不变；包里和原文件夹是否一致，由静态检查 data-archive 逐个核对。", ""]
    wb = next((s for s in rep.stages if s.stage == "WriteBack"), None)
    if rep.task_dir and wb:
        done = [f for f in rep.written_back if not f.startswith("-")]
        gone = [f[1:] for f in rep.written_back if f.startswith("-")]
        if wb.status == "skipped":
            text = f"未写回（{_esc(wb.detail)}），任务目录未改动。"
        elif wb.status != "ok":
            text = f"写回没有完成（{_esc(wb.detail)}），详见第 5 节。"
        elif rep.written_back:
            text = f"写入或更新 {len(done)} 个文件，删除 {len(gone)} 个过期生成文件；所有 .md 文件未改动。"
        else:
            text = "任务目录中的生成文件已与验证通过的版本一致，无需提交。"
        L += [f"写回 `{rep.task_dir}`：{text}", ""]
        L += [f"- `{f}`" for f in done] + [f"- 删除 `{f}`" for f in gone] + ([""] if rep.written_back else [])
    L += ["阶段：" + " → ".join(f"{s.stage}({s.status})" for s in rep.stages), "",
          f"- IR 哈希：`{rep.ir_hash}`", f"- 任务包哈希（可执行面）：`{rep.package_hash}`", f"- 任务包：`{rep.package_dir}`", ""]
    g3 = rep.gate("build")
    cmds = (g3.commands if g3 else []) + ((g4.commands if g4 else [])[:8])
    if cmds:
        L += ["复现命令（节选）：", "", "```bash"] + cmds + ["```", ""]
    return "\n".join(L).rstrip() + "\n"


def redact(text: str, site_config: dict[str, str] | None) -> str:
    """Replace site-specific values (private mirrors, hosts) with ${KEY}: the evidence travels with the
    package, so it must not carry the infrastructure it happened to be verified on."""
    for key, value in sorted((site_config or {}).items(), key=lambda kv: -len(kv[1] or "")):
        if value and len(value) >= 6:
            text = text.replace(value, "${%s}" % key)
    return text


def write_reports(rep: GateReport, ir: TaskSpecIR | None, profile: Profile, out_dir: Path,
                  site_config: dict[str, str] | None = None) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md = out_dir / "verification_report.md"
    js = out_dir / "gate_report.json"
    md.write_text(redact(render_report(rep, ir, profile), site_config), encoding="utf-8")
    js.write_text(redact(json.dumps(rep.model_dump(mode="json"), indent=2, ensure_ascii=False), site_config) + "\n",
                  encoding="utf-8")
    return md, js
