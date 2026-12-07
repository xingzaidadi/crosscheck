# -*- coding: utf-8 -*-
"""第 5 步：需求点抽取回归（68 条原始用例 → 需求点，不改写、不丢原文）。"""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosscheck_app.casebook_extract import (  # noqa: E402
    ExtractError, SOURCE_HEADER, extract_requirements, load_source_cases,
    write_requirements,
)

PAGE_HEADER = ["页面编号", "名称", "URL", "页签", "列名", "按钮", "输入框", "弹框",
               "提示文案", "采集时间", "快照文件"]


def make_source(path, rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "测试用例"
    ws.append(SOURCE_HEADER)
    for r in rows:
        ws.append(r)
    wb.save(path)
    return path


def src_row(name="TC01-基线测算列表-页签切换", level="P0", module="/全球易购/成本测算·基线测算/列表页",
            tag="列表页", pre="1. 已登录", remark="", steps="1. 进入页面\n2. 切换页签",
            expected="1. 页签切换成功\n2. 显示「需求名称」"):
    return [name, level, module, tag, pre, remark, steps, expected, "TEXT", "刘四星", "liusixing"]


def test_one_requirement_per_case_and_ids(tmp_path):
    path = make_source(tmp_path / "src.xlsx", [
        src_row("TC01-基线测算列表-页签切换"),
        src_row("TC02-基线测算列表-多条件组合查询", level="P1", tag="列表页",
                expected="1. POST /sourcing/api/cost-estimation/page 请求参数正确"),
    ])
    res = extract_requirements(load_source_cases(path))
    assert [p.req_id for p in res.points] == ["R-001", "R-002"]
    assert [p.case_id for p in res.points] == ["TC01", "TC02"]
    assert [p.priority for p in res.points] == ["P0", "P1"]


def test_text_and_excerpt_keep_source_wording(tmp_path):
    expected = "1. 待测算单据显示：查看/编辑/转办/无需测算\n2. 已完成单据显示：查看/复制"
    path = make_source(tmp_path / "src.xlsx", [src_row(expected=expected)])
    res = extract_requirements(load_source_cases(path))
    p = res.points[0]
    assert p.excerpt == expected
    assert p.text.startswith("基线测算列表-页签切换：")
    assert "待测算单据显示：查看/编辑/转办/无需测算" in p.text
    assert "需求行名称" not in p.text  # 不引入原文没有的需求


def test_type_mapping_matches_casebook(tmp_path):
    rows = [
        src_row("TC01-列表-页签切换", tag="列表页"),
        src_row("TC04-列表-操作按钮权限展示", tag="权限"),
        src_row("TC05-列表-无效ID进入详情", tag="异常处理"),
        src_row("TC25-子表-锁定/解锁", tag="锁定机制"),
        src_row("TC43-草稿-自动保存恢复", tag="草稿"),
        src_row("TC56-API-详情接口", tag="接口验证"),
        src_row("TC63-建单-幂等性", tag="幂等性"),
        src_row("TC67-模板链-数据行导入全量替换", tag="模板依赖链"),
    ]
    path = make_source(tmp_path / "src.xlsx", rows)
    res = extract_requirements(load_source_cases(path))
    assert [p.type for p in res.points] == ["流程", "规则", "风险", "状态", "数据", "数据", "风险", "流程"]


def test_conflict_defaults_to_none_and_can_be_marked(tmp_path):
    path = make_source(tmp_path / "src.xlsx", [
        src_row("TC01-列表-页签切换"),
        src_row("TC02-列表-查询", remark="冲突：PRD §3.2 与本条结论不一致"),
    ])
    res = extract_requirements(load_source_cases(path))
    assert res.points[0].conflict == "无"
    assert res.points[1].conflict == "冲突"
    assert "PRD" in res.points[1].conflict_detail


def test_source_steps_are_preserved_for_generator(tmp_path):
    path = make_source(tmp_path / "src.xlsx", [src_row(steps="1. 点击「新建」\n2. 点击「确定」")])
    res = extract_requirements(load_source_cases(path))
    assert res.points[0].source_steps == "1. 点击「新建」\n2. 点击「确定」"
    assert res.points[0].source_preconditions == "1. 已登录"


def test_missing_required_column_raises(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["用例名称", "用例等级", "所属模块", "标签"])
    ws.append(["TC01-x", "P0", "/m", "列表页"])
    p = tmp_path / "bad.xlsx"
    wb.save(p)
    with pytest.raises(ExtractError):
        load_source_cases(str(p))


def test_write_requirements_sheet_and_json(tmp_path):
    path = make_source(tmp_path / "src.xlsx", [src_row()])
    res = extract_requirements(load_source_cases(path))
    out = tmp_path / "req.xlsx"
    wb = Workbook()
    wb.remove(wb.active)
    write_requirements(wb, res.points)
    wb.save(out)
    ws = load_workbook(out)["需求点"]
    header = [c.value for c in ws[1]]
    assert header[:8] == ["需求编号", "需求点", "类型", "优先级", "来源文档", "原文摘录", "冲突", "暂缓原因"]
    assert ws.cell(row=2, column=1).value == "R-001"
    assert ws.cell(row=2, column=6).value == "1. 页签切换成功\n2. 显示「需求名称」"

    jp = tmp_path / "req.json"
    res.write_json(jp)
    data = json.loads(Path(jp).read_text(encoding="utf-8"))
    assert data["rules_version"].startswith("casebook-extract/")
    assert data["summary"]["total"] == 1
    assert data["points"][0]["req_id"] == "R-001"


def test_deterministic_output(tmp_path):
    path = make_source(tmp_path / "src.xlsx", [src_row(), src_row("TC02-x", level="P1")])
    res1 = extract_requirements(load_source_cases(path))
    res2 = extract_requirements(load_source_cases(path))
    a = json.dumps([p.__dict__ for p in res1.points], ensure_ascii=False, sort_keys=True)
    b = json.dumps([p.__dict__ for p in res2.points], ensure_ascii=False, sort_keys=True)
    assert a == b


def test_summary_counts(tmp_path):
    path = make_source(tmp_path / "src.xlsx", [
        src_row("TC01-a", level="P0", tag="列表页"),
        src_row("TC02-b", level="P1", tag="异常处理"),
        src_row("TC03-c", level="P0", tag="接口验证"),
    ])
    res = extract_requirements(load_source_cases(path))
    assert res.summary["total"] == 3
    assert res.summary["by_priority"] == {"P0": 2, "P1": 1}
    assert res.summary["by_type"] == {"流程": 1, "风险": 1, "数据": 1}


def test_page_model_not_required(tmp_path):
    path = make_source(tmp_path / "src.xlsx", [src_row()])
    res = extract_requirements(load_source_cases(path), page_model=None)
    assert len(res.points) == 1
