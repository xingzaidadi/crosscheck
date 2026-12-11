"""验收入口:只有通过预期台账对账的用例才算 PASS。

旧门禁只看 UI 严格断言,跨层 typed 断言最多只能把 PASSED 降级,永远不能支撑
结论。这套测试固定新口径:可判定断言(UI 严格 + 跨层 typed)执行并通过才能 PASS,
弱断言/人工项不能顶替,写用例还要求可判定覆盖达到阈值。
"""
from __future__ import annotations

from core.acceptance_gate import evaluate_acceptance
from core.case_execution import to_report_case


def _case(expected_lines, oracles, risk="read_only"):
    return {
        "schema_version": 2,
        "case_id": "TC-GATE",
        "title": "门禁用例",
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": oracles,
        "issues": [],
        "risk": risk,
        "source": {"steps": "", "expected": "\n".join(expected_lines)},
    }


def _ui(oid, source, *, operator="equals", kind="field_value_equals"):
    return {"id": oid, "proof": "ui", "operator": operator, "kind": kind,
            "source": source, "exec": {"kind": kind, "value": "x", "expected": True}}


def _api(oid, source, *, kind="api_request", operator="exists"):
    return {"id": oid, "proof": "api", "operator": operator, "kind": kind,
            "source": source, "exec": {"kind": kind, "method": "POST", "path": "/api/x"}}


def _ui_result(oid, source, passed=True, gating=True):
    return {"v2_id": oid, "source": source, "passed": passed, "gating": gating}


def _layer_row(oid, source, status="PASSED", proof="api"):
    return {"id": oid, "source": source, "status": status, "proof": proof}


def _layer(rows, status="PASSED"):
    return {"status": status, "results": rows}


def _result(status, *, assertions=(), layers=None):
    return {"status": status,
            "execution": {"status": status, "assertions": list(assertions)},
            "layers": layers or {}}


def test_cross_layer_typed_assertion_can_promote_inconclusive_ui_run():
    """UI 没有门禁断言,但跨层 typed 断言执行且通过:业务结论可以是 PASS。"""
    line = "POST /api/x 调用成功"
    case = _case([line], [_api("A-001", line)])
    result = _result("INCONCLUSIVE",
                     layers={"api": _layer([_layer_row("A-001", line)])})

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "PASS"
    assert gate["promoted"] is True
    assert gate["judgeable"] == 1 and gate["passed"] == 1 and gate["pending"] == 0


def test_failed_cross_layer_assertion_fails_acceptance():
    line = "POST /api/x 调用成功"
    case = _case([line], [_api("A-001", line)])
    result = _result("FAILED",
                     layers={"api": _layer([_layer_row("A-001", line, "FAILED")],
                                           status="FAILED")})

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "FAIL"
    assert gate["failed"] == 1


def test_requested_layer_without_result_is_inconclusive_not_pass():
    """断言存在但所在层没执行(或结果缺失),不能当作通过。"""
    line = "POST /api/x 调用成功"
    case = _case([line], [_api("A-001", line)])

    gate = evaluate_acceptance(case, _result("INCONCLUSIVE"))

    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["judgeable"] == 1 and gate["pending"] == 1
    assert "未执行" in gate["reason"] or "证据不足" in gate["reason"]


def test_weak_ui_assertions_alone_stay_inconclusive():
    line = "《手工测算》显示"
    case = _case([line], [_ui("A-001", line, operator="exists", kind="visibility")])
    result = _result("INCONCLUSIVE",
                     assertions=[_ui_result("A-001", line, gating=False)])

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["judgeable"] == 0
    assert "可判定" in gate["reason"]


def test_write_case_requires_full_judgeable_coverage():
    """写用例只要还有一条预期没有可判定断言,就不能给 PASS。"""
    lines = ["审批状态变为 APPROVED", "字段取值正确"]
    case = _case(lines, [_ui("A-001", lines[0])], risk="write")
    result = _result("PASSED", assertions=[_ui_result("A-001", lines[0])])

    gate = evaluate_acceptance(case, result)

    assert gate["judgeable"] == 1 and gate["passed"] == 1
    assert gate["judgeable_ratio"] == 0.5
    assert gate["min_judgeable"] == 1.0
    assert gate["verdict"] == "INCONCLUSIVE"
    assert "阈值" in gate["reason"]


def test_read_only_case_passes_at_half_judgeable_coverage():
    lines = ["审批状态变为 APPROVED", "字段取值正确"]
    case = _case(lines, [_ui("A-001", lines[0])], risk="read_only")
    result = _result("PASSED", assertions=[_ui_result("A-001", lines[0])])

    gate = evaluate_acceptance(case, result)

    assert gate["min_judgeable"] == 0.5
    assert gate["verdict"] == "PASS"


def test_write_threshold_can_be_overridden_for_policy_experiments():
    lines = ["审批状态变为 APPROVED", "字段取值正确"]
    case = _case(lines, [_ui("A-001", lines[0])], risk="write")
    result = _result("PASSED", assertions=[_ui_result("A-001", lines[0])])

    gate = evaluate_acceptance(case, result, min_judgeable=0.5)

    assert gate["verdict"] == "PASS"


def test_technical_failure_dominates_gate_evidence():
    """技术执行失败不能被“所有可判定断言都过了”覆盖。"""
    line = "审批状态变为 APPROVED"
    case = _case([line], [_ui("A-001", line)])
    result = _result("FAILED", assertions=[_ui_result("A-001", line)])

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "FAIL"


def test_needs_config_layer_result_is_not_a_pass():
    line = "POST /api/x 调用成功"
    case = _case([line], [_api("A-001", line)])
    result = _result("INCONCLUSIVE",
                     layers={"api": _layer([_layer_row("A-001", line, "NEEDS_CONFIG")],
                                           status="NEEDS_CONFIG")})

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["pending"] == 1


def test_case_without_expectation_text_falls_back_to_technical_verdict():
    case = _case([], [])
    gate = evaluate_acceptance(case, _result("PASSED"))
    assert gate["verdict"] == "PASS"
    assert gate["expectations"] == 0

    blocked = evaluate_acceptance(case, _result("BLOCKED"))
    assert blocked["verdict"] == "BLOCKED"


def test_assertion_results_map_to_expectation_by_source_without_ids():
    """旧产物/手写用例没有 oracle id 时,按来源原文对账,不能一律判未执行。"""
    line = "审批状态变为 APPROVED"
    oracle = {"proof": "ui", "operator": "equals", "kind": "field_value_equals",
              "source": line, "exec": {"kind": "field_value_equals", "value": "APPROVED"}}
    case = _case([line], [oracle])
    result = _result("PASSED", assertions=[{"source": line, "passed": True, "gating": True}])

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "PASS"
    assert gate["passed"] == 1


def test_one_line_with_passing_and_unevaluated_assertions_needs_evidence():
    """同一行既有严格 UI 断言又有未配置的跨层断言时,证据不完整,不能给 PASS。"""
    line = "审批状态变为 APPROVED，接口返回 true"
    case = _case([line], [
        _ui("A-001", line),
        _api("A-002", line, operator="equals", kind="api_value"),
    ])
    result = _result("PASSED",
                     assertions=[_ui_result("A-001", line)],
                     layers={"api": _layer([_layer_row("A-002", line, "NEEDS_CONFIG")],
                                           status="NEEDS_CONFIG")})

    gate = evaluate_acceptance(case, result)

    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["pending"] == 1


def test_report_case_uses_gate_verdict_and_exposes_reason():
    line = "POST /api/x 调用成功"
    case = _case([line], [_api("A-001", line)])
    result = _result("INCONCLUSIVE",
                     layers={"api": _layer([_layer_row("A-001", line)])})

    item = to_report_case(case, result)

    assert item["status"] == "INCONCLUSIVE"     # 技术结论保持原样
    assert item["verdict"] == "PASS"            # 业务结论由门禁给出
    assert item["acceptance"]["verdict"] == "PASS"
    assert item["acceptance"]["gate"]["promoted"] is True
    assert item["acceptance"]["gate"]["judgeable"] == 1


def test_report_case_can_be_inconclusive_despite_technical_pass():
    lines = ["审批状态变为 APPROVED", "字段取值正确"]
    case = _case(lines, [_ui("A-001", lines[0])], risk="write")
    result = _result("PASSED", assertions=[_ui_result("A-001", lines[0])])

    item = to_report_case(case, result)

    assert item["status"] == "PASSED"
    assert item["verdict"] == "INCONCLUSIVE"
    assert "阈值" in item["acceptance"]["gate"]["reason"]
