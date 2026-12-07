# -*- coding: utf-8 -*-
"""第 5 步：执行结果与检查结果回写回归（幂等、归因、数据表关联、一致性）。"""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosscheck_app.casebook_writeback import (  # noqa: E402
    WritebackError, writeback_casebook,
)

CASE_HEADER = ["用例编号", "标题", "需求编号", "优先级", "层级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因", "人工确认",
               "执行结果", "失败归类", "报告链接", "运行编号"]
PAGE_HEADER = ["页面编号", "名称", "URL", "页签", "列名", "按钮", "输入框", "弹框",
               "提示文案", "采集时间", "快照文件"]
DATA_HEADER = ["数据编号", "说明", "单号 / ID", "业务状态", "数据状态", "可写入",
               "恢复方式", "一次性数据", "负责人", "关联用例"]
REQ_HEADER = ["需求编号", "需求点", "类型", "优先级", "来源文档", "原文摘录", "冲突", "暂缓原因"]

CASES = [
    ["TC01", "页签切换", "R-001", "P0", "UI", "PG01", "无", "只读", "—",
     "1. 打开「PG01」", "1. 显示「名称」", "可执行", "", "", None, None, None, None],
    ["TC18", "必填校验", "R-018", "P0", "UI", "PG02", "D01", "写", "名称改回「111」",
     "1. 打开「PG02」", "1. 提示「请输入名称」", "可执行", "", "", None, None, None, None],
    ["TC13", "多模板页签", "R-013", "P0", "UI", "PG02", "D05", "只读", "—",
     "1. 打开「PG02」", "1. 显示「页签」", "数据问题", "D02 前置数据 D05 状态为「缺」",
     "", None, None, None, None],
]
DATAS = [
    ["D01", "手工单", "471", "待测算", "可用", "是", "名称改回「111」", "否", "QA", ""],
    ["D05", "多模板单", "—", "—", "缺", "是", "—", "否", "需求侧", ""],
]


def make_book(path, cases=None):
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("需求点"); ws.append(REQ_HEADER)
    for r in [["R-001", "x", "流程", "P0", "src", "", "无", ""],
              ["R-018", "x", "流程", "P0", "src", "", "无", ""],
              ["R-013", "x", "流程", "P0", "src", "", "无", ""]]:
        ws.append(r)
    ws = wb.create_sheet("页面表"); ws.append(PAGE_HEADER)
    ws.append(["PG01", "列表", "/list", "", "名称", "查询", "", "", "", "2026-12-08 10:00", ""])
    ws.append(["PG02", "编辑", "/edit", "", "名称", "保存", "名称", "", "", "2026-12-08 10:00", ""])
    ws = wb.create_sheet("数据表"); ws.append(DATA_HEADER)
    for r in DATAS:
        ws.append(r)
    ws = wb.create_sheet("用例"); ws.append(CASE_HEADER)
    for c in cases if cases is not None else CASES:
        ws.append(c)
    ws = wb.create_sheet("检查结果"); ws.append(["用例编号", "位置", "错误码", "级别", "问题", "修改建议"])
    ws = wb.create_sheet("词表"); ws.append(["类别", "值", "说明", "能力状态"])
    wb.save(path)
    return path


def check_summary(rows=None):
    return {
        "totals": {"rows": 3, "cases": 3, "issues": 1, "hard_errors": 0},
        "by_status": {"可执行": 2, "数据问题": 1},
        "issues_by_code": {"D02": 1},
        "p01_drift": [],
        "d02_data_problems": [{"用例编号": "TC13", "位置": "前置数据", "错误码": "D02",
                               "级别": "数据问题", "问题": "前置数据 D05 状态为「缺」"}],
        "c01_tool_gaps": [], "c02_non_ui": [], "c03_env": [],
        "gate": {"errors": 0, "pass": True},
        "rows": rows or [
            {"用例编号": "TC01", "状态": "可执行", "状态原因": "通过静态检查，转执行器", "issues": []},
            {"用例编号": "TC18", "状态": "可执行", "状态原因": "通过静态检查，转执行器", "issues": []},
            {"用例编号": "TC13", "状态": "数据问题", "状态原因": "D02 前置数据 D05 状态为「缺」",
             "issues": [{"用例编号": "TC13", "位置": "前置数据", "错误码": "D02", "级别": "数据问题",
                         "问题": "前置数据 D05 状态为「缺」", "建议": "补数"}]},
        ],
    }


def run_summary(run_id, cases, status="PASSED"):
    return {
        "run_id": run_id, "status": status,
        "cases": [{"case_id": cid, "verdict": verdict, "status": "PASSED" if verdict == "PASS" else "FAILED",
                   "reason": reason, "report_dir": str(Path(run_id) / "cases" / cid)} for cid, verdict, reason in cases],
    }


def write(tmp_path, runs, attribution=None, book=None):
    book = book or make_book(tmp_path / "cb.xlsx")
    out = tmp_path / "wb.xlsx"
    res = writeback_casebook(str(book), str(out), check_summary=check_summary(),
                             runs=runs, attribution=attribution)
    return res, out


def rows_of(out):
    wb = load_workbook(out)
    ws = wb["用例"]
    header = [c.value for c in ws[1]]
    return {r[0]: dict(zip(header, r)) for r in ws.iter_rows(min_row=2, values_only=True) if r[0]}


def test_status_and_reason_from_check(tmp_path):
    res, out = write(tmp_path, [])
    rows = rows_of(out)
    assert rows["TC01"]["状态"] == "可执行"
    assert rows["TC13"]["状态"] == "数据问题"
    assert "D05" in rows["TC13"]["状态原因"]


def test_pass_aggregation(tmp_path):
    runs = [run_summary("r1", [("V2-TC01", "PASS", ""), ("V2-TC18-1", "PASS", ""), ("V2-TC18-2", "PASS", "")])]
    res, out = write(tmp_path, runs)
    rows = rows_of(out)
    assert rows["TC01"]["执行结果"] == "通过"
    assert rows["TC18"]["执行结果"] == "通过"
    assert rows["TC18"]["运行编号"] == "r1"
    assert rows["TC18"]["失败归类"] in (None, "")


def test_failed_aggregation_and_requirement_change(tmp_path):
    runs = [run_summary("r1", [("V2-TC01", "PASS", ""),
                               ("V2-TC18-1", "PASS", ""), ("V2-TC18-3", "FAIL", "提示文案不一致")])]
    res, out = write(tmp_path, runs, attribution={"TC18": "需求变化"})
    rows = rows_of(out)
    assert rows["TC18"]["执行结果"] == "失败"
    assert rows["TC18"]["失败归类"] == "需求变化"
    assert "r1" in rows["TC18"]["报告链接"] or rows["TC18"]["运行编号"] == "r1"


def test_classification_data_problem(tmp_path):
    runs = [run_summary("r1", [("V2-TC13", "FAIL", "前置数据缺失")])]
    res, out = write(tmp_path, runs)
    assert rows_of(out)["TC13"]["失败归类"] == "数据问题"


def test_classification_environment(tmp_path):
    cases = [c[:] for c in CASES]
    cases[0][11] = "需环境配合"; cases[0][12] = "依赖 BPM 回调"
    runs = [run_summary("r1", [("V2-TC01", "FAIL", "登录失效 401")])]
    book = make_book(tmp_path / "cb.xlsx", cases)
    res, out = write(tmp_path, runs, book=book)
    assert rows_of(out)["TC01"]["失败归类"] == "环境问题"


def test_classification_tool_defect_for_tool_gap(tmp_path):
    cases = [c[:] for c in CASES]
    cases[0][11] = "缺工具能力"; cases[0][12] = "断言需新增：下载文件名"
    runs = [run_summary("r1", [("V2-TC01", "FAIL", "断言不支持")])]
    book = make_book(tmp_path / "cb.xlsx", cases)
    res, out = write(tmp_path, runs, book=book)
    assert rows_of(out)["TC01"]["失败归类"] == "工具缺陷"


def test_classification_product_bug_default(tmp_path):
    runs = [run_summary("r1", [("V2-TC01", "FAIL", "显示文案不一致")], status="FAILED")]
    res, out = write(tmp_path, runs)
    assert rows_of(out)["TC01"]["失败归类"] == "产品 Bug"


def test_blocked_when_not_run(tmp_path):
    res, out = write(tmp_path, [])
    rows = rows_of(out)
    assert rows["TC01"]["执行结果"] == "阻塞"
    assert "未执行" in (rows["TC01"]["失败归类"] or "") or "未执行" in (rows["TC01"]["报告链接"] or "")


def test_report_links_and_run_ids(tmp_path):
    runs = [run_summary("r1", [("V2-TC01", "PASS", "")]),
            run_summary("r2", [("V2-TC18-1", "PASS", "")])]
    res, out = write(tmp_path, runs)
    rows = rows_of(out)
    assert rows["TC18"]["运行编号"] == "r2"
    assert rows["TC18"]["报告链接"]


def test_data_table_related_cases(tmp_path):
    res, out = write(tmp_path, [])
    wb = load_workbook(out)
    ws = wb["数据表"]
    header = [c.value for c in ws[1]]
    rows = {r[0]: dict(zip(header, r)) for r in ws.iter_rows(min_row=2, values_only=True) if r[0]}
    assert "TC18" in (rows["D01"]["关联用例"] or "")
    assert "TC13" in (rows["D05"]["关联用例"] or "")


def test_check_results_sheet_filled(tmp_path):
    res, out = write(tmp_path, [])
    ws = load_workbook(out)["检查结果"]
    rows = [r for r in ws.iter_rows(min_row=2, values_only=True) if any(r)]
    assert any(r[2] == "D02" for r in rows)


def test_idempotent(tmp_path):
    res, out = write(tmp_path, [run_summary("r1", [("V2-TC01", "PASS", "")])])
    first = load_workbook(out)["用例"]
    before = [list(r) for r in first.iter_rows(values_only=True)]
    res2 = writeback_casebook(str(out), str(out), check_summary=check_summary(),
                              runs=[run_summary("r1", [("V2-TC01", "PASS", "")])])
    after = [list(r) for r in load_workbook(out)["用例"].iter_rows(values_only=True)]
    assert before == after


def test_manual_columns_untouched(tmp_path):
    cases = [c[:] for c in CASES]
    cases[0][13] = "是"
    book = make_book(tmp_path / "cb.xlsx", cases)
    res, out = write(tmp_path, [], book=book)
    assert rows_of(out)["TC01"]["人工确认"] == "是"


def test_consistency_true(tmp_path):
    runs = [run_summary("r1", [("V2-TC01", "PASS", ""), ("V2-TC18-1", "PASS", "")])]
    res, out = write(tmp_path, runs)
    assert res.consistency["consistent"] is True
    assert res.summary["status_counts"] == {"可执行": 2, "数据问题": 1}


def test_no_secrets_in_summary(tmp_path):
    runs = [run_summary("r1", [("V2-TC01", "PASS", "")])]
    res, out = write(tmp_path, runs)
    text = json.dumps(res.summary, ensure_ascii=False).lower()
    for bad in ["password", "cookie", "token", "secret"]:
        assert bad not in text


def test_missing_check_summary_raises(tmp_path):
    book = make_book(tmp_path / "cb.xlsx")
    with pytest.raises(WritebackError):
        writeback_casebook(str(book), str(tmp_path / "out.xlsx"), check_summary=None, runs=[])
