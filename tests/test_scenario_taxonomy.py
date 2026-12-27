"""Phase 1 二.2 scenario_taxonomy:8 类场景 taxonomy、覆盖矩阵与缺口、边界值批量生成。"""
from __future__ import annotations

import json

from core import risk_score
from core import scenario_taxonomy as st
from core.case_v2 import validate_v2


def test_scenario_types_exact_set():
    assert st.SCENARIO_TYPES == (
        "positive", "negative", "boundary", "permission",
        "idempotent", "concurrency", "recovery", "eventual",
    )


def test_normalize_scenario_type_aliases():
    assert st.normalize_scenario_type("happy") == "positive"
    assert st.normalize_scenario_type("正常") == "positive"
    assert st.normalize_scenario_type("idempotency") == "idempotent"
    assert st.normalize_scenario_type("Permission") == "permission"
    assert st.normalize_scenario_type("并发") == "concurrency"
    assert st.normalize_scenario_type("最终一致") == "eventual"
    assert st.normalize_scenario_type("unknown") == ""
    assert st.normalize_scenario_type("") == ""
    assert st.normalize_scenario_type(None) == ""


def test_infer_scenario_type_from_case():
    assert st.infer_scenario_type({"scenario_type": "幂等"}) == "idempotent"
    assert st.infer_scenario_type({"intent": {"scenario": "negative"}}) == "negative"
    assert st.infer_scenario_type({"tags": ["边界"]}) == "boundary"
    assert st.infer_scenario_type({"title": "并发提交同一单据"}) == "concurrency"
    assert st.infer_scenario_type({"title": "禁止删除已审批数据"}) == "negative"
    assert st.infer_scenario_type({"title": "权限不足时提示无权限"}) == "permission"
    assert st.infer_scenario_type({"title": "最终一致:异步回写"}) == "eventual"
    assert st.infer_scenario_type({"title": "重试后恢复原状态"}) == "recovery"
    assert st.infer_scenario_type({"title": "正常创建成功"}) == "positive"
    assert st.infer_scenario_type({}) == "positive"


def test_validate_and_stamp_scenario_type():
    errors = st.validate_scenario_type({"case_id": "C-1"})
    assert any("scenario_type" in e for e in errors)
    errors = st.validate_scenario_type({"case_id": "C-1", "scenario_type": "bogus"})
    assert any("bogus" in e for e in errors)
    assert st.validate_scenario_type({"case_id": "C-1", "scenario_type": "positive"}) == []
    stamped = st.stamp_scenario_type({"case_id": "C-1", "title": "正常创建成功"})
    assert stamped["scenario_type"] == "positive"
    original = {"case_id": "C-1", "title": "正常创建成功"}
    st.stamp_scenario_type(original)
    assert "scenario_type" not in original  # 不改入参
    stamped_list = st.stamp_scenario_types([
        {"case_id": "A", "title": "正常创建成功"},
        {"case_id": "B", "scenario_type": "边界"},
    ])
    assert [c["scenario_type"] for c in stamped_list] == ["positive", "boundary"]


def test_coverage_matrix_and_gaps():
    cases = [
        {"case_id": "A-1", "module": "order", "scenario_type": "positive"},
        {"case_id": "A-2", "module": "order", "scenario_type": "negative"},
        {"case_id": "B-1", "module": "refund", "scenario_type": "positive"},
        {"case_id": "B-2", "module": "refund", "scenario_type": "boundary"},
        {"case_id": "B-3", "module": "refund", "scenario_type": "happy"},
        {"case_id": "C-1", "module": "refund", "scenario_type": "并发"},
        {"case_id": "D-1", "module": "refund"},  # 缺 scenario_type
    ]
    matrix = st.coverage_matrix(cases, modules=["order", "refund", "payment"])
    assert matrix["schema_version"] == 1
    assert matrix["types"] == list(st.SCENARIO_TYPES)
    assert matrix["modules"]["order"]["counts"]["positive"] == 1
    assert matrix["modules"]["order"]["counts"]["negative"] == 1
    assert matrix["modules"]["order"]["covered_types"] == ["positive", "negative"]
    assert matrix["modules"]["order"]["missing_types"] == [
        "boundary", "permission", "idempotent", "concurrency", "recovery", "eventual"]
    assert matrix["modules"]["refund"]["counts"]["positive"] == 2  # happy 归一为 positive
    assert matrix["modules"]["refund"]["counts"]["concurrency"] == 1
    assert matrix["modules"]["payment"]["total"] == 0
    assert set(matrix["modules"]["payment"]["missing_types"]) == set(st.SCENARIO_TYPES)
    assert {"module": "payment", "scenario_type": "positive"} in matrix["gaps"]
    assert len(matrix["invalid_cases"]) == 1
    assert matrix["invalid_cases"][0]["case_id"] == "D-1"
    assert matrix["total_cases"] == 7
    assert matrix["gaps"] == st.coverage_gaps(matrix)


def test_render_matrix_markdown():
    matrix = st.coverage_matrix([
        {"case_id": "A-1", "module": "order", "scenario_type": "positive"},
    ], modules=["order", "payment"])
    md = st.render_matrix_markdown(matrix)
    assert "order" in md and "payment" in md
    assert "positive" in md
    assert "|" in md
    assert "缺口" in md


def test_boundary_values_numeric():
    values = st.boundary_values({"field": "qty", "type": "integer", "min": 1, "max": 10})
    labels = {(v["label"], v["value"], v["expect"]) for v in values}
    assert ("min", 1, "accepted") in labels
    assert ("min-1", 0, "rejected") in labels
    assert ("min+1", 2, "accepted") in labels
    assert ("max", 10, "accepted") in labels
    assert ("max-1", 9, "accepted") in labels
    assert ("max+1", 11, "rejected") in labels
    for item in values:
        assert item["field"] == "qty"
        assert item["kind"] in ("numeric", "integer", "number")
    floats = st.boundary_values({"field": "rate", "type": "number", "min": 0.5, "max": 1.0})
    assert any(v["value"] == 0.5 and v["expect"] == "accepted" for v in floats)
    assert any(v["value"] == 1.1 and v["expect"] == "rejected" for v in floats)
    # 去重:min == max 时边界值不重复
    single = st.boundary_values({"field": "n", "type": "integer", "min": 5, "max": 5})
    pairs = [(v["label"], v["value"]) for v in single]
    assert len(pairs) == len(set(pairs))


def test_boundary_values_string():
    values = st.boundary_values(
        {"field": "name", "type": "string", "min_length": 1, "max_length": 5,
         "required": True})
    labels = {(v["label"], v["expect"]) for v in values}
    assert ("empty", "rejected") in labels
    assert ("length_min", "accepted") in labels
    assert ("length_max", "accepted") in labels
    assert ("length_max+1", "rejected") in labels
    assert ("null", "rejected") in labels
    assert any(v["label"] == "length_max" and v["value"] == "a" * 5 for v in values)
    assert any(v["label"] == "length_max+1" and v["value"] == "a" * 6 for v in values)
    optional = st.boundary_values({"field": "remark", "type": "string", "max_length": 3})
    assert any(v["label"] == "empty" and v["expect"] == "accepted" for v in optional)
    assert any(v["label"] == "null" and v["expect"] == "accepted" for v in optional)
    assert any(v["label"] == "length_max" and v["value"] == "a" * 3 for v in optional)


def test_boundary_values_date_enum_bool():
    dates = st.boundary_values(
        {"field": "start", "type": "date", "min": "2026-01-01", "max": "2026-01-31"})
    pairs = {(v["value"], v["expect"]) for v in dates}
    assert ("2026-01-01", "accepted") in pairs
    assert ("2025-12-31", "rejected") in pairs
    assert ("2026-01-31", "accepted") in pairs
    assert ("2026-02-01", "rejected") in pairs
    enum = st.boundary_values(
        {"field": "status", "type": "enum", "values": ["A", "B"], "required": True})
    assert any(v["value"] == "A" and v["expect"] == "accepted" for v in enum)
    assert any(v["expect"] == "rejected" and v["value"] not in ("A", "B") for v in enum)
    assert any(v["label"] == "null" and v["expect"] == "rejected" for v in enum)
    bools = st.boundary_values({"field": "flag", "type": "boolean", "required": True})
    assert any(v["value"] is True and v["expect"] == "accepted" for v in bools)
    assert any(v["expect"] == "rejected" for v in bools)


def test_boundary_values_duplicate_and_unknown():
    dup = st.boundary_values(
        {"field": "code", "type": "string", "max_length": 8, "unique": True,
         "required": True})
    assert any(v["label"] == "duplicate" and v["expect"] == "rejected" for v in dup)
    assert st.boundary_values({"field": "x", "type": "unknown"}) == []
    assert st.boundary_values({}) == []


def test_boundary_cases_are_valid_v2_drafts():
    cases = st.boundary_cases([
        {"field": "qty", "type": "integer", "min": 1, "max": 10},
        {"field": "name", "type": "string", "max_length": 5, "required": True},
    ], module="order")
    assert cases
    ids = [c["case_id"] for c in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        assert case["schema_version"] == 2
        assert case["scenario_type"] == "boundary"
        assert case["status"] == "draft"
        assert case["risk"] == "read_only"
        assert case["module"] == "order"
        assert validate_v2(case) == []
        assert case["oracles"] and case["oracles"][0]["operator"] == "equals"
        assert case["oracles"][0]["proof"] == "api"
        assert case["boundary"]["field"] in ("qty", "name")
        assert case["traceability"]["rules"] == [f"boundary:{case['boundary']['kind']}"]
        assert case["generator"]["name"] == "scenario_taxonomy"
        assert case["generator"]["status"] == "draft"
    dict_cases = st.boundary_cases(
        {"qty": {"type": "integer", "min": 1, "max": 10}}, id_prefix="BND2")
    assert dict_cases and all(c["case_id"].startswith("BND2-") for c in dict_cases)


def test_boundary_cases_empty_and_invalid():
    assert st.boundary_cases([]) == []
    assert st.boundary_cases({}) == []
    assert st.boundary_cases("not-a-list") == []


def test_risk_score_accepts_new_scenario_names():
    for name in st.SCENARIO_TYPES:
        case = {"case_id": f"C-{name}", "scenario_type": name, "title": "t",
                "steps": [{"action": "click", "target": "x"}],
                "intent": {"scenario": name}}
        result = risk_score.score_v2_case(case)
        assert result["score"] > 0
        assert "scenario" in result["factors"]
    # 旧命名保持兼容
    legacy = risk_score.score_v2_case({"case_id": "C-old", "tags": "idempotency",
                                       "title": "t"})
    assert legacy["factors"]["scenario"]["type"] == "idempotency"
    explicit = risk_score.score_v2_case({"case_id": "C-new", "scenario_type": "concurrency",
                                         "title": "t"})
    assert explicit["factors"]["scenario"]["type"] == "concurrency"


def test_write_matrix(tmp_path):
    matrix = st.coverage_matrix([{"case_id": "A-1", "module": "order",
                                  "scenario_type": "positive"}])
    path = st.write_matrix(matrix, tmp_path / "matrix.json")
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))["modules"]["order"]["total"] == 1
