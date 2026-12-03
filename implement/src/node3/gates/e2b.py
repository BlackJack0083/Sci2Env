"""Docker inside an E2B sandbox (``--sandbox e2b``).

The sandbox is a rented machine with a Docker daemon in it. node3 uses it the way it uses a Docker host
reached over ssh: the package is copied there, the two images are built there, the agent and verifier
containers run there, the artifacts and the verifier's files are copied back. What is checked, and how,
is the docker plan of ``gates/sandbox.py``, unchanged, so a run that passes is VERIFIED like any other.

One sandbox serves one round of the gates and is shut down when the round ends, whatever happened in it.
If node3 itself is killed, the sandbox ends when its time is up (NODE3_E2B_TIMEOUT).

Settings, all from the environment:

  E2B_API_KEY, E2B_API_URL, E2B_DOMAIN   read by the e2b package itself (and SSL_CERT_FILE where the
                                         service has its own certificate authority)
  NODE3_E2B_TEMPLATE   template the sandbox is made from (default: node3-docker). It must have a Docker
                       daemon; ``scripts/e2b_template`` builds one. If it has /opt/node3/ready.sh, node3
                       runs that once per sandbox before it uses Docker.
  NODE3_E2B_TIMEOUT    seconds a sandbox may live (default: 3600)
  NODE3_E2B_HEADERS    extra headers for the service, ``Name=value,Name=value`` (a site's pool selector)

The key stays in node3's own process: commands in the sandbox get no variable of node3's environment, and
containers get only the ones named on their command line.

The e2b package is imported only when a sandbox is asked for: ``pip install 'e2b>=2'``.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

from node3.gates.sandbox import CmdResult, RemoteRunner, SandboxUnavailable
from node3.pipeline.archive import unpack

DEFAULT_TEMPLATE = "node3-docker"
DEFAULT_LIFETIME = 3600
USER = "root"  # the docker socket belongs to root
TRANSFER_TIMEOUT = 600.0
READY = "if [ -x /opt/node3/ready.sh ]; then /opt/node3/ready.sh || exit 1; fi; docker info --format '{{.ServerVersion}}'"


def _say(exc: Exception, env) -> str:
    """An error of the service in one line, without the key should the service have quoted it."""
    text = f"{type(exc).__name__}: {' '.join(str(exc).split())}"[:400]
    key = (env.get("E2B_API_KEY") or "").strip()
    return text.replace(key, "***") if key else text


class E2BRunner(RemoteRunner):
    """The other machine is an E2B sandbox; directories travel as one tar through its file API.

    ``sandbox`` is an ``e2b.Sandbox`` (or anything with its ``commands.run``, ``files.write``,
    ``files.read`` and ``kill``)."""

    name = "e2b"

    def __init__(self, sandbox, local_base: Path, remote_base: str = "/work/node3", detach_after: float = 30.0):
        super().__init__(local_base, remote_base, detach_after)
        self.sandbox = sandbox

    def _tmp(self) -> str:
        return f"{self.remote_base}/.transfer/{uuid.uuid4().hex[:12]}"

    def _call(self, command: str, timeout: float, stdin: str | None = None) -> CmdResult:
        t0 = time.time()
        try:
            if stdin is not None:  # the command API has no input stream: the input goes there as a file
                tmp = self._tmp()
                self.sandbox.files.write(tmp, stdin, user=USER)
                command = f"({command}) < {tmp}; rc=$?; rm -f {tmp}; exit $rc"
            r = self.sandbox.commands.run(command, user=USER, timeout=timeout)
            return CmdResult(r.exit_code, (r.stdout or "") + (r.stderr or ""), time.time() - t0)
        except Exception as exc:  # noqa: BLE001 - the SDK's own exception classes, told apart without importing it
            code = getattr(exc, "exit_code", None)
            if isinstance(code, int):  # a command that exits with an error arrives as an exception with its output
                out = (getattr(exc, "stdout", "") or "") + (getattr(exc, "stderr", "") or "")
                return CmdResult(code, out, time.time() - t0)
            if "Timeout" in type(exc).__name__:
                return CmdResult(124, "", time.time() - t0, timed_out=True)
            return CmdResult(255, f"sandbox call failed: {type(exc).__name__}: {str(exc)[:300]}", time.time() - t0)

    def push(self, p: Path) -> None:
        dst, tmp = shlex.quote(self.remote(p)), self._tmp()
        with tempfile.TemporaryFile() as fh:
            with tarfile.open(fileobj=fh, mode="w:gz", compresslevel=1) as tar:
                tar.add(Path(p).resolve(), arcname=".")
            fh.seek(0)
            self.sandbox.files.write(tmp, fh, user=USER, request_timeout=TRANSFER_TIMEOUT)
        r = self._call(f"rm -rf {dst} && mkdir -p {dst} && tar --no-same-owner -xzf {tmp} -C {dst}; rc=$?; rm -f {tmp}; exit $rc",
                       TRANSFER_TIMEOUT)
        if r.rc != 0:
            raise RuntimeError(f"could not copy {Path(p).name}/ into the sandbox ({r.rc}): {r.out.strip()[-300:]}")

    def pull(self, p: Path) -> None:
        src, tmp = shlex.quote(self.remote(p)), self._tmp()
        r = self._call(f"mkdir -p {src} {shlex.quote(self.remote_base)}/.transfer && tar -czf {tmp} -C {src} .", TRANSFER_TIMEOUT)
        if r.rc != 0:
            raise RuntimeError(f"could not pack {Path(p).name}/ in the sandbox ({r.rc}): {r.out.strip()[-300:]}")
        data = self.sandbox.files.read(tmp, format="bytes", user=USER, request_timeout=TRANSFER_TIMEOUT)
        self._call(f"rm -f {tmp}", 60)
        dst = Path(p)
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir(parents=True)
        with tempfile.TemporaryDirectory() as tmp_dir:
            tar_path = Path(tmp_dir) / "pulled.tgz"
            tar_path.write_bytes(bytes(data))
            unpack(tar_path, dst)  # files and folders only, nothing outside dst: what comes back was written by code under test

    def close(self) -> None:
        sandbox, self.sandbox = self.sandbox, None
        if sandbox is None:
            return
        try:
            sandbox.kill()
        except Exception as exc:  # noqa: BLE001
            print(f"node3: the sandbox could not be shut down ({type(exc).__name__}); it ends by itself when its time is up",
                  file=sys.stderr)


def settings(env=None) -> dict:
    """Template, lifetime and extra headers, as the environment names them."""
    env = os.environ if env is None else env
    raw = (env.get("NODE3_E2B_TIMEOUT") or "").strip()
    try:
        life = int(raw) if raw else DEFAULT_LIFETIME
    except ValueError:
        raise SandboxUnavailable(f"NODE3_E2B_TIMEOUT is not a number of seconds: {raw!r}") from None
    if life <= 0:
        raise SandboxUnavailable(f"NODE3_E2B_TIMEOUT is not a number of seconds: {raw!r}")
    pairs = [pair.split("=", 1) for pair in (env.get("NODE3_E2B_HEADERS") or "").split(",") if pair.strip()]
    if any(len(pair) != 2 or not pair[0].strip() for pair in pairs):
        raise SandboxUnavailable("NODE3_E2B_HEADERS is not of the form Name=value,Name=value")
    return {"template": (env.get("NODE3_E2B_TEMPLATE") or "").strip() or DEFAULT_TEMPLATE, "timeout": life,
            "headers": {name.strip(): value.strip() for name, value in pairs}}


def open_sandbox(local_base: Path, env=None, create=None) -> E2BRunner:
    """Start a sandbox and make sure Docker answers in it. Raises SandboxUnavailable with the reason.
    ``create`` stands in for ``e2b.Sandbox.create`` in tests."""
    env = os.environ if env is None else env
    cfg = settings(env)
    if create is None:
        try:
            from e2b import Sandbox
        except ImportError:
            raise SandboxUnavailable("the e2b package is not installed (pip install 'e2b>=2')") from None
        create = Sandbox.create
    opts = {"api_headers": cfg["headers"]} if cfg["headers"] else {}
    try:
        sandbox = create(template=cfg["template"], timeout=cfg["timeout"], metadata={"purpose": "node3"}, **opts)
    except Exception as exc:  # noqa: BLE001 - no key, no route, no free sandbox, no such template: all mean "none to be had"
        raise SandboxUnavailable(f"no sandbox from template {cfg['template']!r}: {_say(exc, env)}") from None
    runner = E2BRunner(sandbox, local_base)
    try:
        r = runner._call(READY, 180)
    except BaseException:
        runner.close()
        raise
    if r.rc != 0 or not r.out.strip():
        runner.close()
        raise SandboxUnavailable(f"Docker does not answer in a sandbox from template {cfg['template']!r}: "
                                 f"{' '.join(r.out.split())[-300:] or 'no output'}")
    return runner
