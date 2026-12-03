"""Executors: the docker command plan (separate-verifier semantics), ssh path mapping, host mode."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

from node3.gates.sandbox import CmdResult, DockerExecutor, HostExecutor, LocalRunner, PackageInfo, SSHRunner


def test_package_info(built):
    info = PackageInfo.load(built["sci2env"])
    assert info.artifacts == ["/root/results/modal_parameters.csv"]
    assert info.agent_network == "public" and info.verifier_res["network_mode"] == "no-network"


def _dry(pkg: Path, tmp_path: Path, **kw) -> DockerExecutor:
    return DockerExecutor(pkg, tmp_path / "work", LocalRunner(), dry_run=True, **kw)


def test_build_plan_passes_site_build_args(built, tmp_path):
    ex = _dry(built["sci2env"], tmp_path, build_args={"PIP_INDEX_URL": "http://mirror/simple", "PIP_TRUSTED_HOST": ""})
    ok, _, cmds, _ = ex.build()
    assert ok and len(cmds) == 2
    assert all("--build-arg PIP_INDEX_URL=http://mirror/simple" in c for c in cmds)
    assert not any("PIP_TRUSTED_HOST" in c for c in cmds)  # empty values are dropped
    assert cmds[0].endswith("/environment") and cmds[1].endswith("/tests")


class _Builds(LocalRunner):
    """A runner whose docker builds end as scripted."""

    def __init__(self, *results: CmdResult):
        self.results, self.scripts = list(results), []

    def exec_script(self, script, timeout, label):
        self.scripts.append(script)
        return self.results.pop(0)


def test_a_failed_build_says_why_and_a_network_error_is_tried_again(built, tmp_path):
    slow = CmdResult(1, "#8 12.3 ReadTimeoutError: HTTPConnectionPool(host='mirror'): Read timed out.\nERROR: failed to solve", 9.0)
    runner = _Builds(slow, CmdResult(0, "#9 DONE", 3.0), CmdResult(0, "#9 DONE", 3.0))
    ok, log, cmds, _ = DockerExecutor(built["sci2env"], tmp_path / "work", runner).build()
    assert ok and len(runner.scripts) == 3 and "attempt 2, rc=0" in log and "Read timed out" in log
    assert all(s.startswith("BUILDKIT_PROGRESS=plain docker build -t node3/") for s in runner.scripts)
    assert not any(" -q " in c for c in cmds)  # quiet mode would hide what a step printed
    wrong = CmdResult(1, "#8 4.1 ERROR: No matching distribution found for numpy==99.0\nERROR: failed to solve", 5.0)
    runner = _Builds(wrong)
    ok, log, _, _ = DockerExecutor(built["sci2env"], tmp_path / "work2", runner).build()
    assert not ok and len(runner.scripts) == 1 and "No matching distribution found for numpy==99.0" in log
    runner = _Builds(slow, slow, slow)
    ok, log, _, _ = DockerExecutor(built["sci2env"], tmp_path / "work3", runner).build()
    assert not ok and len(runner.scripts) == 3 and "attempt 3, rc=1" in log


def test_agent_plan_oracle_vs_nop(built, tmp_path):
    ex = _dry(built["sci2env"], tmp_path)
    oracle = " \n".join(ex.run_agent("oracle", True).commands)
    nop = " \n".join(ex.run_agent("nop", False).commands)
    assert "--network bridge" in oracle and "--cpus 1 --memory 2048m" in oracle
    assert "/solution" in oracle and "bash /solution/solve.sh" in oracle
    assert "/solution" not in nop and "solve.sh" not in nop
    for plan in (oracle, nop):  # artifacts are copied out by whitelist, then the container is destroyed
        assert ":/root/results/modal_parameters.csv" in plan and "docker rm -f" in plan


def test_verifier_plan_is_fresh_offline_and_limited(built, tmp_path):
    ex = _dry(built["sci2env"], tmp_path)
    src = tmp_path / "a.csv"
    src.write_text("x\n")
    plan = ex.run_verifier("oracle", {"/root/results/modal_parameters.csv": src}).commands
    create = plan[0]
    assert create.startswith("docker create") and "--network none" in create and "--memory 2048m" in create
    assert create.endswith("bash /tests/test.sh") and "verifier-" in create
    assert any(c.startswith("docker cp") and c.endswith(":/root/results/modal_parameters.csv") for c in plan)
    assert any(":/logs/verifier/reward.txt" in c for c in plan)


def test_missing_artifact_is_not_copied_in(built, tmp_path):
    ex = _dry(built["sci2env"], tmp_path)
    plan = ex.run_verifier("nop", {"/root/results/modal_parameters.csv": None}).commands
    assert not any(":/root/results" in c for c in plan)


def test_no_network_agent_gets_network_none(pkg_copy, tmp_path):
    pkg = pkg_copy("sci2env")
    p = pkg / "task.toml"
    p.write_text(p.read_text().replace('gpus = 0\nnetwork_mode = "public"', 'gpus = 0\nnetwork_mode = "no-network"'))
    ex = _dry(pkg, tmp_path)
    assert "--network none" in ex.run_agent("oracle", True).commands[0]


def test_ssh_runner_maps_paths_under_the_build_root(tmp_path):
    r = SSHRunner("user@host", tmp_path, "/data/runs/")
    assert r.remote(tmp_path / "tasks" / "a" / "b") == "/data/runs/tasks/a/b"


def test_image_tags_follow_the_package_hash(built, tmp_path, pkg_copy):
    a = _dry(built["sci2env"], tmp_path / "1")
    b = _dry(built["sci2env"], tmp_path / "2")
    assert a.env_image == b.env_image and a.env_image != a.ver_image
    other = pkg_copy("sci2env")
    (other / "solution" / "solve.sh").write_text((other / "solution" / "solve.sh").read_text() + "\n# change\n")
    assert _dry(other, tmp_path / "3").env_image != a.env_image


def test_host_executor_builds_fake_roots(built, tmp_path):
    ex = HostExecutor(built["sci2env"], tmp_path / "work")
    run = ex.run_agent("nop", False)
    root = tmp_path / "work" / "nop" / "agent-root"
    assert (root / "root" / "data" / "index.csv").is_file()  # COPY interpreted
    assert (root / "root" / "results").is_dir()  # RUN mkdir -p interpreted
    assert not (root / "solution").exists() and not (root / "tests").exists()
    assert run.artifacts == {"/root/results/modal_parameters.csv": None}
    ver = ex.run_verifier("nop", run.artifacts)
    assert ver.rc == 0 and '"reward": 0.0' in ver.files["reward-details.json"]
    assert not (tmp_path / "work" / "nop" / "verifier-root" / "root" / "data").exists()  # verifier never sees inputs


def test_host_mode_uses_the_python_node3_runs_on(built, tmp_path, monkeypatch):
    """A venv that is not activated is not on PATH; the task's scripts just say ``python3``."""
    decoy = tmp_path / "bin" / "python3"
    decoy.parent.mkdir()
    decoy.write_text("#!/bin/sh\nexit 97\n")
    decoy.chmod(0o755)
    monkeypatch.setenv("PATH", f"{decoy.parent}{os.pathsep}{os.environ['PATH']}")
    ex = HostExecutor(built["tbsci"], tmp_path / "work")
    run = ex.run_agent("oracle", True)
    assert run.rc == 0 and all(run.artifacts.values()), run.log
    ver = ex.run_verifier("oracle", run.artifacts)
    assert ver.files["reward.txt"].strip() == "1", ver.log


def test_code_under_test_never_sees_a_credential(built, tmp_path, monkeypatch):
    """Host mode runs the task's scripts with node3's environment, minus everything named like a secret."""
    for name in ("SCI2ENV_MODEL_KEY", "SCI2ENV_REVIEW_API_KEY", "GH_TOKEN", "ANTHROPIC_API_KEY", "DB_PASSWORD", "MY_SECRET"):
        monkeypatch.setenv(name, "s3cr3t-value")
    monkeypatch.setenv("SCI2ENV_MODEL", "some-model")
    env = HostExecutor._env(tmp_path)
    assert "s3cr3t-value" not in env.values()
    assert env["SCI2ENV_MODEL"] == "some-model" and env["TASK_ROOT"] == str(tmp_path) and "PATH" in env
    pkg = tmp_path / "pkg"
    shutil.copytree(built["sci2env"], pkg)
    (pkg / "solution" / "solve.sh").write_text('#!/bin/bash\nenv > "$TASK_ROOT/seen.txt"\n')
    ex = HostExecutor(pkg, tmp_path / "work")
    ex.run_agent("oracle", True)
    seen = (tmp_path / "work" / "oracle" / "agent-root" / "seen.txt").read_text()
    assert "SCI2ENV_MODEL=some-model" in seen and "s3cr3t-value" not in seen


class _LocalSSH(SSHRunner):
    """ssh replaced by a local bash. Like ssh, subprocess.run returns only once nothing holds the output open."""

    def __init__(self, base: Path):
        super().__init__("user@host", base, str(base / "remote"), detach_after=0.0)
        self.calls: list[tuple[str, float]] = []
        shim = base / "bin" / "timeout"  # macOS has no timeout(1)
        shim.parent.mkdir(parents=True)
        shim.write_text('#!/bin/bash\nshift\nexec "$@"\n')
        shim.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{shim.parent}:{os.environ['PATH']}"}

    def _call(self, command: str, timeout: float, stdin: str | None = None) -> CmdResult:
        t0 = time.time()
        cp = subprocess.run(["bash", "-c", command], input=stdin or "", capture_output=True, text=True,
                            timeout=timeout, env=self.env)
        self.calls.append((command, time.time() - t0))
        return CmdResult(cp.returncode, cp.stdout + cp.stderr, time.time() - t0)


def test_remote_start_does_not_wait_for_the_job(tmp_path):
    """Regression: the start call used to last as long as the job, so its 60 s limit failed every longer job."""
    r = _LocalSSH(tmp_path)
    res = r.exec_script("sleep 4; echo done", 60, "t")
    assert res.rc == 0 and res.out.strip() == "done"
    assert next(d for c, d in r.calls if "nohup" in c) < 2


def test_remote_job_is_collected_when_the_start_call_hangs(tmp_path):
    """The connection hung after the job had started: its result must still be read."""
    class Hangs(_LocalSSH):
        def _call(self, command, timeout, stdin=None):
            res = super()._call(command, timeout, stdin)
            return CmdResult(124, "", res.duration_s, timed_out=True) if "nohup" in command else res

    res = Hangs(tmp_path).exec_script("echo done", 60, "t")
    assert res.rc == 0 and res.out.strip() == "done"


def test_remote_start_that_really_fails_is_reported(tmp_path):
    class Refuses(_LocalSSH):
        def _call(self, command, timeout, stdin=None):
            return CmdResult(255, "connection refused", 0.0) if "nohup" in command else super()._call(command, timeout, stdin)

    res = Refuses(tmp_path).exec_script("echo done", 60, "t")
    assert res.rc == 255 and "could not start remote job" in res.out


def test_docker_names_and_directories_are_independent_of_fixture_ids(built, tmp_path):
    ex = _dry(built["sci2env"], tmp_path)
    run = ex.run_verifier("expert sample #2", {})
    assert all("expert sample #2" not in command for command in run.commands)
    assert all("expert sample #2" not in str(p) for p in ex.work.rglob("*"))


def test_collector_accepts_single_regular_file_only():
    import io
    import tarfile

    import pytest

    from node3.gates.collect_file import copy_member

    for types, limit, valid in [
        ([tarfile.REGTYPE], 4, True), ([tarfile.REGTYPE], 3, False),
        ([tarfile.REGTYPE, tarfile.REGTYPE], 8, False),
        ([tarfile.SYMTYPE], 4, False), ([tarfile.LNKTYPE], 4, False), ([tarfile.DIRTYPE], 4, False),
    ]:
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as archive:
            for kind in types:
                member = tarfile.TarInfo("result")
                member.type = kind
                member.size = 4 if kind == tarfile.REGTYPE else 0
                archive.addfile(member, io.BytesIO(b"data"))
        data.seek(0)
        output = io.BytesIO()
        with tarfile.open(fileobj=data, mode="r|") as archive:
            if valid:
                copy_member(archive, output, limit)
                assert output.getvalue() == b"data"
            else:
                with pytest.raises(ValueError):
                    copy_member(archive, output, limit)


def test_a_missing_file_is_not_an_error_whichever_docker_says_so(tmp_path, monkeypatch):
    """Docker 26 and Docker 20.10 word "no such file" differently. Both mean the solver wrote nothing there,
    which is what a Nop run looks like; anything else Docker complains about stays an error."""
    import io
    import tarfile

    import pytest

    from node3.gates.collect_file import collect

    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        member = tarfile.TarInfo("result")
        member.size = 4
        archive.addfile(member, io.BytesIO(b"data"))
    (tmp_path / "one.tar").write_bytes(data.getvalue())
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text('#!/bin/bash\ncase "$2" in\n'
                    '  c:/new) echo "Error response from daemon: Could not find the file /new in container c" >&2; exit 1;;\n'
                    '  c:/old) echo "Error: No such container:path: c:/old" >&2; exit 1;;\n'
                    '  c:/there) cat "$(dirname "$0")/../one.tar";;\n'
                    '  *) echo "Error response from daemon: No such container: gone" >&2; exit 1;;\n'
                    'esac\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    out = tmp_path / "out"
    out.mkdir()
    for source in ("c:/new", "c:/old"):
        collect(source, out / "file", 16)
        assert not (out / "file").exists()
    collect("c:/there", out / "file", 16)
    assert (out / "file").read_bytes() == b"data"
    with pytest.raises(ValueError, match="No such container: gone"):
        collect("gone:/x", out / "other", 16)
    assert [p.name for p in out.iterdir()] == ["file"]
