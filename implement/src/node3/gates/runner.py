"""Stage 4 - GateRunner: G1..G7 from cheap to expensive, failure routing and tiered repair."""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError

from node3.agents import AgentBackend, MockBackend
from node3.gates.fixtures import FixtureCase, build_cases, free_instances, judge
from node3.gates.repair import FIXERS, RepairBudget, guarded, signature
from node3.gates.sandbox import Executor, VerifierRun
from node3.gates.static_check import run_static_check
from node3.pipeline.generate import generated
from node3.pipeline.names import COMPILED_IR
from node3.pipeline.synthesizer import read_manifest
from node3.profiles import Profile
from node3.schemas import GateResult, HumanTicket, RepairAttempt, RewardOutput, TaskSpecIR, ask

GATE_NAMES = {"G1": "static_check", "G2": "fixture_check", "G3": "build", "G4": "oracle", "G5": "nop",
              "G6": "determinism", "G7": "verifier_output"}


@dataclass
class GateOutcome:
    gates: list[GateResult] = field(default_factory=list)
    repairs: list[RepairAttempt] = field(default_factory=list)
    tickets: list[HumanTicket] = field(default_factory=list)


def load_ir(pkg: Path) -> TaskSpecIR | None:
    p = pkg / COMPILED_IR
    if not p.is_file():
        return None
    try:
        return TaskSpecIR.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")))
    except (ValidationError, yaml.YAMLError):
        return None


def _reward(run: VerifierRun) -> float | None:
    """The reward as Harbor reads it: reward.json first (numbers only), then reward.txt."""
    try:
        if "reward.json" in run.files:
            data = json.loads(run.files["reward.json"])
            values = data if isinstance(data, dict) else {"reward": data}
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values.values()):
                return None
            value = float(values["reward"])
        else:
            value = float(run.files["reward.txt"])
    except (KeyError, TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _result_text(run: VerifierRun) -> str | None:
    """The grading result as text, to compare two runs."""
    return next((run.files[n] for n in ("reward-details.json", "reward.json", "reward.txt") if n in run.files), None)


def _sha(path: Path | None) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path is not None and path.is_file() else None


class GateRunner:
    def __init__(self, pkg: Path, profile: Profile, executor: Executor, backend: AgentBackend | None = None,
                 ir: TaskSpecIR | None = None, budget: RepairBudget | None = None):
        self.pkg = Path(pkg)
        self.profile = profile
        self.ex = executor
        self.backend = backend or MockBackend()
        self.ir = ir or load_ir(self.pkg)
        self.budget = budget or RepairBudget()
        self.out = GateOutcome()
        self.runs: dict[str, VerifierRun] = {}
        self.oracle_artifacts: dict[str, Path | None] = {}

    # ------------------------------------------------------------------ helpers
    def _ticket(self, audience: str, title: str, question: str, evidence: list[str], options: list[str]) -> None:
        tid = f"T{len(self.out.tickets) + 1:02d}"
        self.out.tickets.append(HumanTicket(id=tid, audience=audience, title=title, question=ask(question, evidence),
                                            evidence=evidence[:12], options=options))

    def _add(self, g: GateResult) -> GateResult:
        self.out.gates.append(g)
        return g

    def _skip(self, gate: str, why: str, mode: str | None = None) -> GateResult:
        return self._add(GateResult(gate=gate, status="SKIPPED", mode=mode or self.ex.mode, summary=why))

    @property
    def _by_script(self) -> bool:
        return self.ir is not None and self.ir.acceptance.mode == "script"

    def _written_by_model(self, role: str) -> bool:
        """A file a model wrote is the project team's to look at when it fails, never the expert's."""
        return self.ir is not None and generated(self.ir)[role]

    @property
    def _reward_only(self) -> bool:
        """An expert's own test.sh grades: all it has to leave is the reward file."""
        if self.ir is not None:
            script = self.ir.acceptance.script
            return script is not None and script.kind == "test_sh"
        return "tests/test.sh" not in read_manifest(self.pkg).get("generated", {})

    def _details(self, run: VerifierRun) -> dict | None:
        """What the grader decided. node3's graders explain themselves in reward-details.json."""
        if self._reward_only:
            reward = _reward(run)
            return None if reward is None else {"reward": reward, "passed": reward == 1.0, "checks": {},
                                                "sub_metrics": [], "diagnostics": []}
        try:
            return json.loads(run.files["reward-details.json"])
        except (KeyError, json.JSONDecodeError):
            return None

    def _graded(self, run: VerifierRun) -> dict | None:
        """_details, unless node3's own grader ended with an error (Harbor ignores the exit code of test.sh)."""
        det = self._details(run)
        return det if run.rc == 0 or self._reward_only else None

    # ------------------------------------------------------------------ G1 with repair
    def g1_static(self) -> GateResult:
        t0, attempt = time.time(), 0
        while True:
            findings = run_static_check(self.pkg, self.profile)
            fails = [f for f in findings if f.level == "FAIL"]
            if not fails:
                status = "WARN" if findings else "PASS"
                n_fixed = sum(1 for r in self.out.repairs if r.gate == "static_check" and r.outcome == "applied")
                summary = f"{len(findings)} warning(s)" if findings else "no findings"
                if n_fixed:
                    summary += f"; {n_fixed} mechanical repair(s) applied"
                return self._add(GateResult(gate="static_check", status=status, mode="static", summary=summary,
                                            findings=findings, duration_s=time.time() - t0))
            by_rule: dict[str, list] = {}
            for f in fails:
                by_rule.setdefault(f.rule_id, []).append(f)
            progressed = False
            for rule_id, group in by_rule.items():
                sig = signature("static_check", rule_id, [f.path for f in group])
                if rule_id not in FIXERS or not self.budget.allow(sig):
                    continue
                attempt += 1
                self.budget.spend(sig)
                rec = guarded(self.pkg, attempt, "static_check", sig, f"rule:{rule_id}",
                              lambda fx=FIXERS[rule_id], g=group: fx(self.pkg, self.profile, g))
                self.out.repairs.append(rec)
                progressed = progressed or rec.outcome == "applied"
            if not progressed:
                unfixable = sorted({f.rule_id for f in fails})
                self._ticket("engineer", "静态检查未通过且无法自动修复",
                             f"以下规则仍然失败：{', '.join(unfixable)}。请修正任务包或补充修复器。",
                             [f.line() for f in fails], ["修正后重新运行 node3 run"])
                return self._add(GateResult(gate="static_check", status="FAIL", mode="static",
                                            summary=f"{len(fails)} FAIL finding(s) remain", findings=findings,
                                            failure_class="engineering", duration_s=time.time() - t0))

    # ------------------------------------------------------------------ G3
    def g3_build(self) -> GateResult:
        ok, log, cmds, dur = self.ex.build()
        if self.ex.mode != "docker":
            return self._add(GateResult(gate="build", status="SKIPPED", mode="dry-run", commands=cmds,
                                        summary="镜像未构建（无 docker）；构建命令见 commands", duration_s=dur))
        if ok:
            return self._add(GateResult(gate="build", status="PASS", mode="docker", commands=cmds,
                                        summary="agent 镜像与评分镜像均构建成功", duration_s=dur,
                                        evidence={"log_tail": log[-2000:]}))
        self._ticket("engineer", "镜像构建失败", "docker build 失败（网络类错误已重试过）。请按下面的输出检查 Dockerfile、依赖版本和软件源。",
                     [log[-1500:]], ["修正依赖或基础镜像后重跑"])
        return self._add(GateResult(gate="build", status="FAIL", mode="docker", commands=cmds,
                                    failure_class="engineering", summary="镜像构建失败", duration_s=dur,
                                    evidence={"log_tail": log[-4000:]}))

    # ------------------------------------------------------------------ G2
    def g2_fixtures(self) -> GateResult:
        if self.ir is None:
            return self._skip("fixture_check", f"没有 {COMPILED_IR}，不知道有哪些样例")
        t0 = time.time()
        arts = self.ex.info.artifacts
        cases = build_cases(self.ir, self.pkg, self.ex.work)
        rows, bad_eng, bad_sci, bad_model, warnings, commands = [], [], [], [], [], []
        for case in cases:
            run = self.ex.run_verifier(f"fx-{case.id.strip('_')}", case.place(arts))
            commands += run.commands
            det = self._graded(run)
            if det is None:
                msg = run.infra_error or f"评分没有产出结果（test.sh 退出码 {run.rc}）：{run.log.strip()[-200:]}"
                bad_eng.append(f"{case.id}: {msg}")
                rows.append({"id": case.id, "expect": case.expect, "ok": False, "reward": None, "failed": [],
                             "auto": case.auto, "note": msg, "about": case.note})
                continue
            ok, why, failed = judge(case, det)
            row = {"id": case.id, "expect": case.expect, "ok": ok, "reward": det.get("reward"),
                   "passed": det.get("passed"), "failed": sorted(failed), "caught_by": sorted(case.caught_by),
                   "auto": case.auto, "note": why or case.note, "want": case.want, "about": case.note}
            if case.id == "__median__":
                free = free_instances(det)
                row["free_instances"] = free
                if free:
                    warnings.append(f"平凡基线（组中位数）在 {len(free)} 个条目上落入容差：{', '.join(free[:6])}")
                if det.get("reward", 0) > 0:
                    warnings.append(f"平凡基线得到 reward={det.get('reward')}")
            rows.append(row)
            unknown = sorted(case.caught_by - set(det.get("checks", {}))) if self._by_script else []
            if unknown:
                warnings.append(f"样例 {case.id} 的 caught_by 写了评分脚本里没有的测试：{', '.join(unknown)}（没有核对这一项）")
            if case.id in ("__empty__", "__garbage__") and 0 < (det.get("reward") or 0) < 1:
                warnings.append(f"{case.note}：得到 reward={det.get('reward')}")
            if not ok:
                # with table grading an automatic case tests node3's own grader; with a script, the expert's
                node3s = case.auto and case.id != "__median__" and not self._by_script
                models = case.id.startswith("node3_") or self._written_by_model("track_b")
                (bad_model if models else bad_eng if node3s else bad_sci).append(f"{case.id}（{case.note}）: {why}" if models
                                                                               else f"{case.id}: {why}")
        # grader determinism: grade the same deliverable twice
        probe = min(cases, key=lambda c: (c.expect != "pass", c.auto, c.source is None))
        a = self.ex.run_verifier("fx-repeat-1", probe.place(arts))
        b = self.ex.run_verifier("fx-repeat-2", probe.place(arts))
        first, second = _result_text(a), _result_text(b)
        repeat_ok = first is not None and first == second
        if not repeat_ok:
            bad_eng.append(f"评分器对同一交付物（{probe.id}）两次评分结果不一致")
        evidence = {"matrix": rows, "grader_repeat_identical": repeat_ok, "warnings": warnings}
        dur = time.time() - t0
        if bad_eng:
            self._ticket("engineer", "评分程序行为异常", "下面的样例没有得到评分结果，或两次评分结果不同。", bad_eng,
                         ["修正 tests/ 下的评分程序后重跑" + ("（专家写的脚本，改之前和专家确认）" if self._by_script else "")])
            return self._add(GateResult(gate="fixture_check", status="FAIL", mode=self.ex.mode,
                                        failure_class="engineering", evidence=evidence, commands=commands[:40],
                                        summary=f"{len(bad_eng)} 个评分程序问题", duration_s=dur))
        if bad_model:
            self._ticket("engineer", "模型写的评分脚本或样例有一边不对",
                         "下面的样例，评分结果和预期不一样。评分脚本和样例里至少有一个是模型照 verification.md 写的："
                         "对不上，说明有一边把验收标准理解错了，请对照验收标准看是哪一边。", bad_model + bad_sci,
                         ["改正模型写的评分脚本或样例后重跑", "验收标准本身有歧义时，请专家说清楚"])
            return self._add(GateResult(gate="fixture_check", status="FAIL", mode=self.ex.mode,
                                        failure_class="engineering", evidence=evidence, commands=commands[:40],
                                        summary=f"{len(bad_model) + len(bad_sci)} 个样例与预期不符（评分脚本或样例是模型写的）",
                                        duration_s=dur))
        if bad_sci:
            if self._by_script:
                self._ticket("expert", "样例和评分脚本对不上",
                             "下面样例的评分结果和预期不符：要么评分脚本太松或太紧，要么样例本身有误。"
                             "（__empty__ 是空文件，__garbage__ 是乱写的文件，__expected__ 是您的参考输出）",
                             bad_sci, ["修改评分脚本", "修正样例"])
            else:
                self._ticket("expert", "专家正反例与验收标准不一致",
                             "以下样例的评分结果与您给出的预期不符：要么允许误差过紧或过松，要么缺少能拦下该错误的检查，要么样例本身有误。",
                             bad_sci, ["调整允许误差（并更新理由）", "增加或修改检查", "修正样例文件或它的 caught_by"])
            return self._add(GateResult(gate="fixture_check", status="FAIL", mode=self.ex.mode,
                                        failure_class="science", evidence=evidence, commands=commands[:40],
                                        summary=f"{len(bad_sci)} 个样例与预期不符", duration_s=dur))
        status = "WARN" if warnings else "PASS"
        n = len(cases)
        return self._add(GateResult(gate="fixture_check", status=status, mode=self.ex.mode, evidence=evidence,
                                    commands=commands[:40], duration_s=dur,
                                    summary=f"{n} 个样例全部符合预期（{sum(1 for c in cases if not c.auto)} 个专家样例 + "
                                            f"{sum(1 for c in cases if c.auto and c.want is None)} 个自动样例"
                                            + (f" + {sum(1 for c in cases if c.want is not None)} 个模型样例，得分和预期逐一相同"
                                               if any(c.want is not None for c in cases) else "") + "）；同一份答案两次评分一致"))

    # ------------------------------------------------------------------ G4 / G5 / G6
    def _agent_then_verify(self, label: str, solution: bool):
        agent = self.ex.run_agent(label, solution)
        ver = self.ex.run_verifier(label, agent.artifacts)
        self.runs[label] = ver
        return agent, ver

    def g4_oracle(self) -> GateResult:
        agent, ver = self._agent_then_verify("oracle", True)
        self.oracle_artifacts = agent.artifacts
        det = self._details(ver)
        cmds = agent.commands + ver.commands
        ev = {"agent_rc": agent.rc, "verifier_rc": ver.rc, "agent_s": round(agent.duration_s, 2),
              "verifier_s": round(ver.duration_s, 2), "agent_log_tail": agent.log[-1500:],
              "verifier_log_tail": ver.log[-1500:]}
        if agent.infra_error or ver.infra_error:
            return self._add(GateResult(gate="oracle", status="ERROR", mode=self.ex.mode, failure_class="infra",
                                        summary=agent.infra_error or ver.infra_error, evidence=ev, commands=cmds))
        if agent.rc != 0 or det is None:
            what = "参考解运行失败" if agent.rc != 0 else "评分器没有产出结果"
            self._ticket("engineer", what, f"{what}（agent 退出码 {agent.rc}，评分退出码 {ver.rc}）。",
                         [(agent.log if agent.rc else ver.log)[-1200:]], ["修正后重跑"])
            return self._add(GateResult(gate="oracle", status="FAIL", mode=self.ex.mode, failure_class="engineering",
                                        summary=what, evidence=ev, commands=cmds))
        margins = self._margins(det)
        ev.update({"reward": det["reward"], "passed": det["passed"], "margins": margins,
                   "failed": sorted(cid for cid, o in det["checks"].items() if not o["passed"])})
        if det["passed"] and det["reward"] == 1.0:
            worst = max((m["max_ratio"] for m in margins.values() if m["max_ratio"] is not None), default=None)
            summary = "参考解 reward = 1.0" + (f"；最差条目用掉容差的 {worst:.2f}×" if worst is not None else "")
            return self._add(GateResult(gate="oracle", status="PASS", mode=self.ex.mode, summary=summary,
                                        evidence=ev, commands=cmds))
        bad = [f"{s['check_id']} {s['key']}: 误差是容差的 {s['ratio']:.2f}×" if s.get("ratio") is not None
               else f"{s['check_id']} {s['key']}: 未报告" for s in det.get("sub_metrics", []) if not s["passed"]]
        bad += [f"{cid}: {o.get('message')}" for cid, o in det["checks"].items()
                if not o["passed"] and o["kind"] != "quantity"]
        models = [name for role, name in (("track_a", "参考解"), ("track_b", "评分脚本")) if self._written_by_model(role)]
        if models:
            self._ticket("engineer", "参考解没有通过验收",
                         f"参考解正常运行结束，但没有得满分。{'和'.join(models)}是模型写的：请对照 solution.md 和 verification.md "
                         "看是哪一边不对。两边都没错的话，是专家的方法得不出专家给的参考值，再请专家确认。",
                         bad or [ver.log[-1200:]], ["改正模型写的文件后重跑", "方法和参考值对不上时请专家确认"])
            return self._add(GateResult(gate="oracle", status="FAIL", mode=self.ex.mode, failure_class="engineering",
                                        summary=f"参考解 reward = {det['reward']}", evidence=ev, commands=cmds))
        if self._by_script:
            self._ticket("expert", "参考解没有通过验收", "参考解正常运行结束，但没有通过专家自带的评分脚本：两者至少有一个要改。",
                         bad or [ver.log[-1200:]], ["修改评分脚本", "修正参考解"])
        else:
            self._ticket("expert", "参考解没有通过验收",
                         "参考解正常运行结束，但未达到满分：允许误差、方法与标准答案三者之中至少有一个需要调整。", bad,
                         ["放宽允许误差并给出理由", "修正参考解", "核对标准答案"])
        return self._add(GateResult(gate="oracle", status="FAIL", mode=self.ex.mode, failure_class="science",
                                    summary=f"参考解 reward = {det['reward']}", evidence=ev, commands=cmds))

    @staticmethod
    def _margins(det: dict) -> dict:
        out: dict[str, dict] = {}
        for s in det.get("sub_metrics", []):
            m = out.setdefault(s["check_id"], {"max_ratio": None, "worst_key": None, "n": 0})
            m["n"] += 1
            r = s.get("ratio")
            if r is not None and (m["max_ratio"] is None or r > m["max_ratio"]):
                m["max_ratio"], m["worst_key"] = r, s["key"]
        return out

    def g5_nop(self) -> GateResult:
        agent, ver = self._agent_then_verify("nop", False)
        det = self._graded(ver)
        cmds = agent.commands + ver.commands
        if agent.infra_error or ver.infra_error:
            return self._add(GateResult(gate="nop", status="ERROR", mode=self.ex.mode, failure_class="infra",
                                        summary=agent.infra_error or ver.infra_error, commands=cmds))
        if det is None:
            self._ticket("engineer", "什么都不交时评分程序崩溃", "什么都不交时，评分程序应当给 0 分，而不是崩溃或不写结果。", [ver.log[-1200:]],
                         ["修正评分程序"])
            return self._add(GateResult(gate="nop", status="FAIL", mode=self.ex.mode, failure_class="engineering",
                                        summary=f"评分程序崩溃（退出码 {ver.rc}）", commands=cmds,
                                        evidence={"verifier_log_tail": ver.log[-1500:]}))
        if det["reward"] != 0.0:
            self._ticket("expert", "什么都不做也能得分",
                         f"什么都不交得到 reward={det['reward']}：评分区分不出“什么都没做”。", [json.dumps(det["checks"])[:800]],
                         ["收紧评分", "检查环境里是不是预先放了答案文件"])
            return self._add(GateResult(gate="nop", status="FAIL", mode=self.ex.mode, failure_class="contract",
                                        summary=f"空交付 reward = {det['reward']}（应恰为 0）", commands=cmds,
                                        evidence={"reward": det["reward"]}))
        return self._add(GateResult(gate="nop", status="PASS", mode=self.ex.mode, commands=cmds,
                                    summary="空交付 reward 恰为 0，评分器未崩溃", evidence={"reward": det["reward"]}))

    def g6_determinism(self) -> GateResult:
        first = self.runs.get("oracle")
        if first is None or self._details(first) is None:
            return self._skip("determinism", "G4 没有可比较的结果")
        agent, ver = self._agent_then_verify("oracle-repeat", True)
        cmds = agent.commands + ver.commands
        diffs = []
        for a, p in agent.artifacts.items():
            if _sha(p) != _sha(self.oracle_artifacts.get(a)):
                diffs.append(f"交付物 {a} 两次运行字节不一致")
        if _result_text(ver) != _result_text(first):
            diffs.append("两次评分结果不一致")
        ev = {"artifact_sha256": {a: _sha(p) for a, p in agent.artifacts.items()}}
        if agent.infra_error or ver.infra_error:
            return self._add(GateResult(gate="determinism", status="ERROR", mode=self.ex.mode, failure_class="infra",
                                        summary=agent.infra_error or ver.infra_error, commands=cmds))
        if diffs:
            mine = self._written_by_model("track_a")
            self._ticket("engineer" if mine else "expert", "参考解不可复现",
                         "同一参考解两次运行结果不同（随机种子、并行或时间相关的代码？）。", diffs,
                         ["固定随机种子", "去掉对墙钟时间或线程数的依赖"])
            return self._add(GateResult(gate="determinism", status="FAIL", mode=self.ex.mode,
                                        failure_class="engineering" if mine else "science",
                                        summary="; ".join(diffs), evidence=ev, commands=cmds))
        return self._add(GateResult(gate="determinism", status="PASS", mode=self.ex.mode, evidence=ev, commands=cmds,
                                    summary="参考解两次运行的交付物与评分结果逐字节一致"))

    # ------------------------------------------------------------------ G7
    def g7_verifier_output(self) -> GateResult:
        problems, notes = [], []
        checked = 0
        for label in ("oracle", "nop"):
            run = self.runs.get(label)
            if run is None:
                continue
            checked += 1
            problems += [f"{label}: {p}" for p in self._check_output(run, notes, label)]
        if not checked:
            return self._skip("verifier_output", "G4/G5 都没有运行")
        if problems:
            self._ticket("engineer", "reward 文件不一致或不合法", "reward 文件、reward-details 与 ctrf 之间存在矛盾。", problems,
                         ["修正评分运行时"])
            return self._add(GateResult(gate="verifier_output", status="FAIL", mode=self.ex.mode,
                                        failure_class="engineering", summary="; ".join(problems)[:300],
                                        evidence={"notes": notes}))
        return self._add(GateResult(gate="verifier_output", status="PASS", mode=self.ex.mode,
                                    summary="reward 文件合法，且与 reward-details、ctrf 一致" if not notes
                                    else "reward 文件合法（" + "；".join(notes) + "）",
                                    evidence={"notes": notes}))

    def _check_output(self, run: VerifierRun, notes: list[str], label: str) -> list[str]:
        out = []
        det = self._details(run)
        if det is None:
            return ["没有 reward 文件"]
        if self._reward_only:  # only the reward itself can be checked
            if not 0 <= det["reward"] <= 1:
                out.append(f"reward={det['reward']} 不在 0 到 1 之间")
            elif not any("test.sh" in n for n in notes):
                notes.append("专家自带的 test.sh，没有逐项明细可核对")
            return out
        try:
            RewardOutput.model_validate(det)
        except ValidationError as exc:
            out.append(f"reward-details 不满足不变量：{exc.errors()[0]['msg']}")
        if self.profile.reward_mode == "binary":
            if "reward.json" in run.files:
                out.append("binary 档不应写 reward.json（Harbor 会优先读取它）")
            txt = run.files.get("reward.txt")
            if txt is None or txt.strip() not in ("0", "1"):
                out.append(f"reward.txt 必须是 0 或 1，实际为 {txt!r}")
            elif int(txt.strip()) != int(bool(det.get("passed"))):
                out.append(f"reward.txt={txt.strip()} 与 passed={det.get('passed')} 不一致")
        else:
            raw = run.files.get("reward.json")
            try:
                flat = json.loads(raw) if raw is not None else None
            except json.JSONDecodeError:
                flat = None
            if not isinstance(flat, dict):
                out.append("reward.json 缺失或不是 JSON 对象")
            else:
                bad = [k for k, v in flat.items() if isinstance(v, bool) or not isinstance(v, (int, float))
                       or not math.isfinite(v)]
                if bad:
                    out.append(f"reward.json 含非数值或非有限值：{bad}")
                if flat.get("reward") != det.get("reward"):
                    out.append(f"reward.json reward={flat.get('reward')} 与 details reward={det.get('reward')} 不一致")
        ctrf_raw = run.files.get("ctrf.json")
        if ctrf_raw is None:
            if self.ex.expects_ctrf:
                out.append("缺少 ctrf.json")
            elif not any("ctrf" in n for n in notes):
                notes.append("host 模式未安装 pytest-json-ctrf，未核对 ctrf")
        else:
            try:
                tests = json.loads(ctrf_raw)["results"]["tests"]
            except (KeyError, json.JSONDecodeError, TypeError):
                return out + ["ctrf.json 结构不合法"]
            status = {}
            for t in tests:
                name = t.get("name", "").split("::")[-1]
                if name.startswith("test_check_"):
                    status[name[len("test_check_"):]] = t.get("status") == "passed"
                elif "[" in name:  # parametrized form (one entry per case on newer ctrf plugins)
                    status[name.split("[", 1)[1].rstrip("]")] = t.get("status") == "passed"
            for cid, o in det.get("checks", {}).items():
                if cid in status and status[cid] != bool(o.get("passed")):
                    out.append(f"ctrf 中 {cid} 的状态与 reward-details 不一致")
            missing = set(det.get("checks", {})) - set(status)
            if missing:
                out.append(f"ctrf 缺少检查 {sorted(missing)}")
        return out

    # ------------------------------------------------------------------ the pipeline
    def _timed(self, gate_fn) -> GateResult:
        """Run one gate and record its wall time if the gate did not record one itself."""
        t0 = time.perf_counter()
        res = gate_fn()
        if not res.duration_s and res.status != "SKIPPED":
            res.duration_s = time.perf_counter() - t0
        return res

    def run(self) -> GateOutcome:
        g1 = self._timed(self.g1_static)
        runtime = ["fixture_check", "build", "oracle", "nop", "determinism", "verifier_output"]
        if g1.status == "FAIL":
            for name in runtime:
                self._skip(name, "G1 未通过，后续门禁不运行")
            return self.out
        if self.ex.mode == "docker":
            g3 = self._timed(self.g3_build)
            if g3.status == "FAIL":
                for name in ["fixture_check", "oracle", "nop", "determinism", "verifier_output"]:
                    self._skip(name, "镜像构建失败")
                return self._ordered()
            self._timed(self.g2_fixtures)
        else:
            self._timed(self.g2_fixtures)
            self._timed(self.g3_build)
        g4 = self._timed(self.g4_oracle)
        self._timed(self.g5_nop)
        if g4.status == "PASS":
            self._timed(self.g6_determinism)
        else:
            self._skip("determinism", "G4 未通过")
        self._timed(self.g7_verifier_output)
        return self._ordered()

    def _ordered(self) -> GateOutcome:
        order = list(GATE_NAMES.values())
        self.out.gates.sort(key=lambda g: order.index(g.gate) if g.gate in order else 99)
        return self.out
