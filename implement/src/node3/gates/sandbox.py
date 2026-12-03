"""Sandbox executors: run the agent phase and the verifier phase of a task package.

Three modes (ARCHITECTURE §4):

* ``docker``  - pure docker CLI emulation of Harbor's separate-verifier semantics: two
  images; the agent container runs solve.sh (or nothing, for nop); whitelisted artifacts are
  ``docker cp``'d out; the agent container is destroyed; a fresh verifier container
  (``--network none``, resource limits) receives the artifacts at their original paths and
  runs ``tests/test.sh``; ``/logs/verifier`` is copied back. The docker host can be local,
  reached over ssh (package and work dirs are rsync'd), or an E2B sandbox (gates/e2b.py).
* ``host``    - no containers: two fake container roots under the work dir, scripts run
  with ``TASK_ROOT=<root>``; in the copies of scripts that do not use TASK_ROOT, absolute container
  paths are rewritten to the fake root. Trusted code only (reference solution + grader), no isolation.
* ``dry-run`` - nothing runs; the exact docker commands are recorded for the report.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from node3.pipeline.archive import unpack

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

# Names of environment variables that hold credentials (SCI2ENV_MODEL_KEY, GH_TOKEN, ...). Code under test
# never gets them: containers receive an explicit list of variables, and the host sandbox drops these.
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)
RC_MARK = "__NODE3_RC__="
VERIFIER_FILES = ("reward.txt", "reward.json", "reward-details.json", "ctrf.json")
MAX_REPORT_BYTES = 16 * 1024**2
MAX_ARTIFACT_BYTES = 1024**3
TRANSIENT_BUILD = re.compile(
    r"(i/o timeout|TLS handshake timeout|connection reset|temporary failure in name resolution|"
    r"Read timed out|Connection timed out|503 Service Unavailable|502 Bad Gateway|EOF occurred)", re.I)


class SandboxUnavailable(RuntimeError):
    """There is nothing to run the package in: no Docker on the machine named, no sandbox to be had."""


@dataclass
class CmdResult:
    rc: int
    out: str
    duration_s: float
    timed_out: bool = False


@dataclass
class PackageInfo:
    root: Path
    slug: str
    artifacts: list[str]
    agent_network: str
    agent_res: dict
    verifier_res: dict
    agent_timeout: float
    verifier_timeout: float

    @classmethod
    def load(cls, root: Path) -> "PackageInfo":
        t = tomllib.loads((root / "task.toml").read_text(encoding="utf-8"))
        arts = [a.get("source") if isinstance(a, dict) else a for a in t.get("artifacts", [])]
        for path in arts:
            if (not isinstance(path, str) or not path.startswith("/") or path.startswith("//")
                    or path != Path(path).as_posix() or ".." in Path(path).parts or path == "/"
                    or not path.isprintable()):
                raise ValueError(f"invalid container artifact path: {path!r}")
        env = t.get("environment", {})
        venv = t.get("verifier", {}).get("environment", {}) or env
        return cls(root=root, slug=root.name, artifacts=[str(a) for a in arts],
                   agent_network=env.get("network_mode", "public"), agent_res=env, verifier_res=venv,
                   agent_timeout=float(t.get("agent", {}).get("timeout_sec", 600)),
                   verifier_timeout=float(t.get("verifier", {}).get("timeout_sec", 600)))


@dataclass
class AgentRun:
    label: str
    rc: int
    artifacts: dict[str, Path | None]
    log: str
    duration_s: float
    commands: list[str] = field(default_factory=list)
    infra_error: str = ""


@dataclass
class VerifierRun:
    label: str
    rc: int
    files: dict[str, str]
    log: str
    duration_s: float
    commands: list[str] = field(default_factory=list)
    infra_error: str = ""


# ------------------------------------------------------------------ runners (where docker runs)
class LocalRunner:
    name = "local"

    def remote(self, p: Path) -> str:
        return str(p)

    def push(self, p: Path) -> None:
        pass

    def pull(self, p: Path) -> None:
        pass

    def exec_script(self, script: str, timeout: float, label: str) -> CmdResult:
        t0 = time.time()
        try:
            cp = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=timeout)
            return CmdResult(cp.returncode, cp.stdout + cp.stderr, time.time() - t0)
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return CmdResult(124, out, time.time() - t0, timed_out=True)


class RemoteRunner:
    """docker on another machine: paths under ``local_base`` map to ``remote_base``.

    Commands that may run longer than ``detach_after`` seconds are started with nohup on the
    remote side and polled, so a dropped connection cannot kill a build half-way.

    A subclass says how the other machine is reached: ``_call`` (one shell command there), ``push`` and
    ``pull`` (a directory to there and back; what is at the destination is replaced).
    """

    name = "remote"

    def __init__(self, local_base: Path, remote_base: str, detach_after: float = 30.0):
        self.local_base = Path(local_base).resolve()
        self.remote_base = remote_base.rstrip("/")
        self.detach_after = detach_after

    def remote(self, p: Path) -> str:
        rel = Path(p).resolve().relative_to(self.local_base)
        return f"{self.remote_base}/{rel.as_posix()}"

    def _call(self, command: str, timeout: float, stdin: str | None = None) -> CmdResult:
        raise NotImplementedError

    def push(self, p: Path) -> None:
        raise NotImplementedError

    def pull(self, p: Path) -> None:
        raise NotImplementedError

    def exec_script(self, script: str, timeout: float, label: str) -> CmdResult:
        if timeout <= self.detach_after:
            return self._call("bash -s", timeout + 30, stdin=script)
        job = shlex.quote(f"{self.remote_base}/.jobs/{uuid.uuid4().hex}")
        r = self._call(f"mkdir -p {job} && cat > {job}/script.sh", 60, stdin=script)
        if r.rc != 0:
            return CmdResult(r.rc, "could not stage remote job: " + r.out, r.duration_s)
        # The whole background part is cut off from the connection; otherwise the call returns only when the job ends.
        start = (f"(cd {job} && nohup bash -c 'timeout {int(timeout)} bash script.sh > out 2>&1; echo $? > rc') "
                 f"< /dev/null > /dev/null 2>&1 & echo $! > {job}/pid")
        t0 = time.time()
        r = self._call(start, 60)
        # A hung connection does not mean the job failed to start: if it left a pid, go on and collect its result.
        if r.rc != 0 and self._call(f"test -s {job}/pid", 60).rc != 0:
            return CmdResult(r.rc, "could not start remote job: " + r.out, time.time() - t0)
        delay = 2.0
        while time.time() - t0 < timeout + 120:
            time.sleep(delay)
            delay = min(delay * 1.5, 15.0)
            poll = self._call(f"cat {job}/rc 2>/dev/null || echo __RUNNING__", 60)
            if poll.rc == 0 and "__RUNNING__" not in poll.out and poll.out.strip():
                rc = int(poll.out.strip().splitlines()[-1])
                out = self._call(f"cat {job}/out; rm -rf {job}", 120).out
                return CmdResult(rc, out, time.time() - t0, timed_out=(rc == 124))
        self._call(f"kill $(cat {job}/pid) 2>/dev/null", 60)
        return CmdResult(124, "remote job did not finish in time", time.time() - t0, timed_out=True)


class SSHRunner(RemoteRunner):
    """The other machine is reached with ssh; directories travel with rsync."""

    name = "ssh"

    def __init__(self, host: str, local_base: Path, remote_base: str, ssh_opts: list[str] | None = None,
                 detach_after: float = 30.0):
        super().__init__(local_base, remote_base, detach_after)
        self.host = host
        self.ssh_opts = ssh_opts if ssh_opts is not None else [
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=25", "-o", "ServerAliveInterval=15"]

    def _call(self, command: str, timeout: float, stdin: str | None = None) -> CmdResult:
        t0 = time.time()
        try:
            cp = subprocess.run(["ssh", *self.ssh_opts, self.host, command], input=stdin, capture_output=True,
                                text=True, timeout=timeout)
            return CmdResult(cp.returncode, cp.stdout + cp.stderr, time.time() - t0)
        except subprocess.TimeoutExpired:
            return CmdResult(124, "", time.time() - t0, timed_out=True)

    def _rsync(self, src: str, dst: str, mkdir: str | None = None) -> None:
        cmd = ["rsync", "-a", "--delete", "-e", "ssh " + " ".join(shlex.quote(o) for o in self.ssh_opts)]
        if mkdir:
            cmd += ["--rsync-path", f"mkdir -p {shlex.quote(mkdir)} && rsync"]
        cp = subprocess.run(cmd + [src, dst], capture_output=True, text=True, timeout=600)
        if cp.returncode != 0:
            raise RuntimeError(f"rsync failed ({cp.returncode}): {cp.stderr.strip()[:300]}")

    def push(self, p: Path) -> None:
        r = self.remote(p)
        self._rsync(str(Path(p).resolve()) + "/", f"{self.host}:{r}/", mkdir=r)

    def pull(self, p: Path) -> None:
        Path(p).mkdir(parents=True, exist_ok=True)
        self._rsync(f"{self.host}:{self.remote(p)}/", str(Path(p).resolve()) + "/")


# ------------------------------------------------------------------ executors
class Executor:
    mode = "dry-run"
    expects_ctrf = True  # the grading image has pytest-json-ctrf, so every graded run leaves a ctrf.json

    def __init__(self, pkg: Path, work: Path):
        self.pkg = Path(pkg).resolve()
        self.info = PackageInfo.load(self.pkg)
        self.work = Path(work).resolve()
        self.work.mkdir(parents=True, exist_ok=True)

    # each returns commands for the report even when nothing runs
    def build(self) -> tuple[bool, str, list[str], float]:
        raise NotImplementedError

    def run_agent(self, label: str, solution: bool) -> AgentRun:
        raise NotImplementedError

    def run_verifier(self, label: str, artifacts: dict[str, Path | None]) -> VerifierRun:
        raise NotImplementedError

    def close(self) -> None:
        """Give back what the executor holds (a rented sandbox). Called once, when the gates are done."""


def _limits(res: dict) -> list[str]:
    out = []
    if res.get("cpus"):
        out += ["--cpus", f"{float(res['cpus']):g}"]
    if res.get("memory_mb"):
        out += ["--memory", f"{int(res['memory_mb'])}m"]
    return out


class DockerExecutor(Executor):
    mode = "docker"

    def __init__(self, pkg: Path, work: Path, runner=None, build_args: dict[str, str] | None = None,
                 run_env: dict[str, str] | None = None, dry_run: bool = False):
        super().__init__(pkg, work)
        self.runner = runner or LocalRunner()
        self.build_args = {k: v for k, v in (build_args or {}).items() if v}
        self.run_env = {k: v for k, v in (run_env or {}).items() if v}
        self.dry_run = dry_run
        if dry_run:
            self.mode = "dry-run"
        from node3.pipeline.render import package_hash

        tag = package_hash(self.pkg)[:12]
        self.env_image = f"node3/{self.info.slug}:env-{tag}"
        self.ver_image = f"node3/{self.info.slug}:verifier-{tag}"
        self.staged = False

    # -- helpers
    def _stage(self) -> None:
        if not self.staged and not self.dry_run:
            helper = self.work / "collector"
            helper.mkdir(exist_ok=True)
            shutil.copyfile(Path(__file__).with_name("collect_file.py"), helper / "collect_file.py")
            self.runner.push(helper)
            self.runner.push(self.pkg)
            self.staged = True

    def close(self) -> None:
        getattr(self.runner, "close", lambda: None)()

    def _script(self, lines: list[str]) -> str:
        return "set -u\n" + "\n".join(lines) + "\n"

    def _exec(self, lines: list[str], timeout: float, label: str) -> CmdResult:
        if self.dry_run:
            return CmdResult(0, "(dry-run: not executed)", 0.0)
        return self.runner.exec_script(self._script(lines), timeout, label)

    def _collect(self, source: str, destination: str, limit: int) -> str:
        helper = self.runner.remote(self.work / "collector" / "collect_file.py")
        return shlex.join(["python3", helper, source, destination, str(limit)])

    @staticmethod
    def _marks(out: str, mark: str) -> list[str]:
        return [ln[len(mark):] for ln in out.splitlines() if ln.startswith(mark) and ln[len(mark):].isdigit()]

    # -- G3
    def build_commands(self) -> list[list[str]]:
        cmds = []
        for tag, ctx in ((self.env_image, "environment"), (self.ver_image, "tests")):
            args = ["docker", "build", "-t", tag]
            for k, v in sorted(self.build_args.items()):
                args += ["--build-arg", f"{k}={v}"]
            args.append(self.runner.remote(self.pkg / ctx))
            cmds.append(args)
        return cmds

    def build(self) -> tuple[bool, str, list[str], float]:
        cmds = self.build_commands()
        shown = [shlex.join(c) for c in cmds]
        if self.dry_run:
            return True, "dry-run: images not built", shown, 0.0
        self._stage()
        logs, t0 = [], time.time()
        for c in cmds:
            for attempt in range(1, 4):
                # the output of every step, so that a failure says why (what pip said) and a network
                # error inside a step is seen and tried again
                r = self.runner.exec_script("BUILDKIT_PROGRESS=plain " + shlex.join(c), 1800, "build")
                logs.append(f"$ {shlex.join(c)}  (attempt {attempt}, rc={r.rc}, {r.duration_s:.1f}s)\n{r.out[-4000:]}")
                if r.rc == 0:
                    break
                if not TRANSIENT_BUILD.search(r.out) or attempt == 3:
                    return False, "\n".join(logs), shown, time.time() - t0
        return True, "\n".join(logs), shown, time.time() - t0

    # -- agent phase
    def run_agent(self, label: str, solution: bool) -> AgentRun:
        self._stage()
        name = f"node3-agent-{uuid.uuid4().hex}"
        out_dir = self.work / name / "artifacts"
        out_dir.mkdir(parents=True, exist_ok=True)
        r_out = self.runner.remote(out_dir)
        net = "none" if self.info.agent_network == "no-network" else "bridge"
        env = [x for k, v in sorted(self.run_env.items()) for x in ("-e", f"{k}={v}")]
        create = ["docker", "create", "--name", name, "--network", net, *_limits(self.info.agent_res), *env,
                  self.env_image, "sleep", "infinity"]
        lines = [f"docker rm -f {name} >/dev/null 2>&1 || true",
                 f"{shlex.join(create)} >/dev/null || {{ echo 'docker create failed'; exit 90; }}",
                 f"docker start {name} >/dev/null || {{ docker rm -f {name} >/dev/null 2>&1; exit 90; }}",
                 "RC=0"]
        shown = [shlex.join(create), f"docker start {name}"]
        if solution:
            sol = self.runner.remote(self.pkg / "solution")
            cp = f"docker cp {shlex.quote(sol)} {name}:/solution"
            ex = f"timeout {int(self.info.agent_timeout)} docker exec {name} bash /solution/solve.sh"
            lines += [f"{cp} >/dev/null || {{ docker rm -f {name} >/dev/null 2>&1; exit 91; }}", f"{ex}; RC=$?"]
            shown += [cp, ex]
        lines.append(f"mkdir -p {shlex.quote(r_out)} || exit 91")
        arts = {}
        for index, path in enumerate(self.info.artifacts):
            filename = f"artifact-{index}"
            cp = self._collect(f"{name}:{path}", f"{r_out}/{filename}", MAX_ARTIFACT_BYTES)
            lines.append(f"{cp} || {{ docker rm -f {name} >/dev/null; exit 91; }}")
            shown.append(cp)
            arts[path] = out_dir / filename
        lines += [f"docker rm -f {name} >/dev/null", f"echo '{RC_MARK}'$RC"]
        shown.append(f"docker rm -f {name}")
        r = self._exec(lines, self.info.agent_timeout + 120, "agent")
        if not self.dry_run and r.rc == 0:
            self.runner.pull(out_dir)
        arts = {a: p if p.is_file() else None for a, p in arts.items()}
        rcs = self._marks(r.out, RC_MARK)
        infra = "" if (self.dry_run or (r.rc == 0 and rcs)) else f"agent phase did not complete (exit {r.rc}): {r.out[-500:]}"
        return AgentRun(label, int(rcs[-1]) if rcs else r.rc, arts, r.out, r.duration_s, shown, infra)

    # -- verifier phase
    def run_verifier(self, label: str, artifacts: dict[str, Path | None]) -> VerifierRun:
        self._stage()
        name = f"node3-verifier-{uuid.uuid4().hex}"
        base = self.work / name
        inbox = base / "inbox"
        inbox.mkdir(parents=True)
        for a, src in artifacts.items():
            if src is not None:
                dst = inbox / a.lstrip("/")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
        out_dir = base / "verifier"
        out_dir.mkdir(parents=True)
        if not self.dry_run:
            self.runner.push(base)
        r_in, r_out = self.runner.remote(inbox), self.runner.remote(out_dir)
        create = ["docker", "create", "--name", name, "--network", "none", *_limits(self.info.verifier_res),
                  self.ver_image, "bash", "/tests/test.sh"]
        lines = [f"docker rm -f {name} >/dev/null 2>&1 || true",
                 f"{shlex.join(create)} >/dev/null || {{ echo 'docker create failed'; exit 90; }}"]
        shown = [shlex.join(create)]
        for a, src in artifacts.items():
            if src is None:
                continue
            cp = f"docker cp {shlex.quote(r_in + a)} {name}:{shlex.quote(a)}"
            lines.append(f"{cp} >/dev/null || {{ docker rm -f {name} >/dev/null 2>&1; exit 91; }}")
            shown.append(cp)
        start = f"timeout {int(self.info.verifier_timeout)} docker start -a {name}"
        lines.append(f"{start}; RC=$?")
        shown.append(start)
        for filename in VERIFIER_FILES:
            cp = self._collect(f"{name}:/logs/verifier/{filename}", f"{r_out}/{filename}", MAX_REPORT_BYTES)
            lines.append(f"{cp} || {{ docker rm -f {name} >/dev/null; exit 91; }}")
            shown.append(cp)
        lines += [f"docker rm -f {name} >/dev/null", f"echo '{RC_MARK}'$RC"]
        shown.append(f"docker rm -f {name}")
        r = self._exec(lines, self.info.verifier_timeout + 120, "verifier")
        if not self.dry_run and r.rc == 0:
            self.runner.pull(out_dir)
        files = {p.name: p.read_text(errors="replace") for p in (out_dir / f for f in VERIFIER_FILES) if p.is_file()}
        rcs = self._marks(r.out, RC_MARK)
        infra = "" if (self.dry_run or (r.rc == 0 and rcs)) else f"verifier phase did not complete (exit {r.rc}): {r.out[-500:]}"
        return VerifierRun(label, int(rcs[-1]) if rcs else r.rc, files, r.out, r.duration_s, shown, infra)


SCRIPT_SUFFIXES = (".py", ".sh", ".r", ".jl")


def rebase(text: str, root: Path, tops: set[str]) -> str:
    """Absolute container paths in a script -> the same paths under the fake root (host mode only).
    ``tops`` are top-level folders such as /root or /tests; a script that uses TASK_ROOT is left alone."""
    if "TASK_ROOT" in text:
        return text
    pat = re.compile(r"(?<![\w.~}/-])(" + "|".join(re.escape(t) for t in sorted(tops, key=len, reverse=True)) + r")(?![\w.-])")
    return pat.sub(lambda m: str(root) + m.group(1), text)


class HostExecutor(Executor):
    """Fake container roots on the host; trusted code only, no isolation."""

    mode = "host"
    _ctrf: bool | None = None

    def _rebase_copies(self, folder: Path, root: Path) -> None:
        df = self.pkg / "environment" / "Dockerfile"
        named = list(self.info.artifacts) + re.findall(r"(?m)^\s*(?:WORKDIR|COPY\s+\S+|ADD\s+\S+)\s+(/\S+)",
                                                       df.read_text() if df.is_file() else "")
        tops = {"/tests", "/solution", "/logs"} | {"/" + p.strip("/").split("/")[0] for p in named if p.strip("/")}
        for f in sorted(folder.rglob("*")):
            if f.is_file() and f.suffix.lower() in SCRIPT_SUFFIXES:
                try:
                    text = f.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                f.write_text(rebase(text, root, tops), encoding="utf-8")

    def build(self) -> tuple[bool, str, list[str], float]:
        plan = DockerExecutor(self.pkg, self.work / "_plan", LocalRunner(), dry_run=True).build_commands()
        return True, "host mode: images not built", [shlex.join(c) for c in plan], 0.0

    def _agent_root(self, root: Path) -> None:
        """Interpret the agent Dockerfile's COPY / WORKDIR / mkdir lines into a fake root."""
        text = re.sub(r"\\\n", " ", (self.pkg / "environment" / "Dockerfile").read_text())
        for line in text.splitlines():
            m = re.match(r"^\s*(COPY|ADD)\s+(?!--)(\S+)\s+(\S+)\s*$", line)
            if m:
                src, dst = self.pkg / "environment" / m.group(2), root / m.group(3).lstrip("/")
                if src.is_dir():
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                elif m.group(1) == "ADD" and tarfile.is_tarfile(src):
                    unpack(src, dst)
                else:
                    dst = dst / src.name if m.group(3).endswith("/") else dst
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dst)
                continue
            m = re.match(r"^\s*RUN\s+mkdir\s+-p\s+(.+)$", line)
            if m:
                for d in m.group(1).split():
                    (root / d.lstrip("/")).mkdir(parents=True, exist_ok=True)
            m = re.match(r"^\s*WORKDIR\s+(\S+)", line)
            if m:
                (root / m.group(1).lstrip("/")).mkdir(parents=True, exist_ok=True)

    @property
    def expects_ctrf(self) -> bool:
        return self._has_ctrf()

    @staticmethod
    def _env(root: Path) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
        if sys.executable:  # the scripts say "python3": that is the Python node3 runs on, whatever comes first on PATH
            env["PATH"] = os.pathsep.join([os.path.dirname(sys.executable), env.get("PATH", os.defpath)])
        env.update({"TASK_ROOT": str(root), "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider"})
        return env

    def run_agent(self, label: str, solution: bool) -> AgentRun:
        root = self.work / label / "agent-root"
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        self._agent_root(root)
        t0, rc, log, cmds = time.time(), 0, "", []
        if solution:
            shutil.copytree(self.pkg / "solution", root / "solution")
            self._rebase_copies(root / "solution", root)
            cmd = ["bash", str(root / "solution" / "solve.sh")]
            cmds.append(f"TASK_ROOT={root} " + shlex.join(cmd))
            try:
                cp = subprocess.run(cmd, capture_output=True, text=True, env=self._env(root), cwd=root,
                                    timeout=min(self.info.agent_timeout, 3600))
                rc, log = cp.returncode, cp.stdout + cp.stderr
            except subprocess.TimeoutExpired:
                rc, log = 124, "timed out"
        arts = {a: (root / a.lstrip("/")) if (root / a.lstrip("/")).is_file() else None for a in self.info.artifacts}
        return AgentRun(label, rc, arts, log, time.time() - t0, cmds)

    @classmethod
    def _has_ctrf(cls) -> bool:
        if cls._ctrf is None:
            cls._ctrf = importlib.util.find_spec("pytest_jsonctrf") is not None or \
                importlib.util.find_spec("pytest_json_ctrf") is not None
        return cls._ctrf

    def run_verifier(self, label: str, artifacts: dict[str, Path | None]) -> VerifierRun:
        root = self.work / label / "verifier-root"
        if root.exists():
            shutil.rmtree(root)
        shutil.copytree(self.pkg / "tests", root / "tests")
        (root / "logs" / "verifier").mkdir(parents=True)
        for a, src in artifacts.items():
            if src is not None:
                dst = root / a.lstrip("/")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
        self._rebase_copies(root / "tests", root)
        script = (root / "tests" / "test.sh").read_text()
        if not self._has_ctrf():
            script = re.sub(r"--ctrf\s+\S+", "", script)
        host_sh = root / "host_test.sh"
        host_sh.write_text(script)
        t0 = time.time()
        cmd = ["bash", str(host_sh)]
        try:
            cp = subprocess.run(cmd, capture_output=True, text=True, env=self._env(root), cwd=root,
                                timeout=min(self.info.verifier_timeout, 3600))
            rc, log = cp.returncode, cp.stdout + cp.stderr
        except subprocess.TimeoutExpired:
            rc, log = 124, "timed out"
        out = root / "logs" / "verifier"
        files = {p.name: p.read_text(errors="replace") for p in sorted(out.iterdir()) if p.is_file()}
        return VerifierRun(label, rc, files, log, time.time() - t0, [f"TASK_ROOT={root} bash {host_sh}"])


def docker_available(runner=None) -> bool:
    runner = runner or LocalRunner()
    if isinstance(runner, LocalRunner) and shutil.which("docker") is None:
        return False
    r = runner.exec_script("docker info --format '{{.ServerVersion}}'", 25, "probe")
    return r.rc == 0 and bool(r.out.strip())
