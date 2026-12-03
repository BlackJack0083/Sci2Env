"""Docker inside an E2B sandbox: how node3 reaches the sandbox (commands, directories there and back),
how it gets one and gives it back, and what a run says when there is none. No test touches the service:
the sandbox is a local folder and a local bash."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from node3.cli import main
from node3.gates import e2b
from node3.gates.e2b import E2BRunner, open_sandbox, settings
from node3.gates.sandbox import CmdResult, SandboxUnavailable
from node3.pipeline import orchestrator
from node3.pipeline.orchestrator import RunConfig, gate_package

KEY = "e2b_made-up-key-0123456789abcdef"


class Exit(Exception):
    """What the SDK raises for a command that ends with an error: the result travels in the exception."""

    def __init__(self, exit_code: int, stdout: str, stderr: str):
        super().__init__(f"exit {exit_code}")
        self.exit_code, self.stdout, self.stderr = exit_code, stdout, stderr


class TimeoutException(Exception):
    pass


class FakeSandbox:
    """Stands in for ``e2b.Sandbox``: its commands run in a local bash, its files are local files."""

    def __init__(self, base: Path, docker: str = "echo 'no docker in this test' >&2; exit 1"):
        self.commands = self.files = self
        self.calls: list[str] = []
        self.killed = 0
        bin_dir = base / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        for name, body in (("timeout", 'shift\nexec "$@"'), ("docker", docker)):  # macOS has no timeout(1)
            (bin_dir / name).write_text(f"#!/bin/bash\n{body}\n")
            (bin_dir / name).chmod(0o755)
        # COPYFILE_DISABLE: the tar of macOS would add its own "._name" entries, which a sandbox's tar never does
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "COPYFILE_DISABLE": "1"}

    def run(self, cmd, user=None, timeout=60, **kw):
        assert user == "root"
        self.calls.append(cmd)
        cp = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout, env=self.env)
        if cp.returncode != 0:
            raise Exit(cp.returncode, cp.stdout, cp.stderr)
        return SimpleNamespace(exit_code=0, stdout=cp.stdout, stderr=cp.stderr)

    def write(self, path, data, user=None, request_timeout=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)  # the service makes the folders on the way
        data = data.read() if hasattr(data, "read") else data
        Path(path).write_bytes(data.encode() if isinstance(data, str) else data)

    def read(self, path, format="text", user=None, request_timeout=None):
        assert format == "bytes"
        return bytearray(Path(path).read_bytes())

    def kill(self):
        self.killed += 1
        return True


@pytest.fixture
def box(tmp_path):
    sandbox = FakeSandbox(tmp_path)
    (tmp_path / "local").mkdir()
    return SimpleNamespace(sandbox=sandbox, local=tmp_path / "local", remote=tmp_path / "remote",
                           runner=E2BRunner(sandbox, tmp_path / "local", str(tmp_path / "remote"), detach_after=0.0))


# ------------------------------------------------------------------ settings
def test_settings_come_from_the_environment():
    assert settings({}) == {"template": "node3-docker", "timeout": 3600, "headers": {}}
    env = {"NODE3_E2B_TEMPLATE": " my-docker ", "NODE3_E2B_TIMEOUT": "900", "NODE3_E2B_HEADERS": "X-Pool=test, X-Team = a=b"}
    assert settings(env) == {"template": "my-docker", "timeout": 900, "headers": {"X-Pool": "test", "X-Team": "a=b"}}
    for bad in ({"NODE3_E2B_TIMEOUT": "an hour"}, {"NODE3_E2B_TIMEOUT": "0"}, {"NODE3_E2B_HEADERS": "X-Pool"},
                {"NODE3_E2B_HEADERS": "=test"}):
        with pytest.raises(SandboxUnavailable):
            settings(bad)


# ------------------------------------------------------------------ directories there and back
def test_a_directory_goes_to_the_sandbox_and_replaces_what_was_there(box):
    pkg = box.local / "tasks" / "t"
    (pkg / "tests").mkdir(parents=True)
    (pkg / "tests" / "test.sh").write_text("echo graded\n")
    (pkg / "tests" / "test.sh").chmod(0o755)
    (pkg / "task.toml").write_text("x = 1\n")
    there = box.remote / "tasks" / "t"
    assert box.runner.remote(pkg) == str(there)
    (there / "old").mkdir(parents=True)
    (there / "old" / "left-over.txt").write_text("from an earlier round")
    box.runner.push(pkg)
    assert sorted(p.relative_to(there).as_posix() for p in there.rglob("*")) == ["task.toml", "tests", "tests/test.sh"]
    assert (there / "tests" / "test.sh").read_text() == "echo graded\n" and os.access(there / "tests" / "test.sh", os.X_OK)
    assert not list((box.remote / ".transfer").iterdir())  # the tar it travelled in is gone


def test_a_directory_comes_back_as_plain_files_and_replaces_the_local_one(box):
    out = box.local / "runs" / "t" / "work" / "oracle" / "artifacts"
    out.mkdir(parents=True)
    (out / "stale.json").write_text("from an earlier run")
    there = box.remote / "runs" / "t" / "work" / "oracle" / "artifacts"
    (there / "root").mkdir(parents=True)
    (there / "root" / "result.json").write_text('{"period_day": 2.7}')
    (there / "root" / "link").symlink_to("/etc/passwd")  # code under test wrote this folder
    box.runner.pull(out)
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == ["root", "root/result.json"]
    assert (out / "root" / "result.json").read_text() == '{"period_day": 2.7}'
    assert not list((box.remote / ".transfer").iterdir())


def test_a_folder_that_is_not_there_comes_back_empty(box):
    out = box.local / "runs" / "t" / "work" / "nop" / "artifacts"
    box.runner.pull(out)
    assert out.is_dir() and not list(out.iterdir())


def test_what_comes_back_cannot_leave_its_folder(box, tmp_path):
    def read(path, format="text", user=None, request_timeout=None):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("../../escaped.txt")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"hi"))
        return bytearray(buf.getvalue())

    box.sandbox.read = read
    out = box.local / "runs" / "t" / "work" / "oracle" / "artifacts"
    with pytest.raises(ValueError, match="outside"):
        box.runner.pull(out)
    assert not list(tmp_path.rglob("escaped.txt"))


def test_a_failed_copy_is_an_error_and_not_a_silent_gap(box):
    pkg = box.local / "tasks" / "t"
    pkg.mkdir(parents=True)
    box.sandbox.run = lambda cmd, **kw: (_ for _ in ()).throw(Exit(2, "", "tar: No space left on device"))
    with pytest.raises(RuntimeError, match="No space left on device"):
        box.runner.push(pkg)
    with pytest.raises(RuntimeError, match="No space left on device"):
        box.runner.pull(pkg)


# ------------------------------------------------------------------ commands
def test_a_command_gives_its_exit_code_and_output(box):
    done = box.runner._call("echo out; echo err >&2", 30)
    assert isinstance(done, CmdResult) and (done.rc, done.out, done.timed_out) == (0, "out\nerr\n", False)
    failed = box.runner._call("echo before; exit 7", 30)
    assert (failed.rc, failed.out, failed.timed_out) == (7, "before\n", False)


def test_a_command_reads_its_input_from_a_file_that_is_removed_again(box):
    r = box.runner._call("bash -s", 30, stdin="echo from the script\nexit 3\n")
    assert (r.rc, r.out) == (3, "from the script\n")
    assert not list((box.remote / ".transfer").iterdir())


def test_a_call_that_hangs_or_breaks_is_a_result_not_an_exception(box):
    box.sandbox.run = lambda cmd, **kw: (_ for _ in ()).throw(TimeoutException("context deadline exceeded"))
    r = box.runner._call("sleep 100", 1)
    assert (r.rc, r.timed_out) == (124, True)
    box.sandbox.run = lambda cmd, **kw: (_ for _ in ()).throw(ConnectionError("the sandbox was not found"))
    r = box.runner._call("true", 1)
    assert r.rc == 255 and "ConnectionError: the sandbox was not found" in r.out and not r.timed_out


def test_a_long_script_runs_as_a_job_in_the_sandbox(box):
    r = box.runner.exec_script("set -u\necho one\necho two >&2\nexit 5\n", 600, "build")
    assert (r.rc, r.out.split()) == (5, ["one", "two"])
    assert any("nohup" in c for c in box.sandbox.calls)  # started, then asked for: no call lasts as long as the job
    assert not list((box.remote / ".jobs").iterdir())


# ------------------------------------------------------------------ getting a sandbox and giving it back
def test_a_sandbox_is_asked_for_with_the_settings_and_made_ready(tmp_path):
    asked = {}
    sandbox = FakeSandbox(tmp_path, docker="echo 20.10.24")

    def create(**kw):
        asked.update(kw)
        return sandbox

    env = {"E2B_API_KEY": KEY, "NODE3_E2B_TEMPLATE": "my-docker", "NODE3_E2B_TIMEOUT": "1200", "NODE3_E2B_HEADERS": "X-Pool=test"}
    runner = open_sandbox(tmp_path, env, create)
    assert asked == {"template": "my-docker", "timeout": 1200, "metadata": {"purpose": "node3"}, "api_headers": {"X-Pool": "test"}}
    assert isinstance(runner, E2BRunner) and runner.name == "e2b" and sandbox.killed == 0
    assert "/opt/node3/ready.sh" in sandbox.calls[0] and "docker info" in sandbox.calls[0]
    runner.close()
    runner.close()
    assert sandbox.killed == 1
    asked.clear()
    open_sandbox(tmp_path, {}, create)
    assert asked == {"template": "node3-docker", "timeout": 3600, "metadata": {"purpose": "node3"}}  # no header: none sent


def test_no_sandbox_says_why_and_never_shows_the_key(tmp_path):
    def create(**kw):
        raise RuntimeError(f"429: the team has 3 sandboxes running\n(key {KEY})")

    with pytest.raises(SandboxUnavailable) as exc:
        open_sandbox(tmp_path, {"E2B_API_KEY": KEY}, create)
    said = str(exc.value)
    assert "'node3-docker'" in said and "429: the team has 3 sandboxes running" in said and KEY not in said and "***" in said


def test_a_sandbox_without_docker_is_given_back(tmp_path):
    sandbox = FakeSandbox(tmp_path)  # its docker fails
    with pytest.raises(SandboxUnavailable, match="Docker does not answer.*no docker in this test"):
        open_sandbox(tmp_path, {}, lambda **kw: sandbox)
    assert sandbox.killed == 1


def test_a_sandbox_is_given_back_when_making_it_ready_is_interrupted(tmp_path):
    sandbox = FakeSandbox(tmp_path)
    sandbox.run = lambda cmd, **kw: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        open_sandbox(tmp_path, {}, lambda **kw: sandbox)
    assert sandbox.killed == 1


def test_without_the_e2b_package_there_is_no_sandbox(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "e2b", None)  # makes the import fail, also where the package is installed
    with pytest.raises(SandboxUnavailable, match="e2b package is not installed"):
        open_sandbox(tmp_path, {})


def test_a_sandbox_that_cannot_be_shut_down_does_not_fail_the_run(tmp_path, capsys):
    sandbox = FakeSandbox(tmp_path)
    sandbox.kill = lambda: (_ for _ in ()).throw(ConnectionError("no route"))
    E2BRunner(sandbox, tmp_path).close()
    assert "could not be shut down" in capsys.readouterr().err


# ------------------------------------------------------------------ the gates
@pytest.fixture
def rented(tmp_path, monkeypatch, simulated_docker):
    """``--sandbox e2b`` gets a stand-in sandbox, whose docker fails every build."""
    sandboxes: list[FakeSandbox] = []

    def stand_in(local_base, env=None, create=None):
        sandboxes.append(FakeSandbox(tmp_path / f"sandbox{len(sandboxes)}"))
        return E2BRunner(sandboxes[-1], local_base, str(tmp_path / f"sandbox{len(sandboxes) - 1}" / "remote"), detach_after=0.0)

    monkeypatch.setattr(orchestrator, "make_executor", simulated_docker)  # the real one
    monkeypatch.setattr(e2b, "open_sandbox", stand_in)
    return sandboxes


def test_the_gates_run_docker_in_the_sandbox_and_give_it_back(example_dir, tmp_path, rented):
    rep = orchestrator.run(example_dir, RunConfig(sandbox="e2b", out_root=tmp_path / "build"))
    (sandbox,) = rented
    assert sandbox.killed == 1
    assert (rep.sandbox, rep.docker_host) == ("docker", "e2b")  # what ran is docker: the report says so, and where
    assert next(s.detail for s in rep.stages if s.stage == "GateRunner") == "sandbox=docker (e2b)"
    report = (tmp_path / "build" / "runs" / rep.task / "verification_report.md").read_text()
    assert "沙箱 `docker`（E2B 沙箱里的 Docker）" in report
    build = next(g for g in rep.gates if g.gate == "build")
    assert (build.status, build.mode) == ("FAIL", "docker") and "no docker in this test" in build.evidence["log_tail"]
    assert rep.verdict == "NEEDS_ENGINEER"
    staged = tmp_path / "sandbox0" / "remote" / Path(rep.package_dir).relative_to((tmp_path / "build").resolve())
    assert (staged / "task.toml").is_file() and (staged / "environment" / "Dockerfile").is_file()  # the package went there


def test_the_sandbox_goes_back_when_a_gate_raises(pkg_copy, tmp_path, rented, monkeypatch):
    def boom(self):
        raise RuntimeError("a bug in a gate")

    monkeypatch.setattr("node3.gates.runner.GateRunner.run", boom)
    with pytest.raises(RuntimeError, match="a bug in a gate"):
        gate_package(pkg_copy(), RunConfig(sandbox="e2b", out_root=tmp_path / "sci2env"))
    assert [s.killed for s in rented] == [1]


def test_the_sandbox_goes_back_when_the_package_cannot_be_read(pkg_copy, tmp_path, rented):
    pkg = pkg_copy()
    (pkg / "task.toml").write_text("this is [not toml\n")
    with pytest.raises(Exception, match="(?i)toml|invalid|expected"):
        orchestrator.make_executor(pkg, RunConfig(sandbox="e2b", out_root=tmp_path / "sci2env"))
    assert [s.killed for s in rented] == [1]


def test_without_a_sandbox_there_is_a_report_and_nothing_is_written(task_copy, tmp_path, capsys):
    """The stand-in of the tests has none to give (conftest): what a wrong key or a full quota looks like."""
    task = task_copy()
    before = sorted((p.relative_to(task).as_posix(), p.read_bytes()) for p in task.rglob("*") if p.is_file())
    assert main(["implement", str(task), "--sandbox", "e2b", "-o", str(tmp_path / "build")]) == 1
    assert sorted((p.relative_to(task).as_posix(), p.read_bytes()) for p in task.rglob("*") if p.is_file()) == before
    said = capsys.readouterr().out
    assert "没有可用的 E2B 沙箱" in said and "verdict: NEEDS_ENGINEER" in said and "not written back" in said
    report = (tmp_path / "build" / "runs" / task.name / "verification_report.md").read_text()
    assert "没有可用的 E2B 沙箱" in report and "no sandbox service in the tests" in report


def test_only_the_sandbox_mode_changes_what_sigterm_does(task_copy, tmp_path, monkeypatch):
    armed = []
    monkeypatch.setattr("node3.cli._exit_on_sigterm", lambda: armed.append(True))
    main(["implement", str(task_copy()), "--sandbox", "dry-run", "-o", str(tmp_path / "build")])
    assert armed == []  # the other modes hold nothing that outlives node3
    main(["implement", str(task_copy()), "--sandbox", "e2b", "-o", str(tmp_path / "build2")])
    assert armed == [True]


def test_a_cancelled_run_leaves_through_the_clean_up():
    """SIGTERM would end node3 on the spot and leave the sandbox running. Armed, it becomes an exit that runs
    the clean-up (the ``finally`` that gives the sandbox back). In a process of its own: it is about signals."""
    code = ("import os, signal, time\n"
            "from node3.cli import _exit_on_sigterm\n"
            "_exit_on_sigterm()\n"
            "try:\n"
            "    os.kill(os.getpid(), signal.SIGTERM)\n"
            "    time.sleep(30)\n"
            "    print('not interrupted')\n"
            "finally:\n"
            "    print('sandbox given back')\n")
    src = Path(__file__).resolve().parents[1] / "src"
    cp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                        env={**os.environ, "PYTHONPATH": f"{src}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"})
    assert (cp.returncode, cp.stdout.split("\n")[0]) == (143, "sandbox given back"), cp.stderr
