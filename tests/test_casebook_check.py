# -*- coding: utf-8 -*-
"""casebook 检查引擎回归：规则确定性 + 回写 + 人工清单比对。"""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosscheck_app.casebook import (  # noqa: E402
    load_casebook, check_casebook, parse_expect, parse_step,
)

CASE_HEADER = ["用例编号", "标题", "需求编号", "优先级", "层级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因", "人工确认",
               "执行结果", "失败归类", "报告链接", "运行编号"]
PAGE_HEADER = ["页面编号", "名称", "URL", "页签", "列名", "按钮", "输入框", "弹框",
               "提示文案", "采集时间", "快照文件"]
DATA_HEADER = ["数据编号", "说明", "单号 / ID", "业务状态", "数据状态", "可写入",
               "恢复方式", "一次性数据", "负责人", "关联用例"]
REQ_HEADER = ["需求编号", "需求点", "类型", "优先级", "来源文档", "原文摘录", "冲突", "暂缓原因"]


def make_book(path, cases, pages=None, datas=None, reqs=None):
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("需求点"); ws.append(REQ_HEADER)
    for r in reqs or [["R-01", "列表展示", "流程", "P0", "PRD", "", "无", ""]]:
        ws.append(r)
    ws = wb.create_sheet("页面表"); ws.append(PAGE_HEADER)
    for r in pages or [["PG01?tab=waiting", "列表", "/list?tab=waiting", "", "A、B", "查询", "", "", "", "2026-12-07 10:00", ""]]:
        ws.append(r)
    ws = wb.create_sheet("数据表"); ws.append(DATA_HEADER)
    for r in datas or [["D01", "可用单", "CREQ1", "待测算", "可用", "是", "", "否", "", ""]]:
        ws.append(r)
    ws = wb.create_sheet("用例"); ws.append(CASE_HEADER)
    for c in cases:
        ws.append(c)
    ws = wb.create_sheet("检查结果"); ws.append(["用例编号", "位置", "错误码", "级别", "问题", "修改建议"])
    ws = wb.create_sheet("词表"); ws.append(["类别", "值", "说明", "能力状态"])
    wb.save(path)
    return path


def case(cid, steps, expects, page="PG01?tab=waiting", layer="UI", data="无",
         title="用例", write="只读", recovery="—", req="R-01", priority="P0"):
    return [cid, title, req, priority, layer, page, data, write, recovery, steps, expects,
            None, None, "否", None, None, None, None]


def page_model(pages=None):
    return {"generated_at": "2026-12-07 10:30", "pages": pages or {
        "PG01?tab=waiting": {
            "url": "https://migou.test.mioffice.cn/list?tab=waiting",
            "headers": ["A", "B"], "buttons": ["查询"], "body_text": "列表 A B 共 2 条",
        },
    }}


def run(tmp_path, cases, model=None, **kw):
    book = make_book(tmp_path / "cb.xlsx", cases, **kw)
    cb = load_casebook(str(book))
    return book, cb, check_casebook(cb, model if model is not None else page_model())


# ---------------------------------------------------------------- 句式

def test_parse_step_and_expect():
    assert parse_step("打开「PG01?tab=waiting」")["kind"] == "open"
    assert parse_step("在第 1 行菜单选择「转办」")["kind"] == "row_menu"
    assert parse_step("勾选第 2 行")["kind"] == "check_row"
    assert parse_step("执行脚本「写入草稿」")["cap"] == "new_hard"
    assert parse_step("随便点一下") is None
    assert parse_expect("列表列为：A、B、C")["kind"] == "visible_fields"
    assert parse_expect("共 0 条")["args"]["n"] == "0"
    assert parse_expect("第 1 行未勾选")["cap"] == "new_hard"
    assert parse_expect("下载文件名为「x.xlsx」")["cap"] == "new_hard"
    assert parse_expect("提示包含「成功」和「失败」")["kind"] == "text_contains"
    assert parse_expect("样式「锁定列」为「position: sticky」")["cap"] == "new_hard"


# ---------------------------------------------------------------- F / P / D / C 规则

def test_clean_case_is_executable(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、B")])
    assert rep.rows[0].status == "可执行"
    assert rep.gate()["pass"] is True


def test_missing_column_is_p01(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、C")])
    r = rep.rows[0]
    assert r.status == "需求待确认"
    assert r.p01_hits == ["C"]


def test_count_zero_literal_is_p01(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」", "共 0 条")])
    assert rep.rows[0].status == "需求待确认"
    assert rep.rows[0].p01_hits == ["共 0 条"]


def test_permission_case_not_p01(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」", "显示「编辑」", title="操作按钮权限展示")])
    assert rep.rows[0].status == "可执行"


def test_missing_data_is_d02(tmp_path):
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、B", data="D02")],
        datas=[["D01", "可用单", "", "", "可用", "是", "", "否", "", ""],
               ["D02", "缺失单", "", "", "缺", "是", "", "否", "", ""]],
    )
    r = rep.rows[0]
    assert r.status == "数据问题"
    assert [i.code for i in r.issues] == ["D02"]
    assert rep.summary()["counts"]["data_problem_cases"] == 1


def test_missing_step_target_is_tool_gap(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」\n点击「暂存」", "提示「x」")])
    r = rep.rows[0]
    assert r.status == "缺工具能力"
    assert "暂存" in r.status_reason


def test_hard_capability_beats_data(tmp_path):
    """行内菜单缺失是结构性缺口：补数据也无法执行（TC41/TC47 口径）。"""
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」\n在第 1 行菜单选择「转办」", "提示「x」", data="D02")],
        datas=[["D02", "缺失单", "", "", "缺", "是", "", "否", "", ""]],
    )
    assert rep.rows[0].status == "缺工具能力"


def test_data_beats_missing_field(tmp_path):
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」\n在「标段」输入「x」", "提示「x」", data="D02")],
        datas=[["D02", "缺失单", "", "", "缺", "是", "", "否", "", ""]],
    )
    assert rep.rows[0].status == "数据问题"


def test_script_step_is_env(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」\n执行脚本「写入草稿」", "显示「名称」")])
    assert rep.rows[0].status == "需环境配合"


def test_non_ui_layer(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "调用 GET /x", "接口返回「true」", layer="接口")])
    assert rep.rows[0].status == "非 UI"


def test_multiselect_unsupported(tmp_path):
    model = {"pages": {"PG01?tab=waiting": {
        "url": "https://migou.test.mioffice.cn/list?tab=waiting",
        "headers": ["A", "B"], "buttons": ["查询"], "body_text": "A B",
        "selects": [{"label": "状态", "control": "hi-v5-picker hi-v5-check-select", "multi": True}],
    }}}
    book = make_book(tmp_path / "cb.xlsx", [case("TC01", "打开「PG01?tab=waiting」\n在「状态」选择「待测算」", "共 1 条")])
    rep = check_casebook(load_casebook(str(book)), model)
    assert rep.rows[0].status == "缺工具能力"
    assert "多选" in rep.rows[0].status_reason


def test_missing_page_is_p02(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG99」", "列表列为：A、B", page="PG99")])
    assert rep.rows[0].status == "待修改"
    assert "P02" in {i.code for i in rep.rows[0].issues}


def test_missing_required_is_f01(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」", "")])
    assert rep.rows[0].status == "待修改"
    assert "F01" in {i.code for i in rep.rows[0].issues}


def test_vague_wording_is_f04(tmp_path):
    _, _, rep = run(tmp_path, [case("TC01", "打开「PG01?tab=waiting」", "显示「A」正常")])
    assert rep.rows[0].status == "待修改"
    assert "F04" in {i.code for i in rep.rows[0].issues}


def test_stale_page_is_p03_warning_only(tmp_path):
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、B")],
        pages=[["PG01?tab=waiting", "列表", "/list?tab=waiting", "", "A、B", "查询", "", "", "", "2020-01-01 10:00", ""]],
        model={"pages": {}},
    )
    codes = {i.code for i in rep.rows[0].issues}
    assert "P03" in codes
    assert rep.gate()["errors"] == 0


# ---------------------------------------------------------------- 覆盖与门禁

def test_p0_coverage_blocks_gate(tmp_path):
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、B", req="R-01")],
        reqs=[["R-01", "列表", "流程", "P0", "PRD", "", "无", ""],
              ["R-02", "详情", "流程", "P0", "PRD", "", "无", ""]],
    )
    gate = rep.gate()
    assert gate["p0_coverage"] < 1.0
    assert gate["pass"] is False


def test_conflict_blocks_gate(tmp_path):
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、B")],
        reqs=[["R-01", "列表", "流程", "P0", "PRD", "", "冲突", ""]],
    )
    assert rep.gate()["conflicts_open"] == 1
    assert rep.gate()["pass"] is False
    assert rep.rows[0].status == "需求待确认"


# ---------------------------------------------------------------- 回写与比对

def test_write_back(tmp_path):
    book, cb, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、C")],
    )
    out = tmp_path / "out.xlsx"
    cb.write_back(rep, str(out))
    wb = load_workbook(str(out))
    ws = wb["用例"]
    assert ws.cell(row=2, column=12).value == "需求待确认"
    assert "P01" in ws.cell(row=2, column=13).value
    ws2 = wb["检查结果"]
    assert ws2.max_row >= 2
    assert ws2.cell(row=2, column=3).value == "P01"


def test_compare_with_manual(tmp_path):
    book = make_book(tmp_path / "cb.xlsx", [
        case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、C"),
        case("TC02", "打开「PG01?tab=waiting」", "列表列为：A、B"),
    ])
    rep = check_casebook(load_casebook(str(book)), page_model(), classified=[
        {"用例": "TC01", "分类": "工具能力缺口"},
        {"用例": "TC02", "分类": "已执行(UI)"},
    ])
    cmp = rep.comparison
    assert cmp["diff_count"] == 1
    assert cmp["diffs"][0]["用例"] == "TC01"
    assert cmp["passed"] is True


def test_summary_counts_use_final_status(tmp_path):
    """验收口径按“最终状态”计用例数：TC34A/B/C 聚合为 1 个，D02 行数单独保留。"""
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」", "列表列为：A、B", data="D02"),
         case("TC34A", "打开「PG01?tab=waiting」", "列表列为：A、B", data="D02"),
         case("TC34B", "打开「PG01?tab=waiting」", "列表列为：A、B", data="D02")],
        datas=[["D02", "缺失单", "", "", "缺", "是", "", "否", "", ""]],
    )
    counts = rep.summary()["counts"]
    assert counts["data_problem_cases"] == 2
    assert counts["data_problem_rows"] == 3
    assert counts["data_problem_hit_cases"] == 3


def test_summary_tool_gap_counts_by_status(tmp_path):
    """缺工具能力即使没有 C01 错误码也必须计入工具缺口。"""
    _, _, rep = run(
        tmp_path,
        [case("TC01", "打开「PG01?tab=waiting」\n在第 1 行菜单选择「转办」", "提示「x」")],
    )
    counts = rep.summary()["counts"]
    assert counts["tool_gap_cases"] == 1
    assert counts["c01_hit_cases"] == 0
