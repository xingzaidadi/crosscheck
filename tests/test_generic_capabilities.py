"""通用能力扩展:公式、控件状态、接口契约都按"能判定才生成断言"落地。

这些规则来自真实业务语料,但实现里不含任何业务字段/页面/表名:识别的是
「等号+算术表达式」「只读/可编辑」「必含字段列表」这类通用措辞。
"""
from __future__ import annotations

from types import SimpleNamespace

from core.case_compile import compile_case
from core.expectation_ledger import build_expectation_ledger


def raw(**values):
    defaults = {"name": "TC-CAP", "case_id": "TC-CAP", "preconditions": "",
                "steps_text": "", "expected_text": "", "module": "列表"}
    defaults.update(values)
    return SimpleNamespace(**defaults)


def _oracles(case, kind):
    return [item for item in case["oracles"]
            if (item.get("exec") or {}).get("kind") == kind]


def test_formula_line_becomes_strict_formula_oracle():
    case, issues = compile_case(
        raw(expected_text="境内车辆金额 = 单价×国内段"), "https://x.test")
    formula = _oracles(case, "formula_equals")
    assert len(formula) == 1, case["oracles"]
    assert formula[0]["operator"] == "equals"          # 严格算子,可参与门禁
    assert formula[0]["proof"] == "ui"
    assert formula[0]["exec"]["value"] == "境内车辆金额"
    assert formula[0]["exec"]["formula"] == "单价×国内段"
    assert not [i for i in issues if i["code"] == "NOT_OBSERVABLE"], issues
    assert build_expectation_ledger(case)["judgeable"] == 1


def test_vague_numeric_line_stays_unresolved_with_capability_demand():
    case, issues = compile_case(raw(expected_text="四舍五入正确"), "https://x.test")
    assert not _oracles(case, "formula_equals")
    assert any(i["code"] == "NOT_OBSERVABLE" for i in issues)
    ledger = build_expectation_ledger(case)
    assert ledger["judgeable"] == 0
    assert ledger["capability_demand"][0]["class"] == "numeric_formula"


def test_readonly_wording_compiles_to_control_state_oracle():
    case, _ = compile_case(
        raw(expected_text="行内编辑不可用（readonly）"), "https://x.test")
    readonly = _oracles(case, "readonly")
    assert readonly and readonly[0]["exec"]["expected"] is True, case["oracles"]


def test_editable_wording_compiles_to_negative_readonly_oracle():
    case, _ = compile_case(
        raw(expected_text="解锁后恢复可编辑状态"), "https://x.test")
    readonly = _oracles(case, "readonly")
    assert readonly and readonly[0]["exec"]["expected"] is False, case["oracles"]


def test_button_presence_wording_compiles_to_visibility_oracle():
    case, _ = compile_case(
        raw(expected_text="车型信息表和基线模版有“锁定”按钮"), "https://x.test")
    labels = {o["exec"]["value"] for o in _oracles(case, "visibility")}
    assert "锁定" in labels, case["oracles"]


def test_required_field_list_becomes_typed_api_field_assertions():
    case, issues = compile_case(
        raw(expected_text="必含字段：id/estimationCode/estimationType/status/templates"),
        "https://x.test")
    fields = _oracles(case, "api_field")
    assert {item["exec"]["field_path"] for item in fields} == {
        "id", "estimationCode", "estimationType", "status", "templates"}
    assert all(item["proof"] == "api" for item in fields)
    assert any(i["code"] == "ROUTED_API" for i in issues)
    ledger = build_expectation_ledger(case)
    assert ledger["judgeable"] == 1                     # 整行成为跨层 typed 预期


def test_braced_return_shape_becomes_api_field_assertions():
    case, _ = compile_case(
        raw(expected_text="返回 {id, estimationCode}"), "https://x.test")
    fields = {item["exec"]["field_path"] for item in _oracles(case, "api_field")}
    assert fields == {"id", "estimationCode"}
