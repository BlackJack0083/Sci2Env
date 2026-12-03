from __future__ import annotations

import copy
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from node3.gates.sandbox import HostExecutor
from node3.pipeline import orchestrator
from node3.pipeline.env_builder import build_environment
from node3.pipeline.spec_compiler import compile_spec
from node3.pipeline.synthesizer import synthesize
from node3.profiles import get_profile

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "examples" / "tasks"
EXAMPLE = TASKS / "mathematical-and-physical-sciences" / "mechanics" / "ringdown-modal-inversion"
EYRING = TASKS / "chemical-sciences" / "physical-and-analytical-chemistry" / "eyring-activation-parameters"


class SimulatedDocker(HostExecutor):
    """Docker for the tests: the host sandbox, reporting itself as docker with both images built. It shows
    everything about the pipeline except isolation, which only the real thing can show."""

    mode = "docker"

    def build(self):
        _, _, commands, duration = super().build()
        return True, "simulated: images not built", commands, duration


@pytest.fixture(autouse=True)
def no_model_settings(monkeypatch):
    """No test reaches a model service: the settings of whoever runs the tests stay out of them."""
    for name in ("SCI2ENV_MODEL", "SCI2ENV_MODEL_URL", "SCI2ENV_MODEL_KEY", "SCI2ENV_MODEL_REVISION", "NODE3_MODEL_MAX_TOKENS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def no_sandbox_service(monkeypatch):
    """No test reaches a sandbox service: whoever runs the tests may have its settings in the environment,
    so asking for a sandbox finds none unless a test puts a stand-in there."""
    from node3.gates import e2b
    from node3.gates.sandbox import SandboxUnavailable

    for name in ("E2B_API_KEY", "E2B_ACCESS_TOKEN", "NODE3_E2B_TEMPLATE", "NODE3_E2B_TIMEOUT", "NODE3_E2B_HEADERS"):
        monkeypatch.delenv(name, raising=False)

    def none_to_be_had(local_base, env=None, create=None):
        raise SandboxUnavailable("no sandbox service in the tests")

    monkeypatch.setattr(e2b, "open_sandbox", none_to_be_had)
    # --sandbox e2b changes what SIGTERM does to the process; in a test that process is the test run itself
    monkeypatch.setattr("node3.cli._exit_on_sigterm", lambda: None)


@pytest.fixture(autouse=True)
def simulated_docker(monkeypatch):
    """No test reaches a real Docker: ``sandbox="docker"`` is simulated on the host, and "auto" means host.
    Returns the real make_executor, for the tests about a machine without Docker."""
    real = orchestrator.make_executor

    def make(pkg: Path, cfg):
        if cfg.sandbox == "docker":
            work = Path(cfg.out_root).resolve() / "runs" / pkg.name / "work"
            if work.exists():
                shutil.rmtree(work)
            return SimulatedDocker(pkg, work)
        return real(pkg, replace(cfg, sandbox="host") if cfg.sandbox == "auto" else cfg)

    monkeypatch.setattr(orchestrator, "make_executor", make)
    return real


@pytest.fixture(scope="session")
def example_dir() -> Path:
    return EXAMPLE


@pytest.fixture(scope="session")
def compiled():
    """CompiledSpec of the example for each profile."""
    return {p: compile_spec(EXAMPLE, get_profile(p)) for p in ("sci2env", "tbsci")}


@pytest.fixture(scope="session")
def ir_dict(compiled) -> dict:
    return compiled["sci2env"].ir.model_dump(mode="json")


@pytest.fixture
def ir_data(ir_dict) -> dict:
    """A fresh deep copy of a valid IR dict, for mutation tests."""
    return copy.deepcopy(ir_dict)


@pytest.fixture(scope="session")
def built(tmp_path_factory, compiled) -> dict[str, Path]:
    """The example rendered as a package for each profile (read-only: copy before mutating)."""
    out = {}
    for name, cs in compiled.items():
        root = tmp_path_factory.mktemp(f"pkg-{name}")
        pkg, gen = build_environment(cs, get_profile(name), root)
        synthesize(cs, get_profile(name), pkg, gen)
        out[name] = pkg
    return out


@pytest.fixture
def pkg_copy(tmp_path, built):
    """Factory: a mutable copy of the built package for a profile, at the same relative path."""

    def make(profile: str = "sci2env") -> Path:
        src = built[profile]
        rel = src.relative_to(src.parents[3])  # tasks/<domain>/<field>/<slug>
        dst = tmp_path / profile / rel
        shutil.copytree(src, dst)
        return dst

    return make


def copy_task(src: Path, root: Path) -> Path:
    """Copy an example task directory to root/tasks/<domain>/<field>/<slug> (the Sci2Env layout)."""
    dst = root / src.relative_to(TASKS.parent)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    return dst


@pytest.fixture
def submission_copy(tmp_path) -> Path:
    return copy_task(EXAMPLE, tmp_path / "submission")


@pytest.fixture(scope="session")
def eyring_dir() -> Path:
    return EYRING


@pytest.fixture
def task_copy(tmp_path):
    """Factory: a mutable copy of an example task directory at tmp/<n>/tasks/<domain>/<field>/<slug>."""
    count = iter(range(1000))

    def make(src: Path = EXAMPLE) -> Path:
        return copy_task(src, tmp_path / f"copy{next(count)}")

    return make


def load_yaml(p: Path) -> dict:
    return yaml.safe_load(p.read_text(encoding="utf-8"))
