"""Phase 1 二.2 scenario_selector:risk_score × 覆盖缺口 × 历史缺陷 × 变更影响 → 推荐执行集/回归范围。"""
from __future__ import annotations

import json

from core import scenario_selector as ss
from core import scenario_taxonomy as st

A = {"schema_version": 2, "case_id": "CASE-A", "title": "边界值校验", "module": "order",
     "scenario_type": "boundary", "risk": "read_only",
     "required_layers": ["api", "db", "event"],
     "oracles": [{"id": "O-1", "proof": "api"}, {"id": "O-2", "proof": "db"}]}
B = {"schema_version": 2, "case_id": "CASE-B", "title": "普通展示", "module": "user",
     "scenario_type": "positive", "risk": "read_only",
     "oracles": [{"id": "O-1", "proof": "ui"}]}
C = {"schema_version": 2, "case_id": "CASE-C", "title": "普通展示", "module": "order",
     "scenario_type": "positive", "risk": "read_only",
     "oracles": [{"id": "O-1", "proof": "ui"}]}


def test_evaluate_case_explainable_factors():
    result = ss.evaluate_case(A)
    assert result["case_id"] == "CASE-A"
    assert result["module"] == "order"
    assert result["scenario_type"] == "boundary"
    assert result["base_score"] == result["risk"]["score"]
    assert result["gap_factor"] == 1.0 and result["change_factor"] == 1.0
    assert result["score"] == round(result["base_score"] * result["gap_factor"]
                                   * result["change_factor"], 2)
    assert result["priority"] in ss.PRIORITIES
    assert result["effective_priority"] == result["priority"]
    assert result["factors"]["risk_score"]["scenario"]["type"] == "boundary"
    assert "defect_density" in result["factors"]["risk_score"]
    assert "gap" in result["factors"] and "change" in result["factors"]
    assert len(result["reasons"]) >= 6
    assert any("覆盖缺口" in reason for reason in result["reasons"])
    assert any("变更影响" in reason for reason in result["reasons"])


def test_gap_factor_from_coverage_matrix():
    matrix = st.coverage_matrix([C])  # order 模块只有 positive → 缺 boundary
    assert any(gap == {"module": "order", "scenario_type": "boundary"}
               for gap in matrix["gaps"])
    with_gap = ss.evaluate_case(A, coverage_matrix=matrix)
    assert with_gap["gap_factor"] == ss.GAP_BOOST_FACTOR
    assert "order" in with_gap["gap_reason"] and "boundary" in with_gap["gap_reason"]
    assert with_gap["score"] > with_gap["base_score"]
    no_gap = ss.evaluate_case(A, coverage_matrix=st.coverage_matrix([A]))
    assert no_gap["gap_factor"] == 1.0
    gap_list = [{"module": "order", "scenario_type": "boundary"}]
    assert ss.evaluate_case(A, coverage_matrix=gap_list)["gap_factor"] == ss.GAP_BOOST_FACTOR


def test_change_impact_dict_list_and_defaults():
    by_module = ss.evaluate_case(A, change_impact={"order": 1.5})
    assert by_module["change_factor"] == 1.5 and "order" in by_module["change_reason"]
    by_case = ss.evaluate_case(A, change_impact={"CASE-A": {"weight": 2.0, "reason": "改了断言"}})
    assert by_case["change_factor"] == 2.0 and "改了断言" in by_case["change_reason"]
    by_list = ss.evaluate_case(A, change_impact=["order"])
    assert by_list["change_factor"] == ss.CHANGE_FACTOR_DEFAULT
    unmatched = ss.evaluate_case(A, change_impact=["payment"])
    assert unmatched["change_factor"] == 1.0
    none = ss.evaluate_case(A, change_impact=None)
    assert none["change_factor"] == 1.0
    # 变化影响只放大分数,不改变基础风险分
    assert by_module["base_score"] == none["base_score"]
    assert by_module["score"] == round(none["base_score"] * 1.5, 2)


def test_defect_history_flows_into_factors():
    baseline = ss.evaluate_case(A)
    with_history = ss.evaluate_case(A, defect_history={"order": 3})
    assert with_history["factors"]["risk_score"]["defect_density"]["count"] == 3
    assert with_history["factors"]["risk_score"]["defect_density"]["source"] == "input"
    assert with_history["base_score"] > baseline["base_score"]
    via_config = ss.select_execution_set(
        [A, B, C], risk_config={"module_criticality": {}, "defect_history": {"order": 3}})
    entry = next(e for e in via_config["selected"] if e["case_id"] == "CASE-A")
    assert entry["factors"]["risk_score"]["defect_density"]["count"] == 3


def test_select_execution_set_ranking_top_and_gate():
    result = ss.select_execution_set([B, C, A])
    assert result["total"] == 3 and result["selected_count"] == 3
    ids = [e["case_id"] for e in result["selected"]]
    assert ids[0] == "CASE-A"  # 边界 + 跨层分数最高
    assert [e["rank"] for e in result["selected"]] == [1, 2, 3]
    assert result["skipped"] == []
    assert result["gate"]["passed"] is True

    top1 = ss.select_execution_set([B, C, A], top=1)
    assert [e["case_id"] for e in top1["selected"]] == ["CASE-A"]
    assert len(top1["skipped"]) == 2
    assert all(e["selected"] is False for e in top1["skipped"])
    gate = ss.risk_gate(top1, require_priority="P3")
    assert gate["passed"] is False
    assert {m["case_id"] for m in gate["missing"]} == {"CASE-B", "CASE-C"}
    assert gate["reasons"]
    assert ss.risk_gate(top1, require_priority="P1")["passed"] is True

    # 只保留 P1 以上:低优先级被过滤,门禁按 require_priority 判定
    only_high = ss.select_execution_set([B, C, A], min_priority="P1")
    assert [e["case_id"] for e in only_high["selected"]] == ["CASE-A"]
    assert only_high["gate"]["passed"] is True
    assert ss.risk_gate(only_high, require_priority="P3")["passed"] is False

    empty = ss.select_execution_set([])
    assert empty["selected"] == [] and empty["gate"]["passed"] is True


def test_manual_level_override_requires_reason_and_audits(tmp_path):
    audit = tmp_path / "risk_override_audit.jsonl"
    for kwargs in ({"level": "P0", "reason": "", "actor": "刘四星"},
                   {"level": "P0", "reason": "因为", "actor": ""},
                   {"level": "PX", "reason": "因为", "actor": "刘四星"}):
        try:
            ss.record_risk_override("CASE-B", audit_path=audit, **kwargs)
            raise AssertionError(f"非法覆盖应报错: {kwargs}")
        except ValueError:
            pass
    assert not audit.exists()

    record = ss.record_risk_override("CASE-B", level="P0", reason="核心链路人工提级",
                                     actor="刘四星", previous_level="P3", audit_path=audit)
    assert record["level"] == "P0" and record["reason"] == "核心链路人工提级"
    assert record["actor"] == "刘四星" and record["previous_level"] == "P3" and record["ts"]
    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1 and lines[0]["case_id"] == "CASE-B"
    assert ss.read_risk_overrides(audit) == lines
    assert ss.read_risk_overrides(tmp_path / "missing.jsonl") == []

    case = dict(B)
    result = ss.apply_risk_override(case, level="P0", reason="核心链路人工提级",
                                    actor="刘四星", audit_path=audit)
    assert case["level"] == "P0"
    assert case["level_override"]["reason"] == "核心链路人工提级"
    assert case["level_override"]["actor"] == "刘四星"
    assert result["previous"] == "" and result["level"] == "P0"
    evaluated = ss.evaluate_case(case)
    assert evaluated["priority"] != "P0" or evaluated["level"] == "P0"
    assert evaluated["effective_priority"] == "P0"  # 人工 level 永远优先
    assert len(ss.read_risk_overrides(audit)) == 2


def test_plan_schedule_orders_by_risk_and_keeps_write_serial():
    write_case = {"schema_version": 2, "case_id": "CASE-W", "title": "提交保存",
                  "module": "order", "scenario_type": "positive", "risk": "write",
                  "cleanup": {"allowed_tables": ["orders"],
                              "targets": [{"table": "orders", "column": "remark"}],
                              "marker": "AUTOTEST_${run}_${case_id}"},
                  "oracles": [{"id": "O-1", "proof": "api"}]}
    plan = ss.plan_schedule([B, write_case, C, A], workers=2)
    assert plan["order"][0] == 3  # CASE-A 风险最高排最前
    assert sorted(plan["order"]) == [0, 1, 2, 3]
    flat = [index for batch in plan["batches"] for index in batch]
    assert sorted(flat) == [0, 1, 2, 3]
    write_batch = next(batch for batch in plan["batches"] if 1 in batch)
    assert write_batch == [1]  # 写用例独占批次
    assert all(len(batch) <= 2 for batch in plan["batches"])
    assert plan["risk"]["CASE-A"]["score"] >= plan["risk"]["CASE-B"]["score"]
    assert plan["risk"]["CASE-W"]["effective_priority"] in ss.PRIORITIES
