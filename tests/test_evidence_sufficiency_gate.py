"""B5 证据充分性接入 acceptance_gate:缺必需证据 → INCONCLUSIVE,不判 PASS/FAIL。

只在用例显式声明证据需求或显式测试目标(verification_scope)时启用;
未声明时输出与旧默认逐字段兼容。
"""
from __future__ import annotations

from core.acceptance_gate import evaluate_acceptance
from core.evidence_sufficiency import evidence_layers_of, explicit_objective


def _case(expected_lines, oracles, *, risk="read_only", **extra):
    case = {
        "schema_version": 2,
        "case_id": "TC-EVID",
        "title": "证据门禁用例",
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": oracles,
        "issues": [],
        "risk": risk,
        "source": {"steps": "", "expected": "\n".join(expected_lines)},
    }
    case.update(extra)
    return case


def _ui(oid, source):
    return {"id": oid, "proof": "ui", "operator": "equals", "kind": "field_value_equals",
            "source": source, "exec": {"kind": "field_value_equals", "value": "x",
                                       "expected": True}}


def _api(oid, source):
    return {"id": oid, "proof": "api", "operator": "exists", "kind": "api_request",
            "source": source, "exec": {"kind": "api_request", "method": "POST",
                                       "path": "/api/x"}}


def _ui_result(oid, source, passed=True):
    return {"v2_id": oid, "source": source, "passed": passed, "gating": True}


def _layer(rows, status="PASSED"):
    return {"status": status, "results": rows}


def _layer_row(oid, source, status="PASSED", proof="api"):
    return {"id": oid, "source": source, "status": status, "proof": proof}


def _result(status, *, assertions=(), layers=None, evidence=None):
    result = {"status": status,
              "execution": {"status": status, "assertions": list(assertions)},
              "layers": layers or {}}
    if evidence is not None:
        result["evidence"] = list(evidence)
    return result


def test_declared_required_evidence_missing_downgrades_pass_to_inconclusive():
    line = "页面显示提交成功"
    case = _case([line], [_ui("U-1", line)], evidence={"required": ["screenshot", "dom"]})
    result = _result("PASSED", assertions=[_ui_result("U-1", line)],
                     evidence=[{"type": "screenshot"}])

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["promoted"] is False
    assert "缺少必需证据" in gate["reason"] and "dom" in gate["reason"]
    assert gate["evidence_assessment"]["missing"] == ["dom"]
    assert gate["evidence_assessment"]["sufficient"] is False


def test_declared_required_evidence_present_keeps_pass():
    line = "页面显示提交成功"
    case = _case([line], [_ui("U-1", line)], evidence={"required": ["screenshot", "dom"]})
    result = _result("PASSED", assertions=[_ui_result("U-1", line)],
                     evidence=[{"type": "screenshot"}, {"type": "dom"}])

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "PASS"
    assert gate["evidence_assessment"]["sufficient"] is True
    assert gate["evidence_assessment"]["missing"] == []


def test_declared_required_evidence_without_evidence_list_is_inconclusive():
    line = "页面显示提交成功"
    case = _case([line], [_ui("U-1", line)], evidence_required=["screenshot"])
    result = _result("PASSED", assertions=[_ui_result("U-1", line)])

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["evidence_assessment"]["missing"] == ["screenshot"]


def test_oracle_level_evidence_required_enforced_when_result_reports_evidence():
    line = "POST /api/x 调用成功"
    oracle = _api("A-1", line)
    oracle["evidence_required"] = ["api_call"]
    case = _case([line], [oracle])

    with_evidence = _result("INCONCLUSIVE",
                            layers={"api": _layer([_layer_row("A-1", line)])},
                            evidence=[{"type": "screenshot"}])
    gate = evaluate_acceptance(case, with_evidence)
    assert gate["verdict"] == "INCONCLUSIVE"
    assert "api_call" in gate["reason"]

    # 结果未报告证据清单时保持旧行为(不启用证据门禁,输出键不变)
    legacy = evaluate_acceptance(case, _result(
        "INCONCLUSIVE", layers={"api": _layer([_layer_row("A-1", line)])}))
    assert legacy["verdict"] == "PASS"
    assert "evidence_assessment" not in legacy


def test_explicit_transport_scope_requires_provider_and_consumer_evidence():
    line = "POST /api/x 调用成功"
    case = _case([line], [_api("A-1", line)],
                 intent={"verification_scope": "integration_transport"})
    api_only = _result("INCONCLUSIVE", layers={"api": _layer([_layer_row("A-1", line)])})

    gate = evaluate_acceptance(case, api_only)
    assert gate["verdict"] == "INCONCLUSIVE"
    assert "证据不足" in gate["reason"]
    assert gate["evidence_assessment"]["objective"] == "integration_transport"

    with_provider = dict(api_only, evidence_layers=["provider", "consumer"])
    assert evaluate_acceptance(case, with_provider)["verdict"] == "PASS"


def test_explicit_business_scope_needs_ui_and_db_or_api_evidence():
    line = "页面显示提交成功"
    case = _case([line], [_ui("U-1", line)], verification_scope="business_behavior")
    ui_only = _result("PASSED", assertions=[_ui_result("U-1", line)])

    gate = evaluate_acceptance(case, ui_only)
    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["evidence_assessment"]["objective"] == "business_behavior"

    with_db = _result("PASSED", assertions=[_ui_result("U-1", line)],
                      layers={"db": _layer([_layer_row("D-1", "行存在", proof="db")])})
    assert evaluate_acceptance(case, with_db)["verdict"] == "PASS"


def test_failed_assertion_stays_fail_even_with_explicit_scope():
    line = "页面显示提交成功"
    case = _case([line], [_ui("U-1", line)], verification_scope="business_behavior")
    result = _result("FAILED", assertions=[_ui_result("U-1", line, passed=False)])
    assert evaluate_acceptance(case, result)["verdict"] == "FAIL"


def test_undeclared_case_keeps_legacy_output_without_evidence_assessment():
    line = "POST /api/x 调用成功"
    case = _case([line], [_api("A-1", line)])
    result = _result("INCONCLUSIVE", layers={"api": _layer([_layer_row("A-1", line)])})

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "PASS"
    assert "evidence_assessment" not in gate


def test_evidence_layers_of_collects_from_layers_assertions_and_evidence():
    result = {
        "layers": {"api": {"status": "PASSED", "results": []},
                   "db": {"status": "FAILED", "results": []}},
        "execution": {"assertions": [{"passed": True}]},
        "evidence": [{"type": "sql"}, {"type": "api_call"}, "screenshot"],
    }
    layers = evidence_layers_of(result)
    assert {"api", "ui", "db"} <= layers
    assert evidence_layers_of({"layers": {"db": {"status": "FAILED"}}}) == set()
    assert evidence_layers_of({"evidence_layers": ["provider", "consumer"]}) == {"provider",
                                                                                 "consumer"}
    assert evidence_layers_of({}) == set()


def test_explicit_objective_only_accepts_known_scope():
    assert explicit_objective({"intent": {"verification_scope": "integration_transport"}}) \
        == "integration_transport"
    assert explicit_objective({"verification_scope": "business_behavior"}) == "business_behavior"
    assert explicit_objective({"verification_scope": "something_else"}) == ""
    assert explicit_objective({}) == ""
