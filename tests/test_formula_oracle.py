"""数值公式能力:把「字段A = 字段B×字段C」转成可执行的严格断言。

公式行过去全部落在 NOT_OBSERVABLE,因为框架只会做文字可见性判断。这里固定
通用能力边界:只识别"等号 + 算术表达式 + 字段操作数"的行,解析不了就保持
未解析,绝不猜公式。
"""
from __future__ import annotations

import pytest

from core.formula_oracle import evaluate_formula, numeric_value, parse_formula_line


class Node:
    """Minimal Playwright locator stand-in."""

    def __init__(self, text="", value=None, count=1, children=None):
        self.text = text
        self.value = value
        self._count = count
        self.children = children or {}
        self.first = self

    def count(self):
        return self._count

    def is_visible(self):
        return self._count > 0

    def inner_text(self, timeout=None):
        return self.text

    def input_value(self):
        return self.value

    def locator(self, selector):
        return self.children.get(selector, Node(count=0))


def page_with(fields: dict[str, str]):
    class Page:
        def get_by_text(self, text, exact=True):
            value = fields.get(text)
            if value is None:
                return Node(count=0)
            scope = Node(children={"input, textarea, select": Node(value=str(value))})
            return Node(text=text, children={
                "xpath=ancestor-or-self::*[self::label or self::td or self::th or self::div][1]": scope,
            })
    return Page()


# ── 解析:只认真正的公式行 ────────────────────────────────────────────


def test_parse_formula_line_extracts_target_and_expression():
    parsed = parse_formula_line("境内车辆金额 = 单价×国内段")
    assert parsed == {"target": "境内车辆金额", "formula": "单价×国内段", "precision": 2}


def test_parse_formula_line_strips_display_unit_and_reads_precision():
    parsed = parse_formula_line("国内段时长 = 国内段/60/24+1（天），保留2位小数")
    assert parsed is not None
    assert parsed["formula"] == "国内段/60/24+1"
    assert parsed["precision"] == 2


def test_parse_formula_line_keeps_grouping_parentheses():
    parsed = parse_formula_line("境内运费 = (司机+车辆+路桥)×(1+返程空车率)+货物险")
    assert parsed["formula"] == "(司机+车辆+路桥)×(1+返程空车率)+货物险"


@pytest.mark.parametrize("line", [
    "类型 = MANUAL",
    "状态变为已完成",
    "四舍五入正确",
    "境外运费公式同理",
    "所有计算结果保留2位小数",
    "金额按CNY/USD正确展示格式",
])
def test_non_formula_lines_are_not_parsed(line):
    assert parse_formula_line(line) is None


# ── 纯计算:缺值/除零/单位换算 ──────────────────────────────────────


def test_evaluate_formula_computes_expected_value():
    result = evaluate_formula("单价×国内段", {"单价": 10, "国内段": 100})
    assert result["ok"] is True
    assert result["expected"] == 1000


def test_evaluate_formula_supports_nested_parentheses():
    result = evaluate_formula("(司机+车辆+路桥)×(1+返程空车率)+货物险",
                              {"司机": 1, "车辆": 2, "路桥": 3, "返程空车率": 0.5, "货物险": 4})
    assert result["ok"] is True
    assert result["expected"] == 13


def test_evaluate_formula_reports_missing_operands_instead_of_guessing():
    result = evaluate_formula("单价×国内段", {"单价": 10})
    assert result["ok"] is None
    assert result["missing"] == ["国内段"]


def test_evaluate_formula_division_by_zero_is_not_a_failure():
    result = evaluate_formula("金额/数量", {"金额": 10, "数量": 0})
    assert result["ok"] is None
    assert "除" in result["reason"]


@pytest.mark.parametrize("raw, expected", [
    ("1,234.50", 1234.5),
    ("￥ 1,234.50 元", 1234.5),
    ("1.5%", 0.015),
    ("  42 ", 42.0),
    ("abc", None),
    ("", None),
])
def test_numeric_value_normalizes_display_text(raw, expected):
    assert numeric_value(raw) == expected


# ── 判定:读页面字段值再比对 ────────────────────────────────────────


def test_formula_oracle_passes_when_page_values_match():
    from core.ui_exec import evaluate_oracle

    page = page_with({"境内车辆金额": "1000", "单价": "10", "国内段": "100"})
    result = evaluate_oracle(page, {"kind": "formula_equals", "value": "境内车辆金额",
                                    "formula": "单价×国内段", "precision": 2})
    assert result["passed"] is True


def test_formula_oracle_fails_on_real_mismatch():
    from core.ui_exec import evaluate_oracle

    page = page_with({"境内车辆金额": "999", "单价": "10", "国内段": "100"})
    result = evaluate_oracle(page, {"kind": "formula_equals", "value": "境内车辆金额",
                                    "formula": "单价×国内段", "precision": 2})
    assert result["passed"] is False


def test_formula_oracle_is_inconclusive_when_operand_is_missing():
    from core.ui_exec import evaluate_oracle

    page = page_with({"境内车辆金额": "1000", "单价": "10"})
    result = evaluate_oracle(page, {"kind": "formula_equals", "value": "境内车辆金额",
                                    "formula": "单价×国内段", "precision": 2})
    assert result["passed"] is None
