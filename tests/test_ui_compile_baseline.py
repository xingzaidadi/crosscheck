"""P0-4 编译率基线与 LOW_CONFIDENCE 编译告警。

保证:
  1. 50 条语料编译率 ≥ 90%(计划验收线),失败用例可枚举且只允许是已知缺口。
  2. 有操作意图但没编译出动作、输入缺值、预期未解析 → 都进 low_confidence,
     报告中可逐条查看,不静默执行。
  3. 新补的「每页显示 N 条」措辞规则有测试。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.case_source import RawCase  # noqa: E402
from core.ui_test_intake import build_ui_intent  # noqa: E402
from scripts.ui_compile_baseline import DEFAULT_CORPUS, build_report  # noqa: E402

URL = "https://migou.test.mioffice.cn"


def test_corpus_compile_rate_at_least_90_percent():
    report = build_report(DEFAULT_CORPUS, URL)
    assert report["total"] == 50
    assert report["compile_rate"] >= 0.90, report["gaps"]
    failed = {row["case_id"] for row in report["cases"] if not row["compiled"]}
    assert failed <= {"TC47", "TC48", "TC49", "TC50"}, failed


def test_low_confidence_flags_missing_input_and_unmatched_action():
    case = RawCase(name="X-缺值", steps_text="点击“保存”\n在名称输入框中输入测试名称",
                   expected_text="提示“保存成功”")
    intent = build_ui_intent(case, URL)
    kinds = {item["kind"] for item in intent.low_confidence}
    assert "missing_input" in kinds, intent.low_confidence
    assert "action_unmatched" in kinds, intent.low_confidence
    assert "low_confidence" in intent.to_dict()


def test_unresolved_expectation_is_flagged():
    case = RawCase(name="X-预期", steps_text="点击“查询”", expected_text="流程正常流转")
    intent = build_ui_intent(case, URL)
    assert intent.unresolved_expectations
    assert any(item["kind"] == "expectation_unresolved" for item in intent.low_confidence)


def test_page_size_with_visible_word_compiles():
    case = RawCase(name="X-每页", steps_text="点击“查询”", expected_text="每页显示 20 条")
    intent = build_ui_intent(case, URL)
    assert not intent.unresolved_expectations, intent.unresolved_expectations
    assert any(oracle.kind == "page_size" and oracle.value == "20" for oracle in intent.oracles)
