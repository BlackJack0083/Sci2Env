"""Schema validation: TaskSpecIR (5 field groups), RewardOutput invariants, GateReport."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from node3.schemas import GateReport, GateResult, RewardOutput, TaskSpecIR, Tolerance, harbor_flat


def test_example_ir_is_valid(ir_data):
    ir = TaskSpecIR.model_validate(ir_data)
    assert (ir.meta.domain, ir.meta.field) == ("mathematical-and-physical-sciences", "mechanics")
    assert ir.meta.tbsci_pair() == ("physical-sciences", "physics")
    assert ir.artifact.path == "/root/results/modal_parameters.csv"
    assert [c.kind for c in ir.acceptance.checks].count("contract") == 1


def test_round_trip_is_stable(ir_data):
    ir = TaskSpecIR.model_validate(ir_data)
    assert TaskSpecIR.model_validate(ir.model_dump(mode="json")) == ir


def _invalid(data, match):
    with pytest.raises(ValidationError, match=match):
        TaskSpecIR.model_validate(data)


def test_extra_fields_are_rejected(ir_data):
    ir_data["meta"]["surprise"] = 1
    _invalid(ir_data, "Extra inputs are not permitted")


def test_slug_must_be_kebab_case(ir_data):
    ir_data["meta"]["slug"] = "Ringdown_Modal"
    _invalid(ir_data, "kebab-case")


def test_chinese_taxonomy_names_are_normalised(ir_data):
    ir_data["meta"]["domain"], ir_data["meta"]["field"] = "化学", "物理与分析化学"
    ir = TaskSpecIR.model_validate(ir_data)
    assert (ir.meta.domain, ir.meta.field) == ("chemical-sciences", "physical-and-analytical-chemistry")


def test_an_unknown_field_passes_if_it_can_be_a_path_part(ir_data):
    """Sci2Env reads the classification from the path and takes any names there."""
    ir_data["meta"]["field"] = "alchemy"
    assert TaskSpecIR.model_validate(ir_data).meta.field == "alchemy"
    ir_data["meta"].update(domain="physical-sciences", field="astronomy")
    assert TaskSpecIR.model_validate(ir_data).meta.domain == "physical-sciences"
    ir_data["meta"]["field"] = "Alchemy!"
    _invalid(ir_data, "unknown")


def test_authors_and_expert_time_are_optional(ir_data):
    ir_data["meta"]["authors"], ir_data["meta"]["expert_time_estimate_hours"] = [], None
    ir = TaskSpecIR.model_validate(ir_data)
    assert ir.meta.authors == [] and ir.meta.expert_time_estimate_hours is None


def test_pip_versions_must_be_exact(ir_data):
    ir_data["environment"]["pip"]["numpy"] = ">=1.26"
    _invalid(ir_data, "exact pin")


def test_apt_pins_are_rejected(ir_data):
    ir_data["environment"]["apt"] = ["curl=7.88.1-10"]
    _invalid(ir_data, "apt pins")


def test_agent_data_may_not_live_under_tests(ir_data):
    ir_data["environment"]["data"][0]["target"] = "/tests/data/"
    _invalid(ir_data, "agent data may not live under")


def test_verifier_data_must_live_under_tests(ir_data):
    truth = next(d for d in ir_data["environment"]["data"] if d["id"] == "truth")
    truth["target"] = "/root/truth.csv"
    _invalid(ir_data, "verifier-only data must live under /tests/")


def test_truth_must_be_verifier_only(ir_data):
    truth = next(d for d in ir_data["environment"]["data"] if d["id"] == "truth")
    truth["visibility"], truth["target"] = "agent", "/root/truth/"
    _invalid(ir_data, "acceptance.truth must reference a verifier-only")


def test_quantity_check_needs_tolerance(ir_data):
    chk = next(c for c in ir_data["acceptance"]["checks"] if c["kind"] == "quantity")
    chk["tolerance"] = None
    _invalid(ir_data, "needs a tolerance")


def test_contract_check_takes_no_tolerance(ir_data):
    chk = next(c for c in ir_data["acceptance"]["checks"] if c["kind"] == "contract")
    chk["tolerance"] = {"mode": "rel", "value": 0.1}
    _invalid(ir_data, "takes no tolerance")


def test_exactly_one_contract(ir_data):
    ir_data["acceptance"]["checks"] = [c for c in ir_data["acceptance"]["checks"] if c["kind"] != "contract"]
    _invalid(ir_data, "exactly one contract")


def test_negative_fixture_needs_caught_by(ir_data):
    neg = next(f for f in ir_data["acceptance"]["fixtures"] if f["expect"] == "fail")
    neg["caught_by"] = []
    _invalid(ir_data, "must name the check")


def test_caught_by_must_name_known_checks(ir_data):
    neg = next(f for f in ir_data["acceptance"]["fixtures"] if f["expect"] == "fail")
    neg["caught_by"] = ["no_such_check"]
    _invalid(ir_data, "unknown checks")


def test_select_may_only_filter_key_columns(ir_data):
    chk = next(c for c in ir_data["acceptance"]["checks"] if c["kind"] == "quantity")
    chk["select"] = {"value": "1"}
    _invalid(ir_data, "select may only filter key columns")


def test_artifact_cannot_live_inside_agent_inputs(ir_data):
    ir_data["deliverables"]["artifacts"][0]["path"] = "/root/data/out.csv"
    _invalid(ir_data, "lies inside agent input")


def test_agent_timeout_is_capped(ir_data):
    ir_data["deliverables"]["agent_timeout_sec"] = 99999
    _invalid(ir_data, "less than or equal to 28800")


def test_tolerance_shapes():
    assert Tolerance(mode="rel", value=0.1).describe("en") == "relative error ≤ 0.1"
    assert "max" in Tolerance(mode="rel_or_abs", rel=0.05, abs=0.001).describe()
    with pytest.raises(ValidationError):
        Tolerance(mode="rel", rel=0.1, abs=0.1)
    with pytest.raises(ValidationError):
        Tolerance(mode="rel_or_abs", value=0.1)


# ---------------------------------------------------------------- RewardOutput
def _reward(**kw):
    base = {
        "reward_mode": "structured", "reward": 1.0, "passed": True,
        "checks": {"contract": {"kind": "contract", "passed": True, "score": 1.0, "weight": 1.0},
                   "acc": {"kind": "quantity", "passed": True, "score": 1.0, "weight": 1.0}},
    }
    base.update(kw)
    return base


def test_reward_output_valid():
    r = RewardOutput.model_validate(_reward())
    assert r.passed and r.reward == 1.0


def test_passed_iff_reward_one():
    with pytest.raises(ValidationError):
        RewardOutput.model_validate(_reward(reward=0.5))


def test_passed_iff_all_checks_pass():
    bad = _reward()
    bad["checks"]["acc"]["passed"] = False
    with pytest.raises(ValidationError):
        RewardOutput.model_validate(bad)


def test_failed_contract_forces_zero():
    d = _reward(reward=0.3, passed=False)
    d["checks"]["contract"]["passed"] = False
    with pytest.raises(ValidationError):
        RewardOutput.model_validate(d)
    d["reward"] = 0.0
    RewardOutput.model_validate(d)


def test_tbsci_reward_is_binary():
    d = _reward(reward_mode="binary", reward=0.4, passed=False)
    d["checks"]["acc"]["passed"] = False
    with pytest.raises(ValidationError):
        RewardOutput.model_validate(d)


def test_harbor_flat_projection_is_flat_and_finite():
    d = _reward(reward=0.42, passed=False)
    d["checks"]["acc"].update(passed=False, score=0.47)
    flat = harbor_flat(d)
    assert flat["reward"] == 0.42 and flat["passed"] == 0.0
    assert flat["chk_acc"] == 0.0 and flat["score_acc"] == 0.47
    assert all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in flat.values())


def test_gate_report_lookup():
    rep = GateReport(task="t", profile="sci2env", sandbox="host", verdict="VERIFIED_PENDING_SANDBOX",
                     gates=[GateResult(gate="oracle", status="PASS", mode="host")])
    assert rep.gate("oracle").status == "PASS" and rep.gate("nop") is None


def test_ask_puts_the_reasons_into_the_question():
    from node3.schemas import ask
    from node3.schemas.gate_report import REASON_CHARS

    q = ask("请改正：", ["[A21] instruction.md: 题面里看不出要交哪个文件", "line one\n   line two", ""])
    assert q.split("\n") == ["请改正：", "- [A21] instruction.md: 题面里看不出要交哪个文件", "- line one line two"]
    log = "x" * 1000 + " the error is at the end"
    last = ask("失败：", [log]).split("\n")[-1]
    assert last.endswith("the error is at the end") and len(last) == REASON_CHARS + 2 and last.startswith("- …")
    assert ask("没有原因", []) == "没有原因"
    assert len(ask("很多：", [f"r{i}" for i in range(40)]).split("\n")) == 13  # at most twelve reasons
