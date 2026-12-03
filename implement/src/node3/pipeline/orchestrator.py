"""The five-stage state machine (ARCHITECTURE §3) as one stateless function.

RECEIVED -> SPEC_COMPILED -> ENV_BUILT -> SYNTHESIZED -> GATING (<-> REPAIRING) -> verdict
-> [WRITE_BACK, node3 implement only] -> REPORTED.
Every run starts from scratch in ``<out>/tasks/...`` (the staging package); reports go to
``<out>/runs/<slug>/`` (never into the task directory, whose Markdown is frozen):
verification_report.md, gate_report.json, and run.json (latest) / run.prev.json (the one
before, for comparison). No database, no queue.

Every run leaves these reports, also when there is no Docker to verify in. The task directory is written
to in one case only: all seven gates passed, the six that run code in Docker (verdict VERIFIED). Where
that Docker is, on this machine, on another one over ssh or in an E2B sandbox, makes no difference.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from node3 import __version__
from node3.agents import AgentBackend, MockBackend, ModelError, OutputScopeError, can
from node3.gates.repair import RepairBudget, digest
from node3.gates.runner import GATE_NAMES, GateRunner, load_ir
from node3.gates.sandbox import (DockerExecutor, Executor, HostExecutor, LocalRunner, SandboxUnavailable, SSHRunner,
                                 docker_available)
from node3.pipeline.env_builder import build_environment
from node3.pipeline.generate import GenerationError, feedback, generated
from node3.pipeline.names import FIXED, MANIFEST, is_archive
from node3.pipeline.render import package_hash
from node3.pipeline.report import redact, write_reports
from node3.pipeline.spec_compiler import CompiledSpec, SpecError, compile_spec, load_owned, sha256_file
from node3.pipeline.synthesizer import read_manifest, regenerate, synthesize, write_manifest
from node3.pipeline.writeback import WriteBackRefused, write_back
from node3.profiles import DEFAULT_PROFILE, Profile, get_profile
from node3.schemas import AuditFinding, GateReport, GateResult, HumanTicket, StageRecord, ask


@dataclass
class RunConfig:
    profile: str = DEFAULT_PROFILE
    sandbox: str = "auto"  # auto | docker | host | dry-run | e2b (docker inside an E2B sandbox)
    out_root: Path = Path("build")
    docker_ssh: str | None = None
    remote_dir: str = "/tmp/node3-runs"
    ssh_opts: list[str] | None = None
    build_args: dict[str, str] = field(default_factory=dict)
    run_env: dict[str, str] = field(default_factory=dict)
    backend: AgentBackend | None = None
    reviewed_markdown: bool = False
    max_repairs: int = 5
    max_regenerations: int = 2  # how often a model is asked again for a file the gates found fault with


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def make_executor(pkg: Path, cfg: RunConfig) -> Executor:
    out_root = Path(cfg.out_root).resolve()
    work = out_root / "runs" / pkg.name / "work"
    if work.exists():
        shutil.rmtree(work)
    if cfg.sandbox == "host":
        return HostExecutor(pkg, work)
    if cfg.sandbox == "e2b":
        from node3.gates.e2b import open_sandbox  # here, so that nothing of it is needed for the other modes

        runner = open_sandbox(out_root)
        try:
            return DockerExecutor(pkg, work, runner, cfg.build_args, cfg.run_env)
        except BaseException:  # a package that cannot even be read: the sandbox goes back before the error goes on
            runner.close()
            raise
    runner = SSHRunner(cfg.docker_ssh, out_root, cfg.remote_dir, cfg.ssh_opts) if cfg.docker_ssh else LocalRunner()
    if cfg.sandbox == "dry-run":
        return DockerExecutor(pkg, work, runner, cfg.build_args, cfg.run_env, dry_run=True)
    if docker_available(runner):
        return DockerExecutor(pkg, work, runner, cfg.build_args, cfg.run_env)
    if cfg.sandbox == "docker":
        where = f"ssh {cfg.docker_ssh}" if cfg.docker_ssh else "this machine"
        raise SandboxUnavailable(f"docker is not available on {where}")
    return HostExecutor(pkg, work)


def decide(rep: GateReport) -> str:
    if any(t.audience == "engineer" for t in rep.tickets) or any(
            g.status in ("FAIL", "ERROR") and g.failure_class in ("engineering", "infra") for g in rep.gates):
        return "NEEDS_ENGINEER"
    if any(t.audience == "expert" for t in rep.tickets) or any(g.status in ("FAIL", "ERROR") for g in rep.gates):
        return "NEEDS_EXPERT"
    # VERIFIED: every one of the seven gates really ran and passed, and all that run code ran in Docker
    done = {g.gate for g in rep.gates if g.status in ("PASS", "WARN") and (g.mode == "docker" or g.gate == "static_check")}
    return "VERIFIED" if done == set(GATE_NAMES.values()) else "VERIFIED_PENDING_SANDBOX"


def _dry_run_gates(gr: GateRunner) -> None:
    """dry-run: record the docker plan for every runtime gate without executing it."""
    ex = gr.ex
    gr.g3_build()
    nothing: dict[str, Path | None] = dict.fromkeys(ex.info.artifacts)
    plan_o = ex.run_agent("oracle", True).commands + ex.run_verifier("oracle", nothing).commands
    plan_n = ex.run_agent("nop", False).commands
    for name, cmds in (("fixture_check", []), ("oracle", plan_o), ("nop", plan_n), ("determinism", plan_o),
                       ("verifier_output", [])):
        gr.out.gates.append(GateResult(gate=name, status="SKIPPED", mode="dry-run", commands=cmds,
                                       summary="dry-run：未执行，命令见 commands"))


def report_dir(out_root: Path, slug: str) -> Path:
    return Path(out_root) / "runs" / slug


def emit(rep: GateReport, ir, profile: Profile, cfg: RunConfig) -> Path:
    """Write the reports of one run (outside the task directory) and rotate run.json."""
    d = report_dir(cfg.out_root, rep.task)
    d.mkdir(parents=True, exist_ok=True)
    site = {**cfg.run_env, **cfg.build_args}
    write_reports(rep, ir, profile, d, site_config=site)
    run = d / "run.json"
    if run.exists():
        shutil.copyfile(run, d / "run.prev.json")
    run.write_text(redact(json.dumps(rep.model_dump(mode="json"), indent=2, ensure_ascii=False), site) + "\n",
                   encoding="utf-8")
    return d


def _blocked(findings: list[AuditFinding], profile: Profile, slug: str, cfg: RunConfig,
             stages: list[StageRecord]) -> GateReport:
    """The submission cannot be built yet: one ticket for the expert, one for the project team."""
    by_owner = {who: [f"[{f.code}] {f.field}: {f.message}" for f in findings if f.severity == "blocker" and f.owner == who]
                for who in ("expert", "engineer")}
    tickets = []
    if by_owner["expert"]:
        tickets.append(HumanTicket(
            id="T01", audience="expert", title="提交内容有缺少或说不清的地方，还不能生成任务包",
            question=ask("请补充或改正以下内容后重新提交（修改 Markdown 需要重新送审）：", by_owner["expert"]),
            evidence=by_owner["expert"],
            options=["修改任务文件夹里的材料后重跑 node3", "元数据可以写进 proposal.yaml（不是 Markdown，不影响提案批准）"]))
    if by_owner["engineer"]:
        tickets.append(HumanTicket(
            id=f"T{len(tickets) + 1:02d}", audience="engineer", title="专家已说清楚要求，缺的代码由项目组补写",
            question=ask("以下内容由项目组补写（都不是 Markdown，不影响提案批准），写好放进任务文件夹后重跑：", by_owner["engineer"]),
            evidence=by_owner["engineer"]))
    return GateReport(task=slug, profile=profile.name, sandbox=cfg.sandbox, stages=stages,
                      verdict="NEEDS_EXPERT" if by_owner["expert"] else "NEEDS_ENGINEER",
                      audit=findings, tickets=tickets, created_at=_now(), node3_version=__version__)


def _engineer(cs: CompiledSpec | None, profile: Profile, cfg: RunConfig, stages: list[StageRecord], title: str,
              question: str, evidence: list[str] | None = None, options: list[str] | None = None,
              pkg: Path | None = None, slug: str = "") -> GateReport:
    return GateReport(task=cs.ir.meta.slug if cs else slug, profile=profile.name, sandbox=cfg.sandbox,
                      verdict="NEEDS_ENGINEER", stages=stages, audit=cs.audit if cs else [],
                      ir_hash=cs.ir_hash if cs else "", package_dir=str(pkg or ""),
                      created_at=_now(), node3_version=__version__, model=_model(cfg.backend, cs),
                      tickets=[HumanTicket(id="T01", audience="engineer", title=title, question=ask(question, evidence or []),
                                           evidence=evidence or [], options=options or [])])


def _model(backend: AgentBackend | None, cs: CompiledSpec | None = None) -> dict:
    """What the report says about the model: which one, and what it wrote for this task."""
    describe = getattr(backend, "describe", None)
    if describe is None:
        return {}
    wrote = [role for role, yes in generated(cs.ir).items() if yes] if cs else []
    return {**describe(), "wrote": wrote + (["environment"] if cs and any(a["role"] == "environment" for a in cs.answers.values()) else [])}


def _model_failed(exc: Exception) -> tuple[str, str, list[str]]:
    """Title, question and reasons of the ticket for a model that could not be used or wrote nothing usable."""
    if isinstance(exc, GenerationError):
        return ("模型写的内容不能用", f"让模型写 {exc.role} 的内容，两次回答都没通过 node3 的检查。可以重跑一次，"
                "或者由项目组照专家的材料手写这个文件：", exc.problems)
    return ("模型服务调用失败", "调用模型失败，任务包没有生成。请检查 SCI2ENV_MODEL、SCI2ENV_MODEL_URL、SCI2ENV_MODEL_KEY 和网络后重跑：",
            [str(exc)])


def edited_outputs(src: Path) -> list[str]:
    """Files node3 generated in src on an earlier run that have been edited since."""
    return sorted(rel for rel, sha in load_owned(src).items()
                  if (src / rel).is_file() and sha256_file(src / rel) != sha)


def compile_package(source: Path, cfg: RunConfig) -> tuple[CompiledSpec | None, Path | None, list[StageRecord], GateReport | None]:
    profile = get_profile(cfg.profile)
    backend = cfg.backend or MockBackend()
    stages: list[StageRecord] = []
    slug = Path(source).resolve().name if Path(source).is_dir() else Path(source).resolve().parent.name
    t0 = time.time()
    try:
        cs = compile_spec(Path(source), profile, backend, reviewed_markdown=cfg.reviewed_markdown)
    except SpecError as exc:
        stages.append(StageRecord(stage="SpecCompiler", status="failed", detail=str(exc)[:300], duration_s=time.time() - t0))
        return None, None, stages, _blocked(exc.findings, profile, slug, cfg, stages)
    except (ModelError, GenerationError) as exc:
        stages.append(StageRecord(stage="SpecCompiler", status="failed", detail=str(exc)[:300], duration_s=time.time() - t0))
        return None, None, stages, _engineer(None, profile, cfg, stages, *_model_failed(exc), slug=slug)
    stages.append(StageRecord(stage="SpecCompiler", status="ok" if not cs.blockers else "failed",
                              detail=f"{len(cs.audit)} audit finding(s), {len(cs.blockers)} blocker(s)",
                              duration_s=time.time() - t0))
    if cs.blockers:
        return cs, None, stages, _blocked(cs.audit, profile, cs.ir.meta.slug, cfg, stages)
    edited = edited_outputs(cs.source_dir)
    if edited:
        return cs, None, stages, _engineer(
            cs, profile, cfg, stages, "node3 生成的文件在上次写回后被手工修改",
            "node3 不覆盖手工修改。请决定由谁维护这些文件：", evidence=edited,
            options=["删除这些文件，让 node3 重新生成", f"从 {MANIFEST} 的 generated 中移除它们，"
                     "此后视为人工维护的文件（node3 将报告冲突而不是覆盖）"])
    t0 = time.time()
    try:
        pkg, gen = build_environment(cs, profile, Path(cfg.out_root))
    except Exception as exc:  # template rendering errors are engineering failures
        stages.append(StageRecord(stage="EnvBuilder", status="failed", detail=repr(exc)[:300], duration_s=time.time() - t0))
        return cs, None, stages, _engineer(cs, profile, cfg, stages, "模板渲染失败", repr(exc)[:500])
    stages.append(StageRecord(stage="EnvBuilder", status="ok", detail=str(pkg), duration_s=time.time() - t0))
    t0 = time.time()
    try:
        synthesize(cs, profile, pkg, gen, backend)
    except OutputScopeError as exc:
        stages.append(StageRecord(stage="DualTrackSynthesizer", status="failed", detail=str(exc), duration_s=time.time() - t0))
        return cs, pkg, stages, _engineer(cs, profile, cfg, stages, "后端越权写入", str(exc), pkg=pkg)
    except (ModelError, GenerationError) as exc:
        stages.append(StageRecord(stage="DualTrackSynthesizer", status="failed", detail=str(exc)[:300], duration_s=time.time() - t0))
        return cs, pkg, stages, _engineer(cs, profile, cfg, stages, *_model_failed(exc), pkg=pkg)
    wrote = [role for role, yes in generated(cs.ir).items() if yes]
    stages.append(StageRecord(stage="DualTrackSynthesizer", status="ok", duration_s=time.time() - t0,
                              detail=f"written by the model ({getattr(backend, 'name', '?')}): {', '.join(wrote)}" if wrote
                              else "expert material as it is; nothing for a model to write"))
    if gen.conflicts:
        return cs, pkg, stages, _engineer(
            cs, profile, cfg, stages, "任务文件夹里已有同名但内容不同的文件",
            "node3 不覆盖专家材料。下列文件和 node3 要放的文件同名、内容不同：", evidence=sorted(gen.conflicts), pkg=pkg,
            options=["environment/data 或 environment/tools 里的副本和 data/、tools/ 不一致：删掉副本或改成一致后重跑",
                     "其余文件：改名或删除后重跑"])
    return cs, pkg, stages, None


def gate_package(pkg: Path, cfg: RunConfig, stages: list[StageRecord] | None = None, cs: CompiledSpec | None = None,
                 report: bool = True) -> GateReport:
    profile = get_profile(cfg.profile)
    stages = list(stages or [])
    ir = cs.ir if cs else load_ir(pkg)
    owned = read_manifest(pkg).get("generated", {})
    expected = {rel: digest(pkg / rel) for rel in owned}
    t0 = time.time()
    unavailable = ""
    try:
        ex = make_executor(pkg, cfg)
    except SandboxUnavailable as exc:  # check what needs no sandbox, record the plan, and say so in the report
        unavailable = str(exc)
        ex = make_executor(pkg, replace(cfg, sandbox="dry-run"))
    try:
        gr = GateRunner(pkg, profile, ex, cfg.backend or MockBackend(), ir, RepairBudget(total=cfg.max_repairs))
        if ex.mode == "dry-run":
            g1 = gr.g1_static()
            if g1.status != "FAIL":
                _dry_run_gates(gr)
            out = gr._ordered()
        else:
            out = gr.run()
    finally:
        ex.close()  # a rented sandbox goes back also when a gate raised or the run was interrupted
    host = getattr(getattr(ex, "runner", None), "name", "local") if ex.mode == "docker" else ""
    stages.append(StageRecord(stage="GateRunner", status="ok", duration_s=time.time() - t0,
                              detail=f"sandbox={ex.mode}" + (f" ({host})" if host not in ("", "local") else "")))
    # node3's files may change during gating only through an applied repair (recorded); anything else
    # (code under test writing into the package, a bug) must not be absorbed into the manifest
    repaired = {f for r in out.repairs if r.outcome == "applied" for f in r.files_changed}
    for r in out.repairs:
        expected.update(r.digests)
    drift = sorted(rel for rel, sha in expected.items() if digest(pkg / rel) != sha)
    if drift:
        out.tickets.append(HumanTicket(id=f"T{len(out.tickets) + 1:02d}", audience="engineer",
                                       title="门禁运行期间生成文件被改动",
                                       question=ask("以下文件在门禁期间变化，且不是修复器所为；结论不可信，未更新清单：", drift),
                                       evidence=drift))
    if unavailable and cfg.sandbox == "e2b":
        out.tickets.append(HumanTicket(
            id=f"T{len(out.tickets) + 1:02d}", audience="engineer", title="没有可用的 E2B 沙箱，任务包没有得到验证",
            question=f"没能得到一个可用的 E2B 沙箱（{unavailable}），所以需要运行代码的六项门禁都没有运行，只做了静态检查。"
                     "请检查 E2B_API_KEY、E2B_API_URL、E2B_DOMAIN、NODE3_E2B_TEMPLATE 和沙箱的并发名额后重跑。",
            options=["检查沙箱服务的设置和名额后重跑", "改用 --sandbox docker，在装有 Docker 的机器上跑"]))
    elif unavailable:
        where = f"ssh {cfg.docker_ssh}" if cfg.docker_ssh else "这台机器"
        out.tickets.append(HumanTicket(
            id=f"T{len(out.tickets) + 1:02d}", audience="engineer", title="没有可用的 Docker，任务包没有得到验证",
            question=f"{where}上没有可用的 Docker（{unavailable}），所以需要运行代码的六项门禁都没有运行，只做了静态检查。"
                     "请在装有 Docker 的机器上重跑，或用 --docker-ssh 指定一台。",
            options=["在装有 Docker 的机器上重跑", "用 --docker-ssh user@host 指定一台有 Docker 的机器"]))
    rep = GateReport(task=pkg.name, profile=profile.name, sandbox=ex.mode, docker_host=host, ir_hash=cs.ir_hash if cs else "",
                     package_hash=package_hash(pkg), package_dir=str(pkg), verdict="VERIFIED_PENDING_SANDBOX",
                     kept=[rel for rel in FIXED if owned and rel not in owned and (pkg / rel).is_file()],
                     packed=sorted(filter(is_archive, owned)),
                     stages=stages, audit=cs.audit if cs else [], gates=out.gates, repairs=out.repairs,
                     tickets=out.tickets, created_at=_now(), node3_version=__version__, model=_model(cfg.backend, cs))
    rep.verdict = decide(rep)
    # repairs may have edited generated files (or added some): the ownership list follows them
    man = read_manifest(pkg)
    if man and not drift:
        write_manifest(pkg, man, set(man.get("generated", {})) | repaired)
    if report:
        rep.stages.append(StageRecord(stage="ReportGenerator", status="ok", detail=rep.verdict))
        emit(rep, ir, profile, cfg)
    return rep


def run(source: Path, cfg: RunConfig, report: bool = True) -> GateReport:
    """Compile, gate, and, as long as the gates find fault with a file a model wrote, ask the model again
    (with what went wrong, and nothing of the other track) and gate again."""
    profile = get_profile(cfg.profile)
    cs, pkg, stages, early = compile_package(source, cfg)
    if early is not None:
        if report:
            emit(early, None, profile, cfg)
        return early
    rep = gate_package(pkg, cfg, stages, cs, report=False)
    for attempt in range(1, cfg.max_regenerations + 1):
        notes = {role: lines for role, lines in feedback(rep, cs.ir).items() if can(cfg.backend, role)}
        if not notes or rep.sandbox == "dry-run":
            break
        t0 = time.time()
        try:
            changed = regenerate(cs, profile, pkg, cfg.backend, notes)
        except (ModelError, GenerationError, OutputScopeError) as exc:
            title, question, reasons = _model_failed(exc)
            rep.stages.append(StageRecord(stage="Regenerate", status="failed", detail=str(exc)[:300], duration_s=time.time() - t0))
            rep.tickets.append(HumanTicket(id=f"T{len(rep.tickets) + 1:02d}", audience="engineer", title=title,
                                           question=ask(question, reasons), evidence=reasons))
            rep.verdict, rep.model = decide(rep), _model(cfg.backend, cs)
            break
        stages = stages + [StageRecord(stage="Regenerate", status="ok", duration_s=time.time() - t0,
                                       detail=f"round {attempt}: {', '.join(sorted(notes))} asked again; "
                                              f"changed: {', '.join(changed) or 'nothing'}")]
        if not changed:
            rep.stages.append(stages[-1])
            break
        rep = gate_package(pkg, cfg, stages, cs, report=False)
    if report:
        rep.stages.append(StageRecord(stage="ReportGenerator", status="ok", detail=rep.verdict))
        emit(rep, cs.ir, profile, cfg)
    return rep


def implement(task_dir: Path, cfg: RunConfig) -> GateReport:
    """Sci2Env Node 3: run the pipeline on a task directory, then write the verified runtime files
    back into it (only node3's own non-Markdown files; see pipeline/writeback.py). Nothing is written
    unless the verdict is VERIFIED: a host run or a dry-run proves nothing about isolation, and what
    lands in the task directory is committed to the expert's pull request."""
    profile = get_profile(cfg.profile)
    if not profile.frozen_markdown:
        raise ValueError(f"profile {profile.name!r} rewrites Markdown; implement writes in place and needs sci2env")
    task_dir = Path(task_dir).resolve()
    rep = run(task_dir, cfg, report=False)
    rep.task_dir = str(task_dir)
    t0 = time.time()
    if rep.verdict == "VERIFIED" and rep.package_dir:
        try:
            rep.written_back = write_back(Path(rep.package_dir), task_dir)
            n_rm = sum(f.startswith("-") for f in rep.written_back)
            rep.stages.append(StageRecord(stage="WriteBack", status="ok", duration_s=time.time() - t0,
                                          detail=f"{len(rep.written_back) - n_rm} file(s) written, {n_rm} removed"
                                          if rep.written_back else "task directory already up to date"))
        except WriteBackRefused as exc:
            rep.verdict = "NEEDS_ENGINEER"
            rep.stages.append(StageRecord(stage="WriteBack", status="failed", detail=str(exc)[:300],
                                          duration_s=time.time() - t0))
            rep.tickets.append(HumanTicket(id=f"T{len(rep.tickets) + 1:02d}", audience="engineer",
                                           title="写回后核对不一致，任务目录已有改动" if exc.written
                                           else "写回被拒绝，任务目录未改动",
                                           question=ask("写回以后的核对没有通过（请用 git 还原任务目录后重跑）：" if exc.written
                                                        else "写回前的检查没有通过：", exc.problems),
                                           evidence=exc.problems))
    elif rep.verdict == "VERIFIED_PENDING_SANDBOX":
        rep.stages.append(StageRecord(stage="WriteBack", status="skipped",
                                      detail=f"没有在 Docker 里验证（sandbox={rep.sandbox}），只有 VERIFIED 才写回"))
    else:
        rep.stages.append(StageRecord(stage="WriteBack", status="skipped", detail=f"verdict {rep.verdict}"))
    rep.stages.append(StageRecord(stage="ReportGenerator", status="ok", detail=rep.verdict))
    ir = None
    if rep.package_dir:
        try:
            ir = load_ir(Path(rep.package_dir))
        except Exception:  # noqa: BLE001 - a report without the IR section is still a report
            ir = None
    emit(rep, ir, profile, cfg)
    return rep


EXIT_CODES = {"VERIFIED": 0, "VERIFIED_PENDING_SANDBOX": 0, "NEEDS_ENGINEER": 1, "NEEDS_EXPERT": 2}
# implement promises files in the task directory: without Docker there are none, and that is not a success
IMPLEMENT_EXIT_CODES = {**EXIT_CODES, "VERIFIED_PENDING_SANDBOX": 3}
