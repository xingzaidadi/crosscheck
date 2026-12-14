"""只读验收的筛选输入能力:filter 步骤 + purpose=query 风险豁免。

只读策略下,"在搜索框/筛选条件里输入关键字"是读取行为,不能被当成改表单的写动作
拦下;但真正的写/破坏性动作仍必须被拦。这里覆盖步骤映射、合同校验与风险策略三层。
"""
from __future__ import annotations

from core.case_contract import validate_contract
from core.case_execution import steps_to_actions
from core.case_v2 import validate_v2
from core.ui_agent.risk_policy import assess_action


FILTER_STEP = {"action": "filter", "target": "需求单号/需求名称",
               "value": "REQ2026121100013"}


def _contract_case(steps):
    return {
        "schema_version": 2,
        "case_id": "RF-1",
        "title": "只读筛选输入",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "列表按需求单号筛选"},
        "preconditions": [],
        "action": {"capability": "ui_run"},
        "steps": steps,
        "oracles": [],
        "issues": [],
        "risk": "read_only",
        "source": {"steps": "在需求单号/需求名称输入 REQ2026121100013 后查询",
                   "expected": ""},
    }


def test_filter_step_maps_to_query_text_action():
    actions = steps_to_actions([FILTER_STEP])
    assert actions == [{"action": "text", "label": "需求单号/需求名称",
                        "value": "REQ2026121100013", "purpose": "query"}]


def test_filter_step_passes_v2_and_contract_validation():
    case = _contract_case([{"action": "page", "target": "https://x.test/list"},
                           FILTER_STEP,
                           {"action": "click", "target": "查询"}])
    assert validate_v2(case) == []
    assert validate_contract(case) == []


def test_filter_step_still_requires_target_and_value():
    for step in ({"action": "filter", "value": "x"},
                 {"action": "filter", "target": "关键字"}):
        errors = validate_v2(_contract_case([step]))
        assert any("filter" in error for error in errors), errors


def test_read_only_policy_allows_purpose_query_input():
    decision = assess_action(
        {"action": "text", "label": "需求单号/需求名称",
         "value": "REQ2026121100013", "purpose": "query"},
        policy="read_only")
    assert decision.allowed is True
    assert decision.level == "read_only"


def test_read_only_policy_still_blocks_plain_form_fill():
    decision = assess_action(
        {"action": "text", "label": "需求名称", "value": "测试"},
        policy="read_only")
    assert decision.allowed is False
    assert decision.level == "write"


def test_purpose_query_does_not_exempt_write_or_destructive_terms():
    submit = assess_action(
        {"action": "text", "label": "提交备注", "value": "x", "purpose": "query"},
        policy="read_only")
    assert submit.allowed is False, "文本含写关键词时 purpose 不能豁免"
    delete = assess_action(
        {"action": "select", "label": "删除原因", "value": "x", "purpose": "query"},
        policy="read_only", allow_write=True, write_scope="case", allow_destructive=True)
    assert delete.allowed is False
    assert delete.level == "destructive"


def test_purpose_query_only_applies_to_input_actions():
    decision = assess_action(
        {"action": "upload", "label": "附件", "value": "a.csv", "purpose": "query"},
        policy="read_only")
    assert decision.allowed is False


def test_prose_compiler_emits_filter_for_query_purpose():
    from core.case_compile import _step_from_action
    step = _step_from_action({"action": "text", "label": "需求单号/需求名称",
                              "value": "REQ2026121100013", "purpose": "query"})
    assert step == FILTER_STEP
    plain = _step_from_action({"action": "text", "label": "需求名称", "value": "测试"})
    assert plain["action"] == "fill"


def test_query_value_may_contain_write_words():
    """搜索值只是数据:值里出现"驳回"这类写动词,不代表在提交写操作。"""
    decision = assess_action(
        {"action": "text", "label": "需求单号/需求名称",
         "value": "消息测试驳回", "purpose": "query"},
        policy="read_only")
    assert decision.allowed is True
    assert decision.level == "read_only"


def test_query_label_with_write_word_is_still_blocked():
    """豁免只针对输入值;控件本身携带写语义(驳回原因)仍然拦截。"""
    decision = assess_action(
        {"action": "text", "label": "驳回原因", "value": "x", "purpose": "query"},
        policy="read_only")
    assert decision.allowed is False
    assert decision.level == "write"


def test_select_step_with_filter_purpose_is_read_only():
    """列表页的筛选下拉(处理状态/风险等级等)属于只读验收动作:
    步骤显式声明 purpose=query,风险策略放行;未声明时仍按写动作拦截。"""
    actions = steps_to_actions([{"action": "select", "target": "处理状态",
                                 "value": "风险关闭", "purpose": "query"}])
    assert actions == [{"action": "select", "label": "处理状态",
                        "value": "风险关闭", "purpose": "query"}]
    assert assess_action(actions[0], policy="read_only").allowed is True
    plain = steps_to_actions([{"action": "select", "target": "处理状态",
                               "value": "风险关闭"}])
    assert assess_action(plain[0], policy="read_only").allowed is False
    case = _contract_case([{"action": "page", "target": "https://x.test/list"},
                           {"action": "select", "target": "处理状态",
                            "value": "风险关闭", "purpose": "query"}])
    assert validate_v2(case) == []
