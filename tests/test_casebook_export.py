# -*- coding: utf-8 -*-
"""casebook → v2 YAML 转换器回归：选择、映射、拆分、URL、恢复、确定性与安全边界。"""
import json
import sys
from pathlib import Path

import pytest
import yaml
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosscheck_app.casebook import load_casebook  # noqa: E402
from crosscheck_app.casebook_export import (  # noqa: E402
    ExportError, ExportOptions, export_casebook,
)
from core.case_execution import build_plan_from_case, load_compiled_cases  # noqa: E402
from core.case_v2 import validate_v2  # noqa: E402

BASE = "https://migou.test.mioffice.cn"

CASE_HEADER = ["用例编号", "标题", "需求编号", "优先级", "层级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因", "人工确认",
               "执行结果", "失败归类", "报告链接", "运行编号"]
PAGE_HEADER = ["页面编号", "名称", "URL", "页签", "列名", "按钮", "输入框", "弹框",
               "提示文案", "采集时间", "快照文件"]
DATA_HEADER = ["数据编号", "说明", "单号 / ID", "业务状态", "数据状态", "可写入",
               "恢复方式", "一次性数据", "负责人", "关联用例"]
REQ_HEADER = ["需求编号", "需求点", "类型", "优先级", "来源文档", "原文摘录", "冲突", "暂缓原因"]

DEFAULT_PAGES = [
    ["PG01?tab=waiting", "列表-待测算", "/purchase/cost/baseline?tab=waiting", "",
     "", "查询、查看、编辑", "", "", "", "2026-12-07 10:00", ""],
    ["PG01?tab=completed", "列表-已完成", "/purchase/cost/baseline?tab=completed", "",
     "", "查询、查看、复制", "", "", "", "2026-12-07 10:00", ""],
    ["PG01?tab=manual", "列表-手工测算", "/purchase/cost/baseline?tab=manual", "",
     "", "查询、新建、查看、编辑、复制", "", "", "", "2026-12-07 10:00", ""],
    ["PG02", "编辑页", "/purchase/cost/baseline/edit", "", "", "保存、提交、添加行、返回",
     "名称", "", "", "2026-12-07 10:00", ""],
    ["PG04", "详情页", "/purchase/cost/baseline/detail", "", "", "返回", "", "", "",
     "2026-12-07 10:00", ""],
]
DEFAULT_DATAS = [
    ["D01", "待测算单", "CREQ2026112600001 / 471", "待测算", "可用", "是", "名称改回「111」", "否", "QA", ""],
    ["D03", "已完成单", "CREQ2026112600004 / 474", "已完成", "可用", "否", "—", "否", "QA", ""],
]


def make_book(path, cases, pages=None, datas=None, reqs=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("需求点"); ws.append(REQ_HEADER)
    for r in reqs or [["R-01", "列表展示", "流程", "P0", "PRD", "", "无", ""]]:
        ws.append(r)
    ws = wb.create_sheet("页面表"); ws.append(PAGE_HEADER)
    for r in pages if pages is not None else DEFAULT_PAGES:
        ws.append(r)
    ws = wb.create_sheet("数据表"); ws.append(DATA_HEADER)
    for r in datas if datas is not None else DEFAULT_DATAS:
        ws.append(r)
    ws = wb.create_sheet("用例"); ws.append(CASE_HEADER)
    for c in cases:
        ws.append(c)
    ws = wb.create_sheet("检查结果"); ws.append(["用例编号", "位置", "错误码", "级别", "问题", "修改建议"])
    ws = wb.create_sheet("词表"); ws.append(["类别", "值", "说明", "能力状态"])
    wb.save(path)
    return path


def case(cid, steps, expects, page="PG02?id=471", title="用例", data="无", write="只读",
         recovery="—", req="R-01", priority="P1", status="可执行", confirm="是"):
    return [cid, title, req, priority, "UI", page, data, write, recovery, steps, expects,
            status, "通过静态检查", confirm, None, None, None, None]


def export(tmp_path, cases, options=None, **book_kw):
    book = make_book(tmp_path / "cb.xlsx", cases, **book_kw)
    cb = load_casebook(str(book))
    return export_casebook(cb, options=options or ExportOptions())


def all_cases(result):
    return [c for item in result.items for c in item.cases]


def by_source(result, source):
    return next(item for item in result.items if item.source_id == source)


# ---------------------------------------------------------------- 选择规则

def test_selection_requires_executable_and_confirmation(tmp_path):
    res = export(tmp_path, [
        case("TC01", "打开「PG02?id=471」", "显示「保存」"),
        case("TC02", "打开「PG02?id=471」", "显示「保存」", confirm=None),
        case("TC03", "打开「PG02?id=471」", "显示「保存」", status="数据问题"),
        case("TC04", "打开「PG02?id=471」", "显示「保存」", confirm="否"),
    ])
    assert [i.source_id for i in res.items] == ["TC01"]
    sel = {row["case_id"]: row for row in res.summary()["selection"]}
    assert sel["TC02"]["selected"] is False and "人工确认" in sel["TC02"]["reason"]
    assert sel["TC03"]["selected"] is False and "数据问题" in sel["TC03"]["reason"]
    assert sel["TC04"]["selected"] is False


def test_allow_unconfirmed_only_widens_empty_not_no(tmp_path):
    res = export(tmp_path, [
        case("TC01", "打开「PG02?id=471」", "显示「保存」", confirm=None),
        case("TC02", "打开「PG02?id=471」", "显示「保存」", confirm="否"),
    ], options=ExportOptions(allow_unconfirmed=True))
    assert [i.source_id for i in res.items] == ["TC01"]


def test_force_includes_non_executable_status(tmp_path):
    res = export(tmp_path, [
        case("TC01", "打开「PG02?id=471」", "显示「保存」", status="需求待确认"),
    ], options=ExportOptions(force=True))
    assert [i.source_id for i in res.items] == ["TC01"]
    assert res.items[0].cases


def test_only_filter(tmp_path):
    res = export(tmp_path, [
        case("TC01", "打开「PG02?id=471」", "显示「保存」"),
        case("TC02", "打开「PG02?id=471」", "显示「保存」"),
    ], options=ExportOptions(only=["TC02"]))
    assert [i.source_id for i in res.items] == ["TC02"]


# ---------------------------------------------------------------- URL

def test_url_merges_id_and_code_from_data_table(tmp_path):
    res = export(tmp_path, [case("TC01", "打开「PG02?id=471」", "显示「保存」")])
    page = res.items[0].cases[0]["steps"][0]
    assert page == {"action": "page",
                    "target": f"{BASE}/purchase/cost/baseline/edit?id=471&code=CREQ2026112600001"}


def test_url_keeps_illegal_id_without_code(tmp_path):
    res = export(tmp_path, [
        case("TC05A", "打开「PG04?id=0」", "显示「返回」", page="PG04?id=0"),
        case("TC05B", "打开「PG04?id=abc」", "显示「返回」", page="PG04?id=abc"),
        case("TC05C", "打开「PG04」", "显示「返回」", page="PG04"),
    ])
    urls = {i.source_id: i.cases[0]["steps"][0]["target"] for i in res.items}
    assert urls["TC05A"] == f"{BASE}/purchase/cost/baseline/detail?id=0"
    assert urls["TC05B"] == f"{BASE}/purchase/cost/baseline/detail?id=abc"
    assert urls["TC05C"] == f"{BASE}/purchase/cost/baseline/detail"


def test_code_comes_from_matching_data_record_only(tmp_path):
    res = export(tmp_path, [case("TC39", "打开「PG02?id=474」", "不显示「提交」")])
    url = res.items[0].cases[0]["steps"][0]["target"]
    assert url.endswith("/edit?id=474&code=CREQ2026112600004")


def test_rejects_non_test_domain(tmp_path):
    with pytest.raises(ExportError):
        export(tmp_path, [case("TC01", "打开「PG02?id=471」", "显示「保存」")],
               options=ExportOptions(base_url="https://migou.mioffice.cn"))


def test_rejects_url_with_credentials(tmp_path):
    with pytest.raises(ExportError):
        export_casebook(
            load_casebook(str(make_book(tmp_path / "cb.xlsx",
                                        [case("TC01", "打开「PG02?id=471」", "显示「保存」")]))),
            options=ExportOptions(base_url="https://user:pass@migou.test.mioffice.cn"))


# ---------------------------------------------------------------- 步骤映射

def test_step_mapping_switch_tabs_click_fill_back(tmp_path):
    res = export(tmp_path, [case(
        "TC01", "\n".join(["打开「PG01?tab=waiting」", "切换页签「已完成」", "切换页签「全部」",
                           "点击「新建」", "在「名称」输入「X」", "返回"]),
        "显示「需求名称」", data="D01", write="写", recovery="名称改回「111」")])
    steps = res.items[0].cases[0]["steps"]
    assert steps[0]["target"].endswith("?tab=waiting")
    assert steps[1] == {"action": "switch_tabs", "targets": ["已完成", "全部"]}
    assert steps[2] == {"action": "click", "target": "新建"}
    assert steps[3] == {"action": "fill", "target": "名称", "value": "X"}
    assert steps[4] == {"action": "click", "target": "返回"}


def test_row_menu_and_check_row_are_zero_based(tmp_path):
    res = export(tmp_path, [case(
        "TC01", "\n".join(["打开「PG01?tab=manual」", "勾选第 2 行",
                           "在第 1 行菜单选择「转办」"]), "显示「需求名称」")])
    steps = res.items[0].cases[0]["steps"]
    assert {"action": "check_row", "row": 1} in steps
    assert {"action": "row_menu", "row": 0, "target": "转办"} in steps


def test_click_row_becomes_text_click(tmp_path):
    res = export(tmp_path, [case(
        "TC01", "打开「PG01?tab=completed」\n在第 1 行点击「复制」", "显示「复制」")])
    steps = res.items[0].cases[0]["steps"]
    assert steps[1] == {"action": "click", "target": "复制"}


def test_unsupported_step_fails_whole_row_without_yaml(tmp_path):
    res = export(tmp_path, [case(
        "TC01", "打开「PG02?id=471」\n滚动「表格」", "显示「保存」")])
    item = res.items[0]
    assert item.cases == []
    assert any("滚动" in e for e in item.errors)
    out = res.write(tmp_path / "out")
    assert not list((tmp_path / "out").glob("*.yaml"))
    assert out["totals"]["error_rows"] == 1


def test_unsupported_expectation_is_not_dropped(tmp_path):
    res = export(tmp_path, [case("TC01", "打开「PG02?id=471」", "样式「X」为「Y」")])
    item = res.items[0]
    assert item.cases == []
    assert any("样式" in e for e in item.errors)
    assert "样式" in item.source["预期"]


# ---------------------------------------------------------------- 预期映射

def test_expectation_mapping_matrix(tmp_path):
    res = export(tmp_path, [case(
        "TC01",
        "打开「PG02?id=471」\n点击「添加行」",
        "\n".join(["提示「请先选择数据」", "不显示「提交」", "列表列为：采购品类、成本模板名称",
                   "字段「名称」值为「ABC」", "字段「名称」为空", "页面为只读", "URL 包含「edit」",
                   "共 3 条", "表格中「请选择主数据」行数为 1", "每页 10 条"]),
        data="D01", write="写", recovery="名称改回「111」")])
    oracles = res.items[0].cases[0]["oracles"]
    kinds = [o["exec"]["kind"] for o in oracles]
    assert kinds == ["validation_message", "visibility", "visible_fields", "field_value_equals",
                     "field_value_equals", "readonly", "url_contains", "visibility", "count",
                     "page_size"]
    assert oracles[1]["exec"]["expected"] is False
    assert oracles[2]["exec"]["fields"] == ["采购品类", "成本模板名称"]
    assert oracles[7]["exec"]["value"] == "共 3 条"
    assert oracles[8]["exec"] == {"kind": "count",
                                  "selector": "table tbody tr:has-text('请选择主数据')", "value": 1}
    assert oracles[9]["exec"]["value"] == "10"
    assert all(o["operator"] == "equals" for o in oracles)


def test_field_length_uses_filled_value_prefix(tmp_path):
    text = "a" * 205
    res = export(tmp_path, [case(
        "TC19", f"打开「PG02?id=471」\n在「名称」输入「{text}」", "字段「名称」长度为 200",
        data="D01", write="写", recovery="名称改回「111」")])
    oracle = res.items[0].cases[0]["oracles"][0]
    assert oracle["exec"]["kind"] == "field_value_equals"
    assert oracle["exec"]["expected"] == "a" * 200


def test_field_length_without_fill_errors(tmp_path):
    res = export(tmp_path, [case("TC19", "打开「PG02?id=471」", "字段「名称」长度为 200")])
    assert res.items[0].cases == []
    assert any("名称" in e for e in res.items[0].errors)


# ---------------------------------------------------------------- 多页面 / 检查点拆分

def test_multi_open_splits_by_page_and_binds_action_evidence(tmp_path):
    res = export(tmp_path, [case(
        "TC04",
        "\n".join(["打开「PG01?tab=waiting」", "打开「PG01?tab=completed」", "打开「PG01?tab=manual」"]),
        "\n".join(["显示「查看」", "显示「编辑」", "显示「转办」", "显示「无需测算」",
                   "显示「复制」", "显示「删除」"]),
        page="PG01?tab=waiting", title="操作按钮权限展示", priority="P0")])
    item = by_source(res, "TC04")
    assert [c["case_id"] for c in item.cases] == ["V2-TC04-1", "V2-TC04-2", "V2-TC04-3"]
    waiting, completed, manual = item.cases
    assert waiting["steps"][0]["target"].endswith("?tab=waiting")
    assert [o["exec"]["value"] for o in waiting["oracles"]] == ["查看", "编辑"]
    assert [o["exec"]["value"] for o in completed["oracles"]] == ["查看", "复制"]
    assert [o["exec"]["value"] for o in manual["oracles"]] == ["查看", "编辑", "复制"]
    assert any("转办" in q for q in item.open_questions)
    assert any("无需测算" in q for q in item.open_questions)
    assert any("删除" in q for q in item.open_questions)


def test_prompt_checkpoints_split_into_subcases(tmp_path):
    res = export(tmp_path, [case(
        "TC18",
        "\n".join(["打开「PG02?id=471」",
                   "在「名称」输入「」", "点击「提交」",
                   "在「名称」输入「   」", "点击「提交」",
                   "在「名称」输入「AUTOTEST-必填校验」", "点击「提交」"]),
        "\n".join(["提示「请输入名称」", "提示「请输入名称」", "提示「请选择采购品类」"]),
        data="D01", write="写", recovery="名称改回「111」", priority="P0")])
    item = by_source(res, "TC18")
    assert [c["case_id"] for c in item.cases] == ["V2-TC18-1", "V2-TC18-2", "V2-TC18-3"]
    assert [c["oracles"][0]["exec"]["value"] for c in item.cases] == [
        "请输入名称", "请输入名称", "请选择采购品类"]
    assert len(item.cases[0]["steps"]) == 3   # page + fill + click
    assert len(item.cases[1]["steps"]) == 5
    assert len(item.cases[2]["steps"]) == 7


def test_transient_dialog_text_checked_before_close(tmp_path):
    res = export(tmp_path, [case(
        "TC48",
        "\n".join(["打开「PG01?tab=completed」", "在第 1 行点击「复制」", "在弹框点击「确定」"]),
        "\n".join(["显示「复制后将生成新的手工测算单，是否继续？」", "提示「复制成功」",
                   "URL 包含「/edit」"]),
        page="PG01?tab=completed", data="D03", write="写",
        recovery="删除新生成单(一次性遗留)")])
    item = by_source(res, "TC48")
    assert [c["case_id"] for c in item.cases] == ["V2-TC48-1", "V2-TC48-2"]
    before, after = item.cases
    assert before["steps"][-1] == {"action": "click", "target": "复制"}
    assert [o["exec"]["kind"] for o in before["oracles"]] == ["visibility"]
    assert [o["exec"]["kind"] for o in after["oracles"]] == ["validation_message", "url_contains"]
    assert item.manual_teardown and item.teardowns == []


def test_question_text_without_close_stays_final(tmp_path):
    res = export(tmp_path, [case(
        "TC44A",
        "\n".join(["打开「PG02?id=471」", "在「名称」输入「AUTOTEST-离开确认」", "点击「返回」"]),
        "显示「申请信息尚未保存，确定离开吗？」")])
    item = by_source(res, "TC44A")
    assert len(item.cases) == 1
    oracle = item.cases[0]["oracles"][0]
    assert oracle["exec"]["kind"] == "visibility"
    assert oracle["exec"]["value"] == "申请信息尚未保存，确定离开吗？"


# ---------------------------------------------------------------- 恢复动作

def test_write_case_generates_teardown(tmp_path):
    res = export(tmp_path, [case(
        "TC68",
        "\n".join(["打开「PG02?id=471」", "在「名称」输入「AUTOTEST-基线改名」", "点击「保存」"]),
        "提示「保存成功」", data="D01", write="写", recovery="名称改回「111」")])
    item = by_source(res, "TC68")
    td = item.teardowns[0]
    assert td["case_id"] == "TD-TC68"
    assert td["steps"][-2] == {"action": "fill", "target": "名称", "value": "111"}
    assert td["steps"][-1] == {"action": "click", "target": "保存"}
    res.write(tmp_path / "out")
    assert (tmp_path / "out" / "teardown" / "TD-TC68.yaml").is_file()


def test_write_without_recovery_is_error(tmp_path):
    res = export(tmp_path, [case(
        "TC68", "打开「PG02?id=471」\n在「名称」输入「X」", "提示「保存成功」",
        data="D01", write="写", recovery="—")])
    item = res.items[0]
    assert item.cases == []
    assert any("恢复动作" in e for e in item.errors)


def test_delete_step_blocked_unless_one_off(tmp_path):
    steps = "打开「PG01?tab=manual」\n在第 1 行菜单选择「删除」"
    blocked = export(tmp_path / "a", [case(
        "TC70", steps, "显示「需求名称」", page="PG01?tab=manual", data="D01",
        write="删除", recovery="名称改回「111」")])
    assert blocked.items[0].cases == []
    assert any("删除" in e for e in blocked.items[0].errors)

    allowed = export(tmp_path / "b", [case(
        "TC70", steps, "显示「需求名称」", page="PG01?tab=manual", data="D05",
        write="删除", recovery="名称改回「111」")],
        datas=DEFAULT_DATAS + [["D05", "一次性单", "CREQ9 / 900", "待测算", "可用", "是", "—", "是", "QA", ""]])
    assert allowed.items[0].cases
    assert {"action": "row_menu", "row": 0, "target": "删除"} in allowed.items[0].cases[0]["steps"]


# ---------------------------------------------------------------- 输出契约

def test_output_is_valid_v2_and_loadable(tmp_path):
    res = export(tmp_path, [
        case("TC01", "打开「PG01?tab=waiting」\n切换页签「全部」", "URL 包含「tab=all」\n显示「需求名称」",
             page="PG01?tab=waiting"),
        case("TC18", "打开「PG02?id=471」\n在「名称」输入「」\n点击「提交」", "提示「请输入名称」",
             data="D01", write="写", recovery="名称改回「111」"),
    ])
    out = res.write(tmp_path / "out")
    for case_dict in all_cases(res):
        assert validate_v2(case_dict) == [], case_dict["case_id"]
        assert build_plan_from_case(case_dict).url.startswith(BASE)
    loaded = load_compiled_cases(tmp_path / "out")
    assert sorted(c["case_id"] for c in loaded) == sorted(c["case_id"] for c in all_cases(res))
    assert out["totals"]["exported_cases"] == len(loaded)


def test_case_ids_are_unique_and_stable(tmp_path):
    res = export(tmp_path, [case(
        "TC04",
        "打开「PG01?tab=waiting」\n打开「PG01?tab=completed」\n打开「PG01?tab=manual」",
        "显示「查看」", page="PG01?tab=waiting")])
    ids = [c["case_id"] for c in all_cases(res)]
    assert len(ids) == len(set(ids))


def test_export_is_deterministic(tmp_path):
    cases = [
        case("TC01", "打开「PG01?tab=waiting」\n切换页签「全部」", "URL 包含「tab=all」",
             page="PG01?tab=waiting"),
        case("TC18", "打开「PG02?id=471」\n在「名称」输入「」\n点击「提交」", "提示「请输入名称」",
             data="D01", write="写", recovery="名称改回「111」"),
    ]
    for name in ("a", "b"):
        book = make_book(tmp_path / name / "cb.xlsx", cases)
        export_casebook(load_casebook(str(book))).write(tmp_path / name / "out")
    files_a = sorted(p.relative_to(tmp_path / "a" / "out") for p in (tmp_path / "a" / "out").rglob("*.yaml"))
    files_b = sorted(p.relative_to(tmp_path / "b" / "out") for p in (tmp_path / "b" / "out").rglob("*.yaml"))
    assert files_a == files_b
    for rel in files_a:
        assert (tmp_path / "a" / "out" / rel).read_bytes() == (tmp_path / "b" / "out" / rel).read_bytes()


def test_output_contains_no_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("VTA_CRED_EBUY__USERNAME", "liusixing-secret")
    monkeypatch.setenv("VTA_CRED_EBUY__PASSWORD", "P@ssw0rd-secret")
    res = export(tmp_path, [case("TC01", "打开「PG02?id=471」", "显示「保存」")])
    out_dir = tmp_path / "out"
    res.write(out_dir)
    blob = "\n".join(p.read_text(encoding="utf-8") for p in out_dir.rglob("*") if p.is_file())
    assert "liusixing-secret" not in blob
    assert "P@ssw0rd-secret" not in blob


def test_summary_reports_selection_and_open_questions(tmp_path):
    res = export(tmp_path, [
        case("TC01", "打开「PG02?id=471」", "显示「保存」"),
        case("TC04", "打开「PG01?tab=waiting」\n打开「PG01?tab=completed」",
             "显示「查看」\n显示「转办」", page="PG01?tab=waiting"),
        case("TC02", "打开「PG02?id=471」", "显示「保存」", status="数据问题"),
    ])
    summary = res.summary()
    assert summary["totals"]["rows"] == 3
    assert summary["totals"]["selected_rows"] == 2
    assert summary["totals"]["skipped_rows"] == 1
    assert summary["totals"]["open_questions"] >= 1
    assert summary["gate"]["pass"] is True
    assert "TC04" in summary["open_questions_by_case"]


def test_yaml_written_matches_expected_shape(tmp_path):
    res = export(tmp_path, [case(
        "TC01", "打开「PG01?tab=waiting」\n切换页签「全部」", "URL 包含「tab=all」\n显示「需求名称」",
        page="PG01?tab=waiting")])
    res.write(tmp_path / "out")
    data = yaml.safe_load((tmp_path / "out" / "V2-TC01.yaml").read_text(encoding="utf-8"))
    assert list(data) == ["schema_version", "case_id", "title", "traceability", "intent",
                          "preconditions", "action", "write_risk", "steps", "oracles",
                          "wait", "open_questions", "x_source_case", "x_notes"]
    assert data["x_source_case"] == "TC01"
    assert data["traceability"]["requirements"] == ["R-01"]


def test_open_step_resolves_page_by_display_name(tmp_path):
    """步骤用页面名称（人读写法）时也应解析到页面表 URL。"""
    res = export(tmp_path, [
        case("TC01", "打开「列表-待测算」", "显示「查询」", page="PG01?tab=waiting"),
    ])
    item = by_source(res, "TC01")
    assert item.page_url == BASE + "/purchase/cost/baseline?tab=waiting"
    assert item.cases


def test_open_step_unknown_page_name_still_fails(tmp_path):
    res = export(tmp_path, [
        case("TC01", "打开「不存在的页面」", "显示「查询」"),
    ])
    item = by_source(res, "TC01")
    assert any("缺少 URL" in e for e in item.errors)


def test_scene_url_preserves_already_encoded_query_values(tmp_path):
    pages = DEFAULT_PAGES + [
        ["PG09", "入口页", "/purchase/app/entry?categoryCodes=%255B%255D&pageNum=1", "",
         "", "", "", "", "", "2026-12-07 10:00", ""],
    ]
    res = export(tmp_path, [case("TC01", "打开「PG09」", "显示「查询」", page="PG09")],
                 pages=pages)
    item = by_source(res, "TC01")
    assert "categoryCodes=%255B%255D" in item.page_url
    assert "%25255B" not in item.page_url
