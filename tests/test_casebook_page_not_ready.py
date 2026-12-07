# -*- coding: utf-8 -*-
"""第 6 步：页面未采集时检查器应给出「页面未就绪」，而不是把目标缺失误判为能力缺口。"""
import sys
from pathlib import Path

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosscheck_app.casebook import check_casebook, load_casebook  # noqa: E402

PAGE_HEADER = ["页面编号", "名称", "URL", "页签", "列名", "按钮", "输入框", "弹框",
               "提示文案", "采集时间", "快照文件"]
DATA_HEADER = ["数据编号", "说明", "单号 / ID", "业务状态", "数据状态", "可写入",
               "恢复方式", "一次性数据", "负责人", "关联用例"]
REQ_HEADER = ["需求编号", "需求点", "类型", "优先级", "来源文档", "原文摘录", "冲突", "暂缓原因"]
CASE_HEADER = ["用例编号", "标题", "需求编号", "优先级", "层级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因", "人工确认",
               "执行结果", "失败归类", "报告链接", "运行编号"]


def _book(path, pages, cases):
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("需求点"); ws.append(REQ_HEADER)
    ws.append(["R-01", "列表展示", "流程", "P0", "PRD", "", "无", ""])
    ws = wb.create_sheet("页面表"); ws.append(PAGE_HEADER)
    for p in pages:
        ws.append(p)
    ws = wb.create_sheet("数据表"); ws.append(DATA_HEADER)
    ws.append(["D01", "供应商", "—", "—", "可用", "否", "—", "否", "QA", ""])
    ws = wb.create_sheet("用例"); ws.append(CASE_HEADER)
    for c in cases:
        ws.append(c)
    ws = wb.create_sheet("检查结果"); ws.append(["用例编号", "位置", "错误码", "级别", "问题", "修改建议"])
    ws = wb.create_sheet("词表"); ws.append(["类别", "值", "说明", "能力状态"])
    wb.save(path)


def _case(cid, page, layer="UI", steps="打开「PAGE」", expects="显示「风险处理员配置」"):
    return [cid, f"用例{cid}", "R-01", "P0", layer, page, "无", "只读", "—",
            steps.replace("PAGE", page).replace("\n", "\n"), expects, "", "", "", "", "", "", ""]


def test_uncollected_page_yields_page_not_ready(tmp_path):
    path = tmp_path / "cb.xlsx"
    _book(path,
          [["PG01", "风险处理员配置", "待采集", "", "", "", "", "", "", "", ""]],
          [_case("SR-001", "PG01",
                 steps="打开「PG01」\n点击「新增」\n在「组织名称」输入「集团采购部」")])
    report = check_casebook(load_casebook(str(path)))
    row = report.rows[0]
    assert row.status == "页面未就绪"
    codes = [i.code for i in row.issues]
    assert "P04" in codes
    assert "P01" not in codes and "C01" not in codes
    assert "尚未采集" in row.status_reason
    assert report.gate()["page_not_ready"] == 1
    assert report.gate()["pass"] is False


def test_collected_page_keeps_normal_checks(tmp_path):
    path = tmp_path / "cb.xlsx"
    _book(path,
          [["PG01", "列表页", "https://example.invalid/list", "", "名称", "查询、新增", "", "", "", "2026-12-08 10:00", ""]],
          [_case("SR-001", "PG01")])
    report = check_casebook(load_casebook(str(path)))
    row = report.rows[0]
    codes = [i.code for i in row.issues]
    assert "P04" not in codes
    assert row.status != "页面未就绪"


def test_non_ui_row_not_affected(tmp_path):
    path = tmp_path / "cb.xlsx"
    _book(path, [["PG01", "列表页", "待采集", "", "", "", "", "", "", "", ""]],
          [_case("SR-001", "—", layer="接口", steps="查看实现", expects="响应包含字段 id")])
    report = check_casebook(load_casebook(str(path)))
    assert report.rows[0].status == "非 UI"
