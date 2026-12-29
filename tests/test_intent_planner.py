"""Phase 1 一.3 intent_planner:RequirementItem → TestIntent → v2 草稿 → business_oracle 候选。"""
from __future__ import annotations

from core import intent_planner as ip
from core import requirement_model as rm
from core import scenario_taxonomy as st
from core.business_oracle import VALID_LAYERS, validate_business_oracle, validate_business_oracles
from core.case_v2 import ORACLE_PROOFS, validate_v2

PRD = """# 订单管理

## 5.2 订单列表
- 角色：销售员，在「订单列表」页面中仅审批中的订单才可展示作废按钮
- 角色：销售员，在「订单列表」页面中禁止删除已完成的订单
- 角色：销售员，若金额超过 1000 则在「订单列表」页面中需经理审批
- 角色：销售员，在「订单列表」页面中应展示订单编号
- 订单状态：草稿，审批中，已完成，已作废
- 点击作废按钮后订单状态变更为已作废
- 订单编号必填，最大长度 20
- 数量 >= 1 且 <= 999
- 优先级枚举值：普通、加急

## 7. 权限说明
- 销售员可以查看自己的订单
- 审核员和复核员不能删除订单
"""


def _model():
    return rm.extract_items(PRD, source_type="prd", module="order")


def _by_kind(model, kind):
    return [item for item in model["items"] if item["kind"] == kind]


def test_plan_intents_structure():
    model = _model()
    intents = ip.plan_intents(model, module="order")
    assert len(intents) == model["total"]
    ids = [intent["id"] for intent in intents]
    assert len(ids) == len(set(ids))
    assert all(intent_id.startswith("INT-") for intent_id in ids)
    items = {item["id"]: item for item in model["items"]}
    for intent in intents:
        assert intent["requirement_ids"] == [intent["requirement_ref"]]
        assert intent["requirement_ref"] in items
        item = items[intent["requirement_ref"]]
        assert intent["source_quote"] == item["source_quote"]
        assert intent["confidence"] == item["confidence"]
        assert intent["module"] == "order"
        assert intent["scenario_type"] in st.SCENARIO_TYPES
        assert intent["risk"] in ("write", "read_only")
        assert intent["status"] == "draft"
        assert isinstance(intent["preconditions"], list)
        assert isinstance(intent["action"], dict) and intent["action"]
        assert intent["business_result"]
        assert intent["risk_type"]
        assert "role" in intent


def test_scenario_type_mapping_by_kind_and_rule():
    model = _model()
    intents = ip.plan_intents(model)
    items = {item["id"]: item for item in model["items"]}
    for intent in intents:
        item = items[intent["requirement_ref"]]
        if item["kind"] == "rule":
            expected = {"must_show": "positive", "must_not": "negative",
                        "only_when": "permission", "conditional": "positive"}[item["rules"][0]]
            assert intent["scenario_type"] == expected, item["text"]
        elif item["kind"] == "field_constraint":
            assert intent["scenario_type"] == "boundary"
        elif item["kind"] == "permission":
            assert intent["scenario_type"] == "permission"
        else:
            assert intent["scenario_type"] == "positive"


def test_risk_type_and_write_classification():
    model = _model()
    intents = ip.plan_intents(model)
    items = {item["id"]: item for item in model["items"]}
    by_text = {}
    for intent in intents:
        item = items[intent["requirement_ref"]]
        by_text[(item["kind"], item["text"])] = intent
    show = next(i for (kind, text), i in by_text.items()
                if kind == "rule" and "应展示订单编号" in text)
    assert show["risk"] == "read_only"
    assert show["risk_type"] == "must_show"
    transition = next(i for (kind, text), i in by_text.items()
                      if kind == "state_machine" and "变更为已作废" in text)
    assert transition["risk"] == "write"
    assert transition["risk_type"] == "state_transition"
    forbidden = next(i for (kind, text), i in by_text.items()
                     if kind == "rule" and "禁止删除" in text)
    assert forbidden["scenario_type"] == "negative"
    assert forbidden["risk"] == "read_only"  # 负向/权限场景不落写操作
    perm = next(i for (kind, text), i in by_text.items() if kind == "permission")
    assert perm["risk"] == "read_only"
    assert perm["risk_type"] == "permission"


def test_intent_role_and_action():
    model = _model()
    intents = ip.plan_intents(model)
    items = {item["id"]: item for item in model["items"]}
    rule_intents = [i for i in intents if items[i["requirement_ref"]]["kind"] == "rule"]
    assert all(i["role"] == "销售员" for i in rule_intents)
    perm_intents = [i for i in intents if items[i["requirement_ref"]]["kind"] == "permission"]
    roles = {r for i in perm_intents for r in i["action"].get("roles", [])}
    assert {"销售员", "审核员", "复核员"} <= roles
    boundary = next(i for i in intents
                    if items[i["requirement_ref"]]["kind"] == "field_constraint")
    assert boundary["action"]["capability"] == "boundary_probe"


def test_intent_to_case_valid_v2_draft():
    model = _model()
    items = {item["id"]: item for item in model["items"]}
    for intent in ip.plan_intents(model):
        case = ip.intent_to_case(intent, items[intent["requirement_ref"]])
        assert validate_v2(case) == [], (intent["id"], validate_v2(case))
        assert validate_business_oracles(case) == []
        assert case["schema_version"] == 2
        assert case["case_id"] == f"{intent['id']}-CASE"
        assert case["scenario_type"] == intent["scenario_type"]
        assert case["status"] == "draft"
        assert case["risk"] == intent["risk"]
        assert case["traceability"]["requirements"] == [intent["requirement_ref"]]
        assert case["traceability"]["rules"] == [intent["risk_type"]]
        assert case["intent"]["under_test"]
        assert case["intent"]["scenario"] == intent["scenario_type"]
        assert case["oracles"] and all(o["proof"] in ORACLE_PROOFS for o in case["oracles"])
        assert case["business_oracles"]
        assert case["origin"]["planner"] == "intent_planner"
        assert case["origin"]["intent_id"] == intent["id"]
        assert case["source"]["requirement_ref"] == intent["requirement_ref"]
        if intent["role"]:
            assert case["actors"] == [intent["role"]]
        if intent["risk"] == "write":
            assert case["cleanup"]["marker"] == "AUTOTEST_${run}_${case_id}"
        # 不改入参
        assert "case_id" not in intent


def test_oracle_candidates():
    model = _model()
    items = {item["id"]: item for item in model["items"]}
    for intent in ip.plan_intents(model):
        item = items[intent["requirement_ref"]]
        candidates = ip.oracle_candidates(intent, item)
        assert candidates
        for candidate in candidates:
            assert candidate["id"].startswith("BO-")
            assert candidate["authority"] in VALID_LAYERS
            assert candidate["strict"] is True
            assert candidate["status"] == "draft"
            assert candidate["provenance"]["generated_by"] in ("ai", "casegen", "manual")
            assert validate_business_oracle(candidate) == []
            assert candidate["target"] and candidate["expect"]
            assert candidate["source"] == intent["source_quote"]


def test_oracle_candidates_uses_eventual_for_async_hint():
    intent = {"id": "INT-900", "requirement_ref": "REQ-900", "scenario_type": "positive",
              "risk_type": "must_show", "source_quote": "异步回写状态",
              "business_result": "状态异步变为已完成", "module": "order"}
    item = {"id": "REQ-900", "kind": "state_machine", "text": "异步回写状态",
            "source_quote": "异步回写状态", "constraints": []}
    candidates = ip.oracle_candidates(intent, item)
    assert any(c["type"] == "eventual_consistency" for c in candidates)


def test_plan_cases_closes_coverage_loop():
    model = _model()
    result = ip.plan_cases(model, module="order")
    assert result["schema_version"] == 1
    assert result["module"] == "order"
    assert len(result["intents"]) == len(result["cases"]) == model["total"]
    assert result["skipped"] == []
    assert all(validate_v2(case) == [] for case in result["cases"])
    report = rm.coverage_traceability(model, result["cases"])
    assert report["coverage"] == 1.0
    assert report["gaps"] == []
    assert report["total"] == model["total"]
    assert result["coverage"]["coverage"] == 1.0
    assert result["gate"]["passed"] is True


def test_plan_cases_skips_needs_input():
    prd = "- 在「订单列表」页面中应展示订单编号\n- 角色：销售员，在「订单列表」页面中应展示订单金额\n"
    model = rm.extract_items(prd, source_type="prd", module="order")
    assert any(item["status"] == "needs_input" for item in model["items"])
    result = ip.plan_cases(model)
    skipped_ids = {entry["requirement_id"] for entry in result["skipped"]}
    assert skipped_ids
    assert all(entry["reason"] == "needs_input" for entry in result["skipped"])
    planned_ids = {intent["requirement_ref"] for intent in result["intents"]}
    assert not (skipped_ids & planned_ids)
    report = rm.coverage_traceability(model, result["cases"])
    assert set(report["uncovered"]) == skipped_ids
    assert result["gate"]["passed"] is False
    plan = rm.remediation_tasks(report)
    assert {t["requirement_id"] for t in plan["tasks"]} == skipped_ids


def test_plan_cases_empty_and_invalid():
    result = ip.plan_cases({"items": []})
    assert result["intents"] == [] and result["cases"] == [] and result["skipped"] == []
    assert result["gate"]["passed"] is True
    assert ip.plan_intents([{"id": "X"}]) == []  # 缺 kind 的条目跳过


def _field_item(constraint, text="约束文本"):
    return {"items": [{
        "id": "REQ-001", "kind": "field_constraint", "text": text,
        "source_quote": text, "constraints": [constraint],
        "entities": [], "confidence": 0.9, "status": "ready", "priority": "P1",
    }]}


def test_constraint_expect_uses_default_value():
    intent = ip.plan_intents(_field_item({"field": "状态页签", "default": "待处理"}))[0]
    assert intent["business_result"] == "状态页签 默认 待处理"


def test_constraint_expect_uses_restricted_value():
    intent = ip.plan_intents(_field_item({"field": "采购场景", "restricted": "需要通过中间页带入"}))[0]
    assert intent["business_result"] == "采购场景 取值受限:需要通过中间页带入"


def test_field_constraint_without_known_rule_falls_back_to_item_text():
    text = "③ 结果模式页签，默认整单"
    intent = ip.plan_intents(_field_item({"field": ""}, text=text))[0]
    assert intent["business_result"] == text
    assert "满足约束" not in intent["business_result"]
