"""Rule-based casebook compiler: step/oracle grammar, review routing, coverage.

Offline only. The workbook test builds its own xlsx so the repository does not
depend on any local casebook file.
"""
from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import yaml

from core.case_v2 import validate_v2
from core.rule_case_compiler import (
    compile_report,
    compile_row,
    compile_rows,
    compile_workbook,
    page_map_from_rows,
    parse_expect,
    parse_step,
)

PAGES = {"风险处理员配置": "https://x.test/risk/handler", "PG01": "https://x.test/risk/handler",
         "风险评估": "https://x.test/risk/handling", "PG03": "https://x.test/risk/handling"}


def row(**values):
    defaults = {
        "用例编号": "T-1", "标题": "列表展示", "需求编号": "R-1", "优先级": "P0",
        "页面编号": "PG01", "前置数据": "无", "写操作级别": "只读", "恢复动作": "",
        "步骤": "1. 打开「风险处理员配置」\n2. 点击「查询」",
        "预期": "1. 显示「风险处理员配置」\n2. 列表列为：组织、处理员、操作",
        "状态": "可执行", "状态原因": "",
    }
    defaults.update(values)
    return defaults


# ── step grammar ────────────────────────────────────────────────────
def test_step_navigation_and_page_fallback():
    step, issue = parse_step("打开「风险处理员配置」", pages=PAGES, fallback_url="")
    assert step == {"action": "page", "target": "https://x.test/risk/handler"} and issue is None
    step, issue = parse_step("进入「未知页面」页面", pages=PAGES, fallback_url="https://x.test/base")
    assert step == {"action": "page", "target": "https://x.test/base"}
    assert issue["code"] == "PAGE_FALLBACK"
    step, issue = parse_step("打开「未知页面」", pages={}, fallback_url="")
    assert step is None and issue["code"] == "UNKNOWN_PAGE"


def test_step_input_select_search_select():
    assert parse_step("在「名称」输入「abc」", pages={}, fallback_url="")[0] == \
        {"action": "fill", "target": "名称", "value": "abc"}
    assert parse_step("在「类型」选择「法务」", pages={}, fallback_url="")[0]["action"] == "select"
    step, _ = parse_step("在「处理员」选择「刘四星」", pages={}, fallback_url="")
    assert step == {"action": "search_select", "target": "处理员", "value": "刘四星"}


def test_step_row_button_is_zero_based():
    step, issue = parse_step("在第 2 行点击「删除」", pages={}, fallback_url="")
    assert step == {"action": "row_button", "row": 1, "target": "删除"} and issue is None
    step, _ = parse_step("在第 3 行勾选", pages={}, fallback_url="")
    assert step == {"action": "check_row", "row": 2}


def test_step_dialog_upload_tabs_basics():
    assert parse_step("在弹框点击「确定」", pages={}, fallback_url="")[0] == \
        {"action": "dialog_click", "target": "确定"}
    assert parse_step("点击「新增」", pages={}, fallback_url="")[0] == \
        {"action": "click", "target": "新增"}
    assert parse_step("上传文件「F01」", pages={}, fallback_url="")[0] == \
        {"action": "upload", "value": "F01"}
    assert parse_step("依次切换到「待测算」「全部」页签", pages={}, fallback_url="")[0] == \
        {"action": "switch_tabs", "targets": ["待测算", "全部"]}
    assert parse_step("刷新列表", pages={}, fallback_url="")[0] == {"action": "reload"}


def test_step_unparsed_is_reported_not_guessed():
    step, issue = parse_step("执行神秘动作", pages={}, fallback_url="")
    assert step is None and issue["code"] == "UNPARSED_STEP"


# ── expectation grammar ─────────────────────────────────────────────
def test_expect_visibility_and_prompts():
    oracle, issue = parse_expect("显示「风险处理员配置」", 1)
    assert oracle["exec"]["kind"] == "visibility" and oracle["exec"]["exact"] is False
    # 静态文案"显示"必须参与门禁（operator 用严格集合内的 equals），
    # 但执行仍按 exact:false 做存在性判定。
    assert oracle["operator"] == "equals" and issue is None
    oracle, _ = parse_expect("提示包含「保存成功」", 2)
    assert oracle["exec"] == {"kind": "text_contains", "selector": "body", "value": "保存成功"}


def test_expect_strict_field_oracles():
    oracle, _ = parse_expect("字段「风险状态」值为「风险关闭」", 1)
    assert oracle["operator"] == "equals" and oracle["exec"]["kind"] == "field_value_equals"
    oracle, _ = parse_expect("字段「处理状态」只读", 2)
    assert oracle["operator"] == "equals" and oracle["exec"]["kind"] == "field_readonly"
    oracle, _ = parse_expect("表格中「集团采购部」行数为 1", 3)
    assert oracle["operator"] == "equals" and oracle["exec"]["kind"] == "table_row_count"
    assert oracle["exec"]["expected"] == 1 and oracle["exec"]["row_text"] == "集团采购部"
    oracle, _ = parse_expect("字段「备注」为空", 4)
    assert oracle["exec"]["expected"] == ""


def test_expect_absence_columns_and_api():
    oracle, _ = parse_expect("不显示「删除」", 1)
    assert oracle["operator"] == "not_equals" and oracle["exec"]["expected"] is False
    oracle, _ = parse_expect("列表列为：组织、处理员、操作", 2)
    assert oracle["exec"] == {"kind": "visible_fields", "fields": ["组织", "处理员", "操作"]}
    oracle, issue = parse_expect("响应包含字段 风险事件等级", 3)
    assert oracle["proof"] == "api" and oracle["exec"]["kind"] == "api_field"
    assert issue["code"] == "ROUTED_API"


def test_expect_unknown_is_reported():
    oracle, issue = parse_expect("页面看起来很顺滑", 1)
    assert oracle is None and issue["code"] == "UNPARSED_EXPECT"


# ── row compilation ─────────────────────────────────────────────────
def test_valid_row_compiles_and_passes_v2_validation():
    result = compile_row(row(), pages=PAGES, page_names={"PG01": "风险处理员配置"})
    assert result.status == "compiled"
    assert validate_v2(result.case) == []
    assert [step["action"] for step in result.case["steps"]] == ["page", "click"]
    assert [oracle["id"] for oracle in result.case["oracles"]] == ["O1", "O2"]


def test_page_is_injected_from_page_id_when_steps_omit_it():
    result = compile_row(row(步骤="1. 点击「查询」"), pages=PAGES,
                         page_names={"PG01": "风险处理员配置"})
    assert result.case["steps"][0] == {"action": "page", "target": "https://x.test/risk/handler"}
    assert any(issue["code"] == "PAGE_INJECTED" for issue in result.issues)


def test_unknown_step_routes_to_review():
    result = compile_row(row(步骤="1. 打开「风险处理员配置」\n2. 神秘操作"), pages=PAGES)
    assert result.status == "needs_review"
    assert "UNPARSED_STEP" in [issue["code"] for issue in result.issues]
    assert result.case["x_compile"]["status"] == "needs_review"


def test_non_ui_row_is_kept_out_of_ui_coverage():
    result = compile_row(row(页面编号="—", 步骤="1. 调用风险增量拉取任务\n2. 核对条数",
                             预期="1. 显示「OK」"), pages=PAGES)
    assert result.status == "non_ui"
    assert result.case["x_compile"]["layer"] == "non_ui"


def test_non_ui_layer_hints_cover_api_db_manual():
    """casebook 实际用 层级=接口/数据库/人工 标注非 UI 行（页面编号—）。"""
    for layer in ("接口", "数据库", "人工"):
        result = compile_row(row(用例编号=f"L-{layer}", 页面编号="—", 层级=layer,
                                 步骤="1. 调用风险增量拉取任务\n2. 核对条数"), pages=PAGES)
        assert result.status == "non_ui", layer


def test_page_without_layer_stays_ui_when_steps_are_ui():
    """页面编号缺失但层级明确为 UI 时不得被误判成非 UI，避免稀释覆盖率。"""
    result = compile_row(row(页面编号="—", 层级="UI",
                             步骤="1. 打开「风险处理员配置」\n2. 点击「查询」"), pages=PAGES)
    assert result.status != "non_ui"
    assert result.case["x_compile"]["layer"] == "ui"


def test_free_text_row_with_ui_actions_is_not_dumped_to_non_ui():
    """自由文本用例表没有页面列：有 UI 动作就按 UI 编译，不能整表判非 UI。"""
    result = compile_row(row(用例编号="TC01", 页面编号="", 层级="",
                             步骤="1. 进入「成本/基线测算」页面\n2. 点击「查询」",
                             预期="1. 显示「待测算」"), pages={}, fallback_url="")
    assert result.status == "needs_review"
    assert "UNKNOWN_PAGE" in [issue["code"] for issue in result.issues]
    assert result.case["x_compile"]["layer"] == "ui"


def test_free_text_row_compiles_with_fallback_base_url():
    result = compile_row(row(用例编号="TC01", 页面编号="", 层级="",
                             步骤="1. 进入「成本/基线测算」页面\n2. 点击「查询」",
                             预期="1. 显示「待测算」"), pages={},
                         fallback_url="https://x.test/cost")
    assert result.status == "compiled"
    assert result.case["steps"][0] == {"action": "page", "target": "https://x.test/cost"}


def test_write_row_carries_risk_and_restore_action():
    result = compile_row(row(写操作级别="写", 恢复动作="删除新增配置"), pages=PAGES)
    assert result.case["write_risk"] == "write"
    assert any(issue["code"] == "WRITE_CASE" and "删除新增配置" in issue["message"]
               for issue in result.issues)


def test_data_reference_is_preserved_not_fatal():
    result = compile_row(row(前置数据="D10", 步骤="1. 打开「风险处理员配置」\n2. 上传文件「F01」"),
                         pages=PAGES)
    assert result.status == "compiled"
    assert set(result.case["x_compile"]["data_refs"]) == {"D10", "F01"}


def test_requirement_column_maps_to_traceability_via_extra_columns():
    """业务列名（需求编号）只在调用方出现，core 通过 extra_columns 映射。"""
    results, _ = compile_rows([row(用例编号="R-1", 需求编号="REQ-9")], pages=PAGES,
                              extra_columns={"需求编号": "requirement_ref"})
    assert results[0].case["traceability"]["requirements"] == ["REQ-9"]


def test_coverage_math_and_report_shape():
    rows = [row(用例编号="A"), row(用例编号="B", 步骤="1. 神秘动作"),
            row(用例编号="C", 页面编号="—", 步骤="1. 调用接口\n2. 核对条数",
                预期="1. 显示「OK」")]
    results, report = compile_rows(rows, pages=PAGES,
                                   page_names={"PG01": "风险处理员配置"})
    assert report["total"] == 3 and report["non_ui"] == 1
    assert report["ui_total"] == 2 and report["compiled"] == 1
    assert report["needs_review"] == 1
    assert report["ui_coverage"] == 0.5
    assert {item["case_id"] for item in report["cases"]} == {"A", "B", "C"}
    assert report["issue_counts"]["UNPARSED_STEP"] == 3


def test_duplicate_case_ids_get_suffixes():
    results, report = compile_rows([row(用例编号="DUP"), row(用例编号="DUP")], pages=PAGES)
    assert [item.case["case_id"] for item in results] == ["DUP", "DUP-2"]


# ── workbook end-to-end ─────────────────────────────────────────────
def _write_book(path: Path, cases, pages):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "页面表"
    sheet.append(["页面编号", "名称", "URL"])
    for item in pages:
        sheet.append([item["页面编号"], item["名称"], item["URL"]])
    case_sheet = workbook.create_sheet("用例")
    headers = ["用例编号", "标题", "需求编号", "优先级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因"]
    case_sheet.append(headers)
    for item in cases:
        case_sheet.append([item.get(header, "") for header in headers])
    workbook.save(path)


def test_compile_workbook_writes_yaml_and_report(tmp_path):
    source = tmp_path / "book.xlsx"
    _write_book(source, [
        row(用例编号="SR-1"),
        row(用例编号="SR-2", 页面编号="PG03", 步骤="1. 打开「风险评估」",
            预期="1. 表格中「国家开发银行」行数为 2"),
        row(用例编号="SR-3", 页面编号="—", 步骤="1. 调用接口"),
    ], [
        {"页面编号": "PG01", "名称": "风险处理员配置", "URL": "https://x.test/risk/handler"},
        {"页面编号": "PG03", "名称": "风险评估", "URL": "https://x.test/risk/handling"},
    ])
    report = compile_workbook(source, out_dir=tmp_path / "out",
                              report_path=tmp_path / "report.json")
    assert report["total"] == 3 and report["compiled"] == 2 and report["non_ui"] == 1
    assert report["ui_coverage"] == 1.0
    files = sorted((tmp_path / "out").glob("*.yaml"))
    assert len(files) == 3
    case = yaml.safe_load(files[0].read_text(encoding="utf-8"))
    assert case["schema_version"] == 2 and case["steps"]
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert saved["written"] and saved["ui_coverage"] == 1.0


def test_page_map_builds_id_and_stripped_aliases():
    mapping = page_map_from_rows([
        {"页面编号": "PG01", "名称": "风险处理员配置", "URL": "https://x.test/h"},
        {"页面编号": "PG02", "名称": "风险评估页签", "URL": "https://x.test/r"},
    ])
    assert mapping["PG01"] == "https://x.test/h"
    assert mapping["风险处理员配置"] == "https://x.test/h"
    assert mapping["风险评估"] == "https://x.test/r"
