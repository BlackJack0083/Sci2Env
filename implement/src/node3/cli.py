"""node3 CLI.

  node3 precheck  <task_dir>                                          format check only (Chinese report; runs no code)
  node3 implement <task_dir> [--sandbox auto|docker|host|dry-run|e2b] Sci2Env Node 3: build, verify, write back
  node3 run       <task_dir|task_spec.yaml> [--profile sci2env|tbsci] [--sandbox ...]   staging package only
  node3 compile   <task_dir|task_spec.yaml> [--profile ...]           stages 1-3 only
  node3 check     <package_dir> [--profile ...]                       G1 only, TB-Science output format
  node3 gates     <package_dir> [--profile ...] [--sandbox ...]       G1-G7 on an existing package

The staging package goes to ``<out>/tasks/<domain>/<field>/<slug>/``, the reports to
``<out>/runs/<slug>/`` (default out: build/); the reports are written on every run, also when Docker
is missing. ``implement`` then copies node3's own runtime files (never a .md file) into <task_dir>,
ready to be committed to the Sci2Env PR, but only if every gate passed in Docker (VERIFIED).

A model writes what an expert left out as code (the grader, the reference solution, wrong examples)
when SCI2ENV_MODEL and SCI2ENV_MODEL_URL are set (key: SCI2ENV_MODEL_KEY; see agents/chat.py). Without
them node3 uses no model, and such a task ends as a ticket for the project team.

Docker on another machine: ``--docker-ssh user@host [--remote-dir /abs/path]``.
Docker in an E2B sandbox: ``--sandbox e2b`` (settings from the environment, see gates/e2b.py).
Package index for image builds (site config, e.g. an internal mirror): ``--pip-index-url`` /
``--pip-trusted-host`` or NODE3_PIP_INDEX_URL / NODE3_PIP_TRUSTED_HOST.

Exit codes: 0 VERIFIED, 1 NEEDS_ENGINEER, 2 NEEDS_EXPERT. VERIFIED_PENDING_SANDBOX (everything that
ran passed, but not in Docker: host or dry-run) is 0 for run and gates, and 3 for implement, which then
writes nothing. precheck: 0 passed, 2 the expert has to change something.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import sys
from pathlib import Path

from node3 import __version__
from node3.agents import ChatBackend, ModelError
from node3.gates.static_check import run_static_check
from node3.pipeline.names import MANIFEST
from node3.pipeline.orchestrator import (EXIT_CODES, IMPLEMENT_EXIT_CODES, RunConfig, compile_package, gate_package,
                                         implement, report_dir, run)
from node3.pipeline.precheck import precheck
from node3.profiles import DEFAULT_PROFILE, PROFILES, get_profile


def _common(ap: argparse.ArgumentParser, sandbox: bool = True) -> None:
    ap.add_argument("--profile", choices=sorted(PROFILES), default=None,
                    help=f"package profile (default: {DEFAULT_PROFILE}, or the profile recorded in the package)")
    ap.add_argument("-o", "--out", default="build", help="output root (default: build/)")
    if sandbox:
        ap.add_argument("--sandbox", choices=["auto", "docker", "host", "dry-run", "e2b"], default="auto",
                        help="e2b: Docker inside an E2B sandbox (E2B_API_KEY, NODE3_E2B_TEMPLATE, ...)")
        ap.add_argument("--docker-ssh", default=os.environ.get("NODE3_DOCKER_SSH"),
                        help="run docker on this ssh host (user@host)")
        ap.add_argument("--remote-dir", default=os.environ.get("NODE3_REMOTE_DIR", "/tmp/node3-runs"),
                        help="absolute work directory on the docker host")
        ap.add_argument("--ssh-opts", default=os.environ.get("NODE3_SSH_OPTS"),
                        help="extra ssh options, e.g. \"-i ~/.ssh/id_ed25519 -o IdentitiesOnly=yes\"")
        ap.add_argument("--pip-index-url", default=os.environ.get("NODE3_PIP_INDEX_URL"))
        ap.add_argument("--pip-trusted-host", default=os.environ.get("NODE3_PIP_TRUSTED_HOST"))
        ap.add_argument("--max-repairs", type=int, default=5)


def _backend(args, source: Path) -> ChatBackend | None:
    """The model the environment names, if any. Its requests are logged next to the reports of the task."""
    slug = source.resolve().name if source.is_dir() else source.resolve().parent.name
    if os.environ.get("SCI2ENV_MODEL", "").strip() and not os.environ.get("SCI2ENV_MODEL_URL", "").strip():
        print("node3: SCI2ENV_MODEL is set but SCI2ENV_MODEL_URL is not: no model is used", file=sys.stderr)
    try:
        return ChatBackend.from_env(log=Path(args.out) / "runs" / slug / "model_calls.jsonl")
    except ModelError as exc:
        raise SystemExit(f"error: {exc}") from None


def _config(args, profile: str, source: Path | None = None) -> RunConfig:
    ssh_opts = None
    if getattr(args, "ssh_opts", None):
        ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=25", "-o", "ServerAliveInterval=15",
                    *shlex.split(os.path.expanduser(args.ssh_opts))]
    pip = {"PIP_INDEX_URL": getattr(args, "pip_index_url", None), "PIP_TRUSTED_HOST": getattr(args, "pip_trusted_host", None)}
    return RunConfig(profile=profile, sandbox=getattr(args, "sandbox", "auto"), out_root=Path(args.out),
                     docker_ssh=getattr(args, "docker_ssh", None), remote_dir=getattr(args, "remote_dir", "/tmp/node3-runs"),
                     ssh_opts=ssh_opts, build_args=pip, run_env=pip, max_repairs=getattr(args, "max_repairs", 5),
                     reviewed_markdown=getattr(args, "reviewed_markdown", False),
                     backend=_backend(args, source) if source is not None else None)


def _terminated(signum, frame) -> None:
    raise SystemExit(128 + signum)


def _exit_on_sigterm() -> None:
    """A cancelled job must still give its sandbox back: SIGTERM leaves through the clean-up, like Ctrl-C."""
    try:
        signal.signal(signal.SIGTERM, _terminated)
    except ValueError:  # not the main thread: whoever started node3 this way handles signals
        pass


def _package_profile(pkg: Path) -> str:
    man = pkg / MANIFEST
    if man.is_file():
        return json.loads(man.read_text()).get("profile", DEFAULT_PROFILE)
    return DEFAULT_PROFILE


def _summary(rep, out: Path) -> None:
    print(f"\n{rep.task}  [{rep.profile}]  sandbox={rep.sandbox}")
    for g in rep.gates:
        print(f"  {g.status:<8} {g.gate:<16} {g.mode:<8} {g.summary}")
    for t in rep.tickets:
        print(f"  ticket {t.id} ({t.audience}): {t.title}")
    if rep.model:
        print(f"model: {rep.model.get('name')}, {rep.model.get('calls', 0)} request(s); wrote: {', '.join(rep.model.get('wrote', [])) or 'nothing'}")
    print(f"verdict: {rep.verdict}")
    if rep.package_dir:
        print(f"package: {rep.package_dir}")
    wb = next((s for s in rep.stages if s.stage == "WriteBack"), None)
    if rep.task_dir and wb and wb.status == "ok":
        added = [f for f in rep.written_back if not f.startswith("-")]
        removed = [f[1:] for f in rep.written_back if f.startswith("-")]
        print(f"written back to {rep.task_dir}: {len(added)} file(s) written, {len(removed)} removed"
              + ("" if rep.written_back else " (already up to date, nothing to commit)"))
        for f in added:
            print(f"   + {f}")
        for f in removed:
            print(f"   - {f}")
    elif rep.task_dir and wb:
        print(f"not written back, {rep.task_dir} is unchanged: {wb.detail}" if wb.status == "skipped"
              else f"write-back failed: {wb.detail}")
    print(f"report:  {report_dir(out, rep.task) / 'verification_report.md'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="node3", description="Compile reviewed science task proposals into Harbor packages.")
    ap.add_argument("--version", action="version", version=f"node3 {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("precheck", help="format check of a submission: reads files only, runs nothing")
    p.add_argument("task_dir", type=Path)
    p.add_argument("--profile", choices=sorted(PROFILES), default=DEFAULT_PROFILE)
    p = sub.add_parser("implement", help="Sci2Env Node 3: build + verify in Docker, then write runtime files into the task dir")
    p.add_argument("task_dir", type=Path)
    p.add_argument("--reviewed-markdown", action="store_true",
                   help="use reviewed Markdown and task files; ignore proposal.yaml and task_spec.yaml overrides")
    _common(p)
    for name, help_ in (("run", "full pipeline"), ("compile", "SpecCompiler + EnvBuilder + Synthesizer only")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("source", type=Path)
        _common(p, sandbox=(name == "run"))
    p = sub.add_parser("check", help="G1 static check only (TB-Science output format)")
    p.add_argument("task_dir", type=Path)
    _common(p, sandbox=False)
    p = sub.add_parser("gates", help="G1-G7 on an existing package")
    p.add_argument("task_dir", type=Path)
    _common(p)
    args = ap.parse_args(argv)
    if getattr(args, "sandbox", None) == "e2b":
        _exit_on_sigterm()

    if args.cmd == "precheck":
        if not args.task_dir.is_dir():
            print(f"error: {args.task_dir} is not a task directory", file=sys.stderr)
            return 2
        result = precheck(args.task_dir, get_profile(args.profile))
        print(result.markdown(), end="")
        return 0 if result.passed else 2

    if args.cmd == "check":
        profile = args.profile or _package_profile(args.task_dir)
        findings = run_static_check(args.task_dir, profile)
        for f in findings:
            print(f.line())
        n_fail = sum(1 for f in findings if f.level == "FAIL")
        print(f"{len(findings) - n_fail} warning(s), {n_fail} failure(s)")
        return 1 if n_fail else 0

    if args.cmd == "gates":
        profile = args.profile or _package_profile(args.task_dir)
        rep = gate_package(args.task_dir.resolve(), _config(args, profile))
        _summary(rep, Path(args.out))
        return EXIT_CODES[rep.verdict]

    profile = args.profile or DEFAULT_PROFILE
    cfg = _config(args, profile, args.task_dir if args.cmd == "implement" else args.source)
    if args.cmd == "implement":
        if not PROFILES[profile].frozen_markdown:
            print(f"error: implement writes into the task directory, whose Markdown is frozen; "
                  f"profile {profile!r} rewrites Markdown (use node3 run for an export)", file=sys.stderr)
            return 2
        if not args.task_dir.is_dir():
            print(f"error: {args.task_dir} is not a task directory", file=sys.stderr)
            return 2
        rep = implement(args.task_dir, cfg)
        _summary(rep, Path(args.out))
        return IMPLEMENT_EXIT_CODES[rep.verdict]
    if args.cmd == "compile":
        cs, pkg, stages, early = compile_package(args.source, cfg)
        for s in stages:
            print(f"  {s.status:<7} {s.stage:<22} {s.detail}")
        if early is not None:
            for t in early.tickets:
                print(f"ticket {t.id} ({t.audience}): {t.title}")
                for e in t.evidence:
                    print(f"   - {e}")
            return EXIT_CODES[early.verdict]
        for a in cs.audit:
            print(f"  audit {a.severity}: [{a.code}] {a.message}")
        print(f"package: {pkg}")
        return 0
    rep = run(args.source, cfg)
    _summary(rep, Path(args.out))
    return EXIT_CODES[rep.verdict]


if __name__ == "__main__":
    raise SystemExit(main())
