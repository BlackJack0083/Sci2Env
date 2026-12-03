"""Stage 1: intake of the expert submission layout, and the rule-based ambiguity audit."""

from __future__ import annotations

import pytest

from node3.agents import AgentResponse, MockBackend
from node3.pipeline.spec_compiler import SpecError, compile_spec, md_tables, parse_env_requirements, parse_tolerance
from node3.profiles import get_profile

SCI = get_profile("sci2env")


def codes(cs) -> set[str]:
    return {f.code for f in cs.audit}


def test_intake_of_example(compiled):
    cs = compiled["sci2env"]
    ir = cs.ir
    assert ir.meta.slug == "ringdown-modal-inversion"
    assert ir.environment.pip == {"numpy": "1.26.4", "scipy": "1.13.1"}
    assert ir.artifact.key == ["sample_id", "parameter"] and ir.artifact.value_column == "value"
    assert ir.artifact.column("parameter").enum == ["f0_hz", "zeta"]
    assert [c.id for c in ir.acceptance.checks] == ["contract", "identification", "f0_accuracy", "zeta_accuracy"]
    assert {f.id: f.caught_by for f in ir.acceptance.fixtures}["fd_as_f0"] == ["f0_accuracy"]
    data = {d.id: d for d in ir.environment.data}
    assert data["inputs"].visibility == "agent" and data["inputs"].target == "/root/data/"
    assert data["truth"].visibility == "verifier" and data["truth"].provenance == "generator"
    assert data["expected"].visibility == "authoring"
    assert len(data["inputs"].sha256) == 9 and all(len(h) == 64 for h in data["inputs"].sha256.values())
    assert not cs.blockers, [f.message for f in cs.blockers]
    assert len(cs.ir_hash) == 64


def test_ir_hash_is_deterministic(example_dir):
    assert compile_spec(example_dir, SCI).ir_hash == compile_spec(example_dir, SCI).ir_hash


def test_compiling_a_task_spec_yaml(tmp_path, compiled, example_dir):
    import yaml

    spec = example_dir.parent / "_spec_tmp.yaml"
    try:
        spec.write_text(yaml.safe_dump(compiled["sci2env"].ir.model_dump(mode="json"), allow_unicode=True))
        # sources are relative to the spec file, so place it inside the submission
        inside = example_dir / "task_spec.generated.yaml"
        inside.write_text(spec.read_text())
        cs = compile_spec(inside, SCI)
        assert cs.ir_hash == compiled["sci2env"].ir_hash
    finally:
        spec.unlink(missing_ok=True)
        (example_dir / "task_spec.generated.yaml").unlink(missing_ok=True)


def test_metadata_comes_from_the_path_and_the_markdown(eyring_dir):
    # a Sci2Env PR carries no proposal.yaml: classification from the path, title and description
    # from instruction.md, authors from "## Author Information" in any proposal Markdown
    assert not (eyring_dir / "proposal.yaml").exists()
    cs = compile_spec(eyring_dir, SCI)
    m = cs.ir.meta
    assert (m.slug, m.domain, m.field) == ("eyring-activation-parameters", "chemical-sciences",
                                          "physical-and-analytical-chemistry")
    assert m.title == "由变温速率常数求活化焓与活化熵" and m.description.startswith("六个一级反应")
    assert [(a.name, a.email, a.organization) for a in m.authors] == [
        ("Demo Chemist", "demo.chemist@example.org", "Example Institute of Chemistry")]
    assert m.expert_time_estimate_hours is None  # unknown stays unknown
    assert not cs.blockers and "A42" not in codes(cs)


def test_without_the_tasks_path_the_classification_is_missing(eyring_dir, tmp_path):
    import shutil

    loose = tmp_path / "loose" / eyring_dir.name
    shutil.copytree(eyring_dir, loose)
    with pytest.raises(SpecError) as exc:
        compile_spec(loose, SCI)
    assert "A30" in {f.code for f in exc.value.findings}


def test_proposal_yaml_must_agree_with_the_path(submission_copy):
    p = submission_copy / "proposal.yaml"
    p.write_text(p.read_text().replace("domain: 数理", "domain: 化学").replace("field: 力学", "field: 化学工程"))
    with pytest.raises(SpecError) as exc:
        compile_spec(submission_copy, SCI)
    assert "A46" in {f.code for f in exc.value.findings}


def test_author_section_in_the_instruction_is_flagged(task_copy, eyring_dir):
    task = task_copy(eyring_dir)
    p = task / "instruction.md"
    p.write_text(p.read_text() + "\n## Author Information\n\n姓名：张三\n单位：某研究所\n")
    cs = compile_spec(task, SCI)
    assert "A44" in codes(cs) and [a.name for a in cs.ir.meta.authors] == ["张三"]


def test_parse_authors_variants():
    from node3.pipeline.spec_compiler import parse_authors

    assert parse_authors("intro\n## Author Information\nExpert A\n## Grading\nMetric") == [{"name": "Expert A"}]
    two = parse_authors("## Author Information\n- **Name**: A\n- Email: a@x.org\n- Name: B\n- Affiliation: Lab\n")
    assert two == [{"name": "A", "email": "a@x.org"}, {"name": "B", "organization": "Lab"}]
    assert parse_authors("# Title\nno section here\n") == []


def test_tbsci_needs_the_metadata_sci2env_does_without(eyring_dir):
    cs = compile_spec(eyring_dir, get_profile("tbsci"))
    assert "A43" in {f.code for f in cs.blockers}  # expert_time_estimate_hours: proposal.yaml only


def test_markdown_in_agent_data_is_reported(task_copy):
    task = task_copy()
    (task / "data" / "README.md").write_text("column notes\n")
    cs = compile_spec(task, SCI)
    assert any(f.code == "A45" and "data/README.md" in f.message for f in cs.audit)
    assert "A47" not in codes(cs)


def test_large_file_download_list_is_reported(task_copy):
    # Sci2Env's layout: data/download.md lists large files by URL; node3 does not fetch them yet
    task = task_copy()
    (task / "data" / "download.md").write_text("| file | url |\n|---|---|\n| big.h5 | https://example.org/big.h5 |\n")
    cs = compile_spec(task, SCI)
    found = [f for f in cs.audit if f.code == "A47"]
    assert found and found[0].severity == "warning" and "data/download.md" in found[0].message
    assert "A45" not in codes(cs)  # the listing itself is not agent data


def test_files_node3_generated_earlier_are_not_inputs(task_copy):
    import json

    from node3.pipeline.names import MANIFEST

    task = task_copy()
    (task / "solution" / "solve.sh").write_text("#!/bin/bash\npython3 solve.py\n")
    assert compile_spec(task, SCI).ir.reference_solution.entrypoint == "solve.sh"  # the expert's own solve.sh
    (task / MANIFEST).write_text(json.dumps({"generated": {"solution/solve.sh": "0" * 64}}))
    cs = compile_spec(task, SCI)
    assert cs.ir.reference_solution.entrypoint == "solve.py"
    assert "solution/solve.sh" not in cs.ir.reference_solution.files


def test_unpinned_dependency_is_a_blocker(submission_copy):
    p = submission_copy / "environment" / "env_requirements.md"
    p.write_text(p.read_text().replace("numpy==1.26.4", "numpy>=1.26"))
    with pytest.raises(SpecError) as exc:
        compile_spec(submission_copy, SCI)
    assert "A32" in {f.code for f in exc.value.findings}


def test_instruction_must_name_the_deliverable(submission_copy):
    p = submission_copy / "instruction.md"
    p.write_text(p.read_text().replace("/root/results/modal_parameters.csv", "the results file"))
    with pytest.raises(SpecError) as exc:
        compile_spec(submission_copy, SCI)
    assert "A21" in {f.code for f in exc.value.findings}


def test_instruction_must_name_graded_values(submission_copy):
    p = submission_copy / "instruction.md"
    p.write_text(p.read_text().replace("`zeta`", "the damping value").replace("zeta", "damping"))
    cs = compile_spec(submission_copy, SCI)
    assert any(f.code == "A05" and "zeta" in f.message for f in cs.blockers)


def test_missing_negative_fixture_is_a_blocker(submission_copy):
    p = submission_copy / "tests" / "verification.md"
    text = p.read_text()
    p.write_text("\n".join(ln for ln in text.splitlines() if "| fail |" not in ln) + "\n")
    cs = compile_spec(submission_copy, SCI)
    assert "A09" in {f.code for f in cs.blockers}


def test_quantity_check_needs_rationale(submission_copy):
    import re

    p = submission_copy / "tests" / "verification.md"
    text = re.sub(r"(?m)^(\| f0_accuracy \| parameter=f0_hz \| rel 0\.006 \|).*\|$", r"\1  |", p.read_text())
    p.write_text(text)
    cs = compile_spec(submission_copy, SCI)
    assert cs.ir.acceptance.check("f0_accuracy").rationale == ""
    assert any(f.code == "A08" and "f0_accuracy" in f.message for f in cs.blockers)


def test_threshold_leak_and_grader_voice_warn(submission_copy):
    p = submission_copy / "instruction.md"
    p.write_text(p.read_text() + "\nThe grader uses a relative tolerance of 0.006 for f0_hz.\n")
    cs = compile_spec(submission_copy, SCI)
    warn = {f.code for f in cs.audit if f.severity == "warning"}
    assert {"A06", "A07"} <= warn


def test_data_hash_mismatch_is_a_blocker(compiled, tmp_path, submission_copy):
    import yaml

    data = compiled["sci2env"].ir.model_dump(mode="json")
    data["environment"]["data"][0]["sha256"] = {"index.csv": "0" * 64}
    spec = submission_copy / "task_spec.yaml"
    spec.write_text(yaml.safe_dump(data, allow_unicode=True))
    cs = compile_spec(spec, SCI)
    assert "A02" in {f.code for f in cs.blockers}


def test_backend_fills_in_missing_metric_table(submission_copy):
    p = submission_copy / "tests" / "verification.md"
    p.write_text(p.read_text().split("## 验收指标")[0] + "## 正反例\n\n" +
                 p.read_text().split("## 正反例")[1])
    metrics = [{"id": "f0_accuracy", "select": "parameter=f0_hz", "tolerance": "rel 0.006", "rationale": "r1"},
               {"id": "zeta_accuracy", "select": "parameter=zeta", "tolerance": "rel 0.05 or abs 0.0003",
                "rationale": "r2"}]
    backend = MockBackend({"spec_extract": AgentResponse(data={"metrics": metrics})})
    cs = compile_spec(submission_copy, SCI, backend)
    assert [c.id for c in cs.ir.acceptance.checks][2:] == ["f0_accuracy", "zeta_accuracy"]
    assert backend.requests and backend.requests[0].role == "spec_extract"


def test_without_backend_answer_the_missing_table_is_a_blocker(submission_copy):
    p = submission_copy / "tests" / "verification.md"
    p.write_text(p.read_text().split("## 验收指标")[0])
    with pytest.raises(SpecError) as exc:
        compile_spec(submission_copy, SCI)
    assert "A39" in {f.code for f in exc.value.findings}


@pytest.mark.parametrize("text,expected", [
    ("rel 0.006", {"mode": "rel", "value": 0.006}),
    ("abs 1e-3", {"mode": "abs", "value": 0.001}),
    ("rel 5% or abs 0.0003", {"mode": "rel_or_abs", "rel": 0.05, "abs": 0.0003}),
    ("<1%", {"mode": "rel", "value": 0.01}),
])
def test_parse_tolerance(text, expected):
    assert parse_tolerance(text) == expected


def test_parse_tolerance_rejects_prose():
    with pytest.raises(ValueError):
        parse_tolerance("about right")


def test_parse_env_requirements():
    pins, apt, base, unpinned, unread = parse_env_requirements(
        "# 环境\n说明文字\n- Base image: `python:3.11-slim`\n- apt: libgomp1, git\n- numpy==1.26.4\n- pandas>=2.0\n- scipy\n")
    assert pins == {"numpy": "1.26.4"} and apt == ["libgomp1", "git"]
    assert base == "python:3.11-slim" and unpinned == ["pandas"]
    assert unread == ["scipy"]  # a list item nobody understood; prose and headings are not list items


def test_md_tables():
    t = md_tables("# A\n\n## 验收指标\n\n| id | tolerance |\n|---|---|\n| a | rel 1 |\n\n## Other\n")
    assert t == {"验收指标": [{"id": "a", "tolerance": "rel 1"}]}


def test_wide_truth_table_is_a_clear_blocker(submission_copy):
    truth = submission_copy / "tests" / "reference" / "truth.csv"
    rows = [line.split(",") for line in truth.read_text().split()[1:]]
    wide: dict[str, dict[str, str]] = {}
    for sid, param, value in rows:
        wide.setdefault(sid, {})[param] = value
    truth.write_text("sample_id,f0_hz,zeta\n" + "".join(f"{k},{v['f0_hz']},{v['zeta']}\n" for k, v in wide.items()))
    with pytest.raises(SpecError) as exc:
        compile_spec(submission_copy, SCI)
    found = [f for f in exc.value.findings if f.code == "A41"]
    assert found and "f0_hz, zeta" in found[0].message


def test_integer_key_columns_are_not_mistaken_for_values(tmp_path):
    from node3.pipeline.spec_compiler import infer_artifact
    truth = tmp_path / "truth.csv"
    truth.write_text("temperature_k,species,value\n300,a,0.125\n350,a,0.25\n300,b,1.5\n")
    spec, findings = infer_artifact(truth, "Write /root/out/k.csv", "k.csv", [])
    assert not findings and spec["value_column"] == "value" and spec["key"] == ["temperature_k", "species"]


def test_folded_chinese_yaml_has_no_stray_spaces():
    from node3.pipeline.spec_compiler import unfold_cjk
    assert unfold_cjk("带有因子 e， 温度以摄氏度记录、 跨度 40 K") == "带有因子 e，温度以摄氏度记录、跨度 40 K"
    assert unfold_cjk("plain English text stays as it is") == "plain English text stays as it is"
    nested = {"authors": [{"name": "Demo", "experience": "溶液相反应 动力学测量"}], "estimate_hours": 1}
    assert unfold_cjk(nested) == {"authors": [{"name": "Demo", "experience": "溶液相反应动力学测量"}], "estimate_hours": 1}


def test_threshold_disclosure_needs_a_number_of_its_own_near_error_words():
    from node3.pipeline.spec_compiler import mentions_threshold
    benign = "按 Eyring 方程（透射系数取 1），`kB = 1.380649e-23 J/K`，第 1 列是温度。"
    assert not mentions_threshold(benign, 1.0)
    assert not mentions_threshold("Each run lasts 12 s; errors are reported per run.", 2.0)
    assert mentions_threshold("每个数值的绝对误差不超过 1 kJ/mol 即可。", 1.0)
    assert mentions_threshold("Answers within 2% of the truth pass.", 0.02)


def test_reviewed_markdown_ignores_yaml_overrides(tmp_path, example_dir):
    import shutil

    task = tmp_path / "tasks" / "mathematical-and-physical-sciences" / "mechanics" / example_dir.name
    shutil.copytree(example_dir, task)
    (task / "proposal.yaml").unlink()
    baseline = compile_spec(task, SCI, reviewed_markdown=True)
    for name in ("proposal.yaml", "task_spec.yaml"):
        (task / name).write_text("[invalid YAML")
    actual = compile_spec(task, SCI, reviewed_markdown=True)
    assert actual.ir == baseline.ir
    assert actual.audit == baseline.audit
