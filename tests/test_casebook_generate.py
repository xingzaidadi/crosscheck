# -*- coding: utf-8 -*-
"""第 5 步：用例生成 Agent + 自修复闭环回归。"""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosscheck_app.casebook import load_casebook  # noqa: E402
from crosscheck_app.casebook_generate import (  # noqa: E402
    GenerateError, GenerateOptions, generate_casebook,
)

CASE_HEADER = ["用例编号", "标题", "需求编号", "优先级", "层级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因", "人工确认",
               "执行结果", "失败归类", "报告链接", "运行编号"]
PAGE_HEADER = ["页面编号", "名称", "URL", "页签", "列名", "按钮", "输入框", "弹框",
               "提示文案", "采集时间", "快照文件"]
DATA_HEADER = ["数据编号", "说明", "单号 / ID", "业务状态", "数据状态", "可写入",
               "恢复方式", "一次性数据", "负责人", "关联用例"]
REQ_HEADER = ["需求编号", "需求点", "类型", "优先级", "来源文档", "原文摘录", "冲突", "暂缓原因"]

PAGES = [
    ["PG01?tab=waiting", "列表-待测算", "/purchase/cost/baseline?tab=waiting",
     "待测算、已完成", "成本测算编号、名称、状态", "查询、新建、查看、编辑", "", "", "", "2026-12-07 10:00", ""],
    ["PG01?tab=manual", "列表-手工测算", "/purchase/cost/baseline?tab=manual",
     "待测算、已完成", "成本测算编号、名称、状态", "新建、查看、编辑", "", "", "", "2026-12-07 10:00", ""],
    ["PG02?id=471", "手工测算编辑页", "/purchase/cost/baseline/edit?id=471",
     "", "名称、采购品类", "保存、提交、添加行、返回", "名称（请输入）,品类经理（请输入）", "", "", "2026-12-07 10:00", ""],
]
DATAS = [
    ["D01", "手工测算单(可写)", "CREQ2026112600001 / 471", "待测算", "可用", "是",
     "名称改回「111」", "否", "QA", ""],
    ["D02", "需求触发单", "CREQ2026112400010 / 447", "待测算", "可用", "否", "—", "否", "QA", ""],
    ["D12", "可废弃一次性单", "—", "—", "缺", "是", "—", "是", "QA", ""],
]


def make_book(path):
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("需求点"); ws.append(REQ_HEADER)
    ws = wb.create_sheet("页面表"); ws.append(PAGE_HEADER)
    for r in PAGES:
        ws.append(r)
    ws = wb.create_sheet("数据表"); ws.append(DATA_HEADER)
    for r in DATAS:
        ws.append(r)
    ws = wb.create_sheet("用例"); ws.append(CASE_HEADER)
    ws = wb.create_sheet("检查结果"); ws.append(["用例编号", "位置", "错误码", "级别", "问题", "修改建议"])
    ws = wb.create_sheet("词表"); ws.append(["类别", "值", "说明", "能力状态"])
    for v in ["P0", "P1", "P2"]:
        ws.append(["优先级", v, "", ""])
    for v in ["UI", "接口", "数据库", "人工"]:
        ws.append(["层级", v, "", ""])
    for v in ["只读", "写", "删除"]:
        ws.append(["写操作级别", v, "", ""])
    wb.save(path)
    return path


def req(case_id="TC18", text="手工测算编辑页-申请信息必填校验：1. 提示「请输入名称」",
        tag="手工测算", steps="1. 点击「提交」", expected="1. 提示「请输入名称」", priority="P0"):
    return {
        "req_id": "R-001", "text": text, "type": "流程", "priority": priority,
        "source": f"原始用例 {case_id}", "excerpt": expected, "conflict": "无",
        "defer": "", "case_id": case_id, "module": "/全球易购/成本测算·基线测算/手工测算",
        "tag": tag, "source_steps": steps, "source_preconditions": "1. 已登录",
    }


def gen(tmp_path, requirements, draft=None, repairs=None, max_rounds=3):
    book = make_book(tmp_path / "cb.xlsx")
    out = tmp_path / "generated.xlsx"
    opts = GenerateOptions(out_path=str(out), max_rounds=max_rounds, draft=draft, repairs=repairs)
    return generate_casebook(str(book), requirements, page_model=None, options=opts)


def rows_of(path):
    wb = load_workbook(path)
    ws = wb["用例"]
    header = [c.value for c in ws[1]]
    return [dict(zip(header, r)) for r in ws.iter_rows(min_row=2, values_only=True) if r[0]]


def test_default_plan_for_manual_case(tmp_path):
    res = gen(tmp_path, [req()], draft={"TC18": {"steps": ["打开「PG02?id=471」", "点击「提交」"],
                                                 "expects": ["提示「请输入名称」"]}})
    row = rows_of(res.workbook_path)[0]
    assert row["层级"] == "UI"
    assert row["页面编号"] == "PG02?id=471"
    assert row["前置数据"] == "D01"
    assert row["写操作级别"] == "写"
    assert row["恢复动作"] == "名称改回「111」"
    assert row["步骤"] == "1. 打开「PG02?id=471」\n2. 点击「提交」"
    assert row["预期"] == "1. 提示「请输入名称」"


def test_default_plan_for_list_case(tmp_path):
    res = gen(tmp_path, [req(case_id="TC01", tag="列表页", steps="1. 切换页签", expected="1. 显示「名称」")],
              draft={"TC01": {"steps": ["打开「PG01?tab=waiting」", "切换页签「已完成」"],
                              "expects": ["URL 包含「tab=completed」"]}})
    row = rows_of(res.workbook_path)[0]
    assert row["页面编号"] == "PG01?tab=waiting"
    assert row["前置数据"] == "无"
    assert row["写操作级别"] == "只读"


def test_interface_layer_case(tmp_path):
    res = gen(tmp_path, [req(case_id="TC56", tag="接口验证", steps="1. 调用 GET /x",
                             expected="1. 返回结构") ],
              draft={"TC56": {"steps": ["调用 GET /sourcing/api/cost-estimation/471"],
                              "expects": ["响应包含字段 id"]}})
    row = rows_of(res.workbook_path)[0]
    assert row["层级"] == "接口"
    assert row["页面编号"] in {"—", ""}
    assert row["状态"] == "非 UI"


def test_unmapped_step_triggers_f03_then_auto_repair(tmp_path):
    res = gen(tmp_path, [req(case_id="TC07", tag="边界条件", steps="1. 查看表格列字段",
                             expected="1. 显示「名称」")],
              draft={"TC07": {"steps": ["打开「PG01?tab=waiting」", "查看表格列字段"],
                              "expects": ["显示「名称」"]}})
    assert res.rounds[0]["hard_errors"] >= 1
    assert res.rounds[-1]["hard_errors"] == 0
    assert any("查看表格列字段" in q for q in res.open_questions)
    row = rows_of(res.workbook_path)[0]
    assert "查看表格列字段" not in row["步骤"]
    assert row["步骤"].startswith("1. 打开「PG01?tab=waiting」")


def test_banned_word_removed_and_reported(tmp_path):
    res = gen(tmp_path, [req(case_id="TC01", tag="列表页", steps="1. 切换页签",
                             expected="1. 正确展示")],
              draft={"TC01": {"steps": ["打开「PG01?tab=waiting」"],
                              "expects": ["正确展示"]}})
    assert any("正确展示" in q for q in res.open_questions)
    assert "正确展示" not in rows_of(res.workbook_path)[0]["预期"]


def test_write_recovery_filled_from_data_table(tmp_path):
    res = gen(tmp_path, [req()], draft={"TC18": {"steps": ["打开「PG02?id=471」", "点击「提交」"],
                                                 "expects": ["提示「请输入名称」"], "recovery": ""}})
    assert rows_of(res.workbook_path)[0]["恢复动作"] == "名称改回「111」"
    assert res.rounds[-1]["hard_errors"] == 0


def test_delete_with_non_one_off_data_is_rejected(tmp_path):
    res = gen(tmp_path, [req(case_id="TC50", tag="删除", steps="1. 点击「删除」",
                             expected="1. 提示「删除成功」")],
              draft={"TC50": {"data": "D02", "write": "删除", "recovery": "删除后不可恢复",
                              "steps": ["打开「PG01?tab=waiting」", "点击「删除」"],
                              "expects": ["提示「删除成功」"]}})
    row = rows_of(res.workbook_path)[0]
    assert row["写操作级别"] == "删除"
    assert row["状态"] == "待修改"
    assert any(i["code"] == "D03" for i in res.summary["issues"])


def test_delete_with_one_off_data_is_allowed(tmp_path):
    res = gen(tmp_path, [req(case_id="TC50", tag="删除", steps="1. 点击「删除」",
                             expected="1. 提示「删除成功」")],
              draft={"TC50": {"data": "D12", "write": "删除", "recovery": "一次性数据，不恢复",
                              "steps": ["打开「PG01?tab=waiting」", "点击「删除」"],
                              "expects": ["提示「删除成功」"]}})
    assert not any(i["code"] == "D03" for i in res.summary["issues"])


def test_rows_written_and_manual_columns_empty(tmp_path):
    res = gen(tmp_path, [req()], draft={"TC18": {"steps": ["打开「PG02?id=471」", "点击「提交」"],
                                                 "expects": ["提示「请输入名称」"]}})
    row = rows_of(res.workbook_path)[0]
    assert row["用例编号"] == "TC18"
    assert row["需求编号"] == "R-001"
    assert row["标题"]
    assert row["人工确认"] in (None, "")
    assert row["执行结果"] in (None, "")


def test_generated_book_is_loadable_and_checked(tmp_path):
    res = gen(tmp_path, [req()], draft={"TC18": {"steps": ["打开「PG02?id=471」", "点击「提交」"],
                                                 "expects": ["提示「请输入名称」"]}})
    cb = load_casebook(res.workbook_path)
    assert len(cb.rows) == 1
    assert res.summary["totals"]["rows"] == 1


def test_repairs_are_applied_and_rounds_recorded(tmp_path):
    res = gen(tmp_path, [req()],
              draft={"TC18": {"steps": ["打开「PG02?id=471」", "查看表格列字段"],
                              "expects": ["显示「名称」"]}},
              repairs={"TC18": {"steps": ["打开「PG02?id=471」", "点击「提交」"],
                                "expects": ["提示「请输入名称」"]}})
    assert len(res.rounds) >= 2
    assert res.rounds[0]["hard_errors"] >= 1
    assert res.rounds[-1]["hard_errors"] == 0
    assert rows_of(res.workbook_path)[0]["步骤"].endswith("点击「提交」")


def test_max_rounds_stops(tmp_path):
    res = gen(tmp_path, [req()],
              draft={"TC18": {"steps": ["打开「PG02?id=471」", "查看表格列字段"],
                              "expects": ["显示「名称」"]}},
              max_rounds=1)
    assert len(res.rounds) == 1
    assert res.rounds[-1]["hard_errors"] >= 1


def test_pass_rate_and_report(tmp_path):
    res = gen(tmp_path, [req()], draft={"TC18": {"steps": ["打开「PG02?id=471」", "点击「提交」"],
                                                 "expects": ["提示「请输入名称」"]}})
    rep = tmp_path / "gen.json"
    res.write_report(rep)
    data = json.loads(Path(rep).read_text(encoding="utf-8"))
    assert data["rules_version"].startswith("casebook-generate/")
    assert data["summary"]["rows"] == 1
    assert data["summary"]["pass_rate"] == 1.0
    assert data["rounds"][0]["round"] == 1


def test_deterministic_rows(tmp_path):
    r = [req(case_id="TC01", tag="列表页", steps="1. 切换页签", expected="1. 显示「名称」")]
    d = {"TC01": {"steps": ["打开「PG01?tab=waiting」"], "expects": ["显示「名称」"]}}
    a = gen(tmp_path, r, draft=d)
    b = gen(tmp_path, r, draft=d)
    assert rows_of(a.workbook_path) == rows_of(b.workbook_path)


def test_missing_requirements_raises(tmp_path):
    with pytest.raises(GenerateError):
        gen(tmp_path, [])


# ------------------------------------------------- PRD 接入：页面/数据不再被启发式覆盖

def prd_req(case_id="DM-001", text="审批中的成本测算单可查看", page="PG02?id=471", **kw):
    item = {
        "req_id": "R-DM-001", "text": text, "type": "流程", "priority": "P1",
        "source": "PRD · 需求管理", "excerpt": "审批中的成本测算单",
        "conflict": "无", "defer": "", "case_id": case_id,
        "module": "", "tag": "", "source_steps": "", "source_preconditions": "",
        "page": page,
    }
    item.update(kw)
    return item


def test_explicit_page_on_requirement_wins_over_tag_heuristics(tmp_path):
    # tag=列表页 时旧逻辑固定推断到 PG01?tab=waiting；需求点显式带 page 必须优先
    res = gen(tmp_path, [prd_req(case_id="DM-010", tag="列表页")],
              draft={"DM-010": {"steps": ["打开「PG02?id=471」"],
                                "expects": ["显示「名称」"]}})
    row = rows_of(res.workbook_path)[0]
    assert row["页面编号"] == "PG02?id=471"
    assert row["步骤"].startswith("1. 打开「PG02?id=471」")


def test_draft_page_still_beats_requirement_page(tmp_path):
    res = gen(tmp_path, [prd_req(case_id="DM-011")],
              draft={"DM-011": {"page": "PG01?tab=manual",
                                "steps": ["打开「PG01?tab=manual」"],
                                "expects": ["显示「名称」"]}})
    assert rows_of(res.workbook_path)[0]["页面编号"] == "PG01?tab=manual"


def test_phantom_heuristic_data_is_dropped_and_recorded(tmp_path):
    # 文本含「审批中」会被启发式推断出 D16，但数据表没有 D16：
    # 必须剔除该编号而不是生成必然报「数据不存在」的用例，同时留待确认。
    res = gen(tmp_path, [prd_req(case_id="DM-012")],
              draft={"DM-012": {"steps": ["打开「PG02?id=471」"],
                                "expects": ["显示「名称」"]}})
    row = rows_of(res.workbook_path)[0]
    assert "D16" not in (row["前置数据"] or "")
    assert row["前置数据"] == "无"
    assert row["状态"] == "可执行"
    assert any("D16" in q for q in res.open_questions)
    assert not any(i["code"] == "D01" for i in res.summary["issues"])


def test_known_heuristic_data_is_kept(tmp_path):
    # 数据表里真实存在的 D02 不应被过滤（回归保护）
    res = gen(tmp_path, [prd_req(case_id="DM-013", text="需求触发单展示",
                                 excerpt="需求触发单")],
              draft={"DM-013": {"steps": ["打开「PG02?id=471」"],
                                "expects": ["显示「名称」"]}})
    assert rows_of(res.workbook_path)[0]["前置数据"] == "D02"


def test_draft_expect_alias_is_accepted(tmp_path):
    # 兼容 casegen 输出契约的 expect / expected 键名
    for alias in ("expect", "expected"):
        res = gen(tmp_path, [req()],
                  draft={"TC18": {"steps": ["打开「PG02?id=471」", "点击「提交」"],
                                  alias: ["提示「请输入名称」"]}})
        assert rows_of(res.workbook_path)[0]["预期"] == "1. 提示「请输入名称」"
