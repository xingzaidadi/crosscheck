"""测试数据列接入:字段=值/JSON 绑定到步骤,缺值才记 NEEDS_VALUE。WS-144 TC02/TC07。"""
from __future__ import annotations

from types import SimpleNamespace

from core.case_compile import compile_case
from core.ui_test_intake import build_ui_intent, parse_test_data


def _raw(**values):
    defaults = {"name": "TC2-查询", "case_id": "TC2", "module": "/模块/列表", "level": "P0",
                "preconditions": "", "test_data": "", "notes": "", "tags": "",
                "edit_mode": "", "owner_name": "", "owner_id": "", "role": "", "risk": "",
                "steps_text": "在查询区输入成本测算编号\n选择采购品类\n点击搜索",
                "expected_text": "表格展示匹配结果"}
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_parse_test_data_accepts_key_value_lines():
    assert parse_test_data("成本测算编号=COST001\n采购品类：国际物流") == {
        "成本测算编号": "COST001", "采购品类": "国际物流"}


def test_parse_test_data_accepts_semicolons_and_json():
    assert parse_test_data("成本测算编号=COST001；采购组织=中国区") == {
        "成本测算编号": "COST001", "采购组织": "中国区"}
    assert parse_test_data('{"成本测算编号": "COST001"}') == {"成本测算编号": "COST001"}


def test_intent_binds_test_data_and_clears_missing_inputs():
    intent = build_ui_intent(
        _raw(test_data="成本测算编号=COST001\n采购品类=国际物流"),
        "https://test.example/list")
    assert intent.missing_inputs == []
    assert {"action": "text", "label": "成本测算编号", "value": "COST001"} in intent.actions
    assert {"action": "select", "label": "采购品类", "value": "国际物流"} in intent.actions
    assert {"action": "click", "text": "采购品类"} not in intent.actions
    assert intent.filled_inputs == ["在查询区输入成本测算编号", "选择采购品类"]


def test_unbound_field_keeps_missing_input():
    intent = build_ui_intent(
        _raw(test_data="采购品类=国际物流"), "https://test.example/list")
    assert intent.missing_inputs == ["在查询区输入成本测算编号"]


def test_compile_case_uses_test_data_instead_of_needs_value():
    case, issues = compile_case(
        _raw(test_data="成本测算编号=COST001\n采购品类=国际物流"),
        "https://test.example/list")
    assert not [issue for issue in issues if issue["code"] == "NEEDS_VALUE"]
    fills = [step for step in case["steps"] if step["action"] == "fill"]
    assert fills == [{"action": "fill", "target": "成本测算编号", "value": "COST001"}]


def test_compile_case_without_test_data_still_reports_needs_value():
    _, issues = compile_case(_raw(), "https://test.example/list")
    assert [issue["code"] for issue in issues].count("NEEDS_VALUE") == 2
