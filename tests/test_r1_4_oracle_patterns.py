"""R1.4: 把通用 UI 状态句式收编进 casegen oracle 规则 + 接入第二验证集(纯 UI 10 条)。

覆盖:
1. 共享 ui_state_patterns:页签选中态 / 表格行数下限 / 输入框为空 / 地址包含 /
   空态文案 / 弹框开合,经 casegen 编成可判 oracle(且标签不在页模型白名单时不猜);
2. 无引号的"页面显示 A、B"存在性列表:已知 token 编 visibility,未知 token 进 open_questions;
3. 步骤编译:带控件词的"在「X」输入框输入 Y" → fill;点击「重置」「下一页」;勾选第一条记录 → select_first_row;
4. 部分覆盖(弹框打开但后面还挂了别的内容)要进 open_questions,不能整行静默吞掉;
5. workspace 金标集:cost-baseline-ui 第二验证集接入 golden_sets.yaml,
   executable 增加且 strict_ratio 不下降(缺 xlsx 的环境 skip)。
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core import golden_regression
from core.case_source import RawCase
from core.casegen import PageProfile, generate_case

ROOT = Path(__file__).resolve().parent.parent

PROFILE_DATA = {
    "site": "unit-r1-4",
    "base_url": "https://x.test",
    "path_aliases": {"/cost/baseline": "/purchase/cost/baseline"},
    "routes": [{"module_regex": "列表页", "page": "list",
                "url": "/purchase/cost/baseline?tab=waiting"}],
    "tabs": ["待测算", "已完成", "手工测算", "全部"],
    "columns": ["成本测算编号", "状态", "报价模版", "操作"],
    "known_texts": ["申请信息", "保存", "提交", "查询", "重置", "确定", "取消"],
    "row_actions": ["查看", "编辑", "转办", "删除", "复制", "无需测算"],
    "controls": {
        "common": ["确定", "取消", "返回", "查询", "重置"],
        "list": ["新建", "复制", "查看", "编辑", "转办", "删除", "无需测算", "搜索", "下一页"],
    },
    "fixtures": {},
}


def _profile(tmp_path: Path) -> PageProfile:
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(PROFILE_DATA, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def _gen(tmp_path: Path, *, steps: str = "1. 打开列表页", expected: str = "",
         name: str = "TC-R14") -> object:
    return generate_case(RawCase(name=name, module="列表页", steps_text=steps,
                                 expected_text=expected), _profile(tmp_path))


def _oracles(gen, kind: str) -> list[dict]:
    return [o for o in gen.case["oracles"] if o.get("kind") == kind]


def _codes(gen) -> set[str]:
    return {issue.code for issue in gen.issues}


# ── oracle 规则:ui_state_oracles 收编 ────────────────────────────────


def test_tab_selected_oracle_compiled(tmp_path):
    gen = _gen(tmp_path, expected="页签「待测算」为选中态")
    tabs = _oracles(gen, "tab_selected")
    assert len(tabs) == 1
    assert tabs[0]["operator"] == "equals" and tabs[0]["expected"] is True
    assert tabs[0]["exec"]["value"] == "待测算"
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    assert "UNMAPPED_EXPECTATION" not in _codes(gen)
    assert "NEEDS_ACTIVE_STATE_ORACLE" not in _codes(gen)
    assert gen.case["open_questions"] == []


def test_tab_selected_unknown_tab_is_not_guessed(tmp_path):
    gen = _gen(tmp_path, expected="页签「不存在的页签」为选中态")
    assert _oracles(gen, "tab_selected") == []
    assert "NEEDS_ACTIVE_STATE_ORACLE" in _codes(gen)
    assert "UNMAPPED_EXPECTATION" in _codes(gen)
    assert gen.status == "needs_review"


def test_grid_row_count_is_gte_strict_oracle(tmp_path):
    gen = _gen(tmp_path, expected="表格至少 1 行")
    rows = _oracles(gen, "grid_row_count")
    assert len(rows) == 1
    assert rows[0]["operator"] == "gte" and rows[0]["exec"]["value"] == 1
    assert gen.status == "executable", [issue.code for issue in gen.issues]


def test_field_value_empty_oracle(tmp_path):
    gen = _gen(tmp_path, expected="「成本测算编号」输入框为空")
    fields = _oracles(gen, "field_value_equals")
    assert len(fields) == 1
    assert fields[0]["operator"] == "equals" and fields[0]["expected"] == ""
    assert fields[0]["exec"]["value"] == "成本测算编号"
    assert gen.status == "executable", [issue.code for issue in gen.issues]


def test_url_contains_uses_path_alias_and_is_strict(tmp_path):
    gen = _gen(tmp_path, expected="地址包含 /cost/baseline/create?code=")
    urls = _oracles(gen, "url_contains")
    assert len(urls) == 1
    assert urls[0]["exec"]["value"] == "/purchase/cost/baseline/create?code="
    # 评估已严格化(路径段边界+查询参数逐 key 比对),算子记 equals,可单独推成 executable
    assert urls[0]["operator"] == "equals"
    assert gen.status == "executable"
    assert "NO_JUDGEABLE_ORACLE" not in _codes(gen)


def test_empty_state_visibility_oracle(tmp_path):
    gen = _gen(tmp_path, expected="页面显示 暂无数据")
    vis = _oracles(gen, "visibility")
    assert [(o["exec"]["value"], o["expected"]) for o in vis] == [("暂无数据", True)]
    assert vis[0]["operator"] == "equals"
    assert gen.status == "executable", [issue.code for issue in gen.issues]


def test_dialog_open_true_and_false(tmp_path):
    opened = _gen(tmp_path, expected="弹框仍然显示")
    dialogs = _oracles(opened, "dialog_open")
    assert len(dialogs) == 1 and dialogs[0]["expected"] is True
    assert opened.status == "executable", [issue.code for issue in opened.issues]
    assert opened.case["open_questions"] == []

    not_closed = _gen(tmp_path, expected="弹框不关闭")
    dialogs = _oracles(not_closed, "dialog_open")
    assert len(dialogs) == 1 and dialogs[0]["expected"] is True

    closed = _gen(tmp_path, expected="弹框已关闭")
    dialogs = _oracles(closed, "dialog_open")
    assert len(dialogs) == 1 and dialogs[0]["expected"] is False


def test_partial_line_after_dialog_open_stays_open_question(tmp_path):
    """弹框打开了,但同一行还挂着"并显示 选择数据"—只覆盖了开合,剩余语义必须留待人工。"""
    gen = _gen(tmp_path, expected="弹框已打开并显示 选择数据")
    dialogs = _oracles(gen, "dialog_open")
    assert len(dialogs) == 1 and dialogs[0]["expected"] is True
    assert "弹框已打开并显示 选择数据" in gen.case["open_questions"]
    assert "PARTIAL_LINE_COVERAGE" in _codes(gen)


def test_partial_line_after_dialog_closed_with_extra_clause(tmp_path):
    gen = _gen(tmp_path, expected="弹框关闭，表格刷新")
    dialogs = _oracles(gen, "dialog_open")
    assert len(dialogs) == 1 and dialogs[0]["expected"] is False
    assert "弹框关闭，表格刷新" in gen.case["open_questions"]
    assert "PARTIAL_LINE_COVERAGE" in _codes(gen)


# ── 无引号"页面显示 A、B"存在性列表 ─────────────────────────────────


def test_unquoted_presence_list_known_tokens_are_full_cover(tmp_path):
    gen = _gen(tmp_path, expected="页面显示 保存、提交")
    vis = _oracles(gen, "visibility")
    assert [(o["exec"]["value"], o["expected"]) for o in vis] == [("保存", True), ("提交", True)]
    assert all(o["operator"] == "equals" for o in vis)
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    assert gen.case["open_questions"] == []
    assert "RESTRICTED_ORACLE" not in _codes(gen)


def test_unquoted_presence_list_unknown_token_marks_restricted(tmp_path):
    gen = _gen(tmp_path, expected="页面显示 申请信息、成本测算信息")
    vis = _oracles(gen, "visibility")
    # 已知 token(申请信息)做受限断言;未知 token(成本测算信息)不猜,留 open_question
    assert [(o["exec"]["value"], o["expected"]) for o in vis] == [("申请信息", True)]
    assert all(o.get("restricted") for o in vis)
    assert "RESTRICTED_ORACLE" in _codes(gen)
    assert "页面显示 申请信息、成本测算信息" in gen.case["open_questions"]
    assert "成本测算信息" not in [o["exec"]["value"] for o in vis]


def test_header_columns_line_still_uses_visible_fields(tmp_path):
    """表头列清单已由 visible_fields 覆盖,不能被新列表规则重复断言。"""
    gen = _gen(tmp_path, expected="表头显示 成本测算编号、状态、报价模版")
    assert len(_oracles(gen, "visible_fields")) == 1
    assert _oracles(gen, "visibility") == []


# ── 步骤编译 ─────────────────────────────────────────────────────────


def test_step_quoted_label_with_control_word_fills_value(tmp_path):
    gen = _gen(tmp_path, steps="1. 在「成本测算编号」输入框输入 CREQ2026120800010\n2. 点击「查询」",
               expected="表格至少 1 行")
    # 查询框输入(后接「点击 查询」)按 P0-1 编译为 filter,回放时带 purpose=query。
    fills = [s for s in gen.case["steps"] if s["action"] == "filter"]
    assert fills == [{"action": "filter", "target": "成本测算编号", "value": "CREQ2026120800010"}]
    assert {"action": "click", "target": "查询"} in gen.case["steps"]
    assert "NEEDS_VALUE" not in _codes(gen)
    assert gen.status == "executable", [issue.code for issue in gen.issues]


def test_step_quoted_select_control_word(tmp_path):
    gen = _gen(tmp_path, steps="1. 在「采购品类」下拉框中选择 国际物流",
               expected="表格至少 1 行")
    selects = [s for s in gen.case["steps"] if s["action"] == "select"]
    assert selects == [{"action": "select", "target": "采购品类", "value": "国际物流"}]


def test_step_click_reset_and_next_page(tmp_path):
    gen = _gen(tmp_path, steps="1. 点击「查询」\n2. 点击「重置」\n3. 点击「下一页」",
               expected="分页显示 第 2 页")
    clicks = [s["target"] for s in gen.case["steps"] if s["action"] == "click"]
    assert clicks == ["查询", "重置", "下一页"]
    assert "UNMAPPED_STEP" not in _codes(gen)
    assert _oracles(gen, "pagination_page")[0]["exec"]["value"] == "2"
    assert gen.status == "executable", [issue.code for issue in gen.issues]


def test_step_click_next_page_not_in_profile_is_ambiguous(tmp_path):
    data = dict(PROFILE_DATA)
    data["controls"] = {"common": ["确定", "查询"], "list": ["新建"]}
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    gen = generate_case(RawCase(name="TC-R14-NP", module="列表页",
                                steps_text="1. 点击「下一页」",
                                expected_text="分页显示 第 2 页"), PageProfile.load(path))
    assert "AMBIGUOUS_STEP" in _codes(gen)


def test_step_select_first_row(tmp_path):
    gen = _gen(tmp_path, steps="1. 勾选第一条记录\n2. 点击「确定」",
               expected="弹框已关闭")
    actions = [s["action"] for s in gen.case["steps"]]
    assert "select_first_row" in actions
    assert "AMBIGUOUS_STEP" not in _codes(gen)


def test_step_check_unknown_label_still_ambiguous(tmp_path):
    gen = _gen(tmp_path, steps="1. 勾选「不存在的控件」", expected="弹框已关闭")
    assert "AMBIGUOUS_STEP" in _codes(gen)


# ── workspace 金标集:第二验证集接入 ─────────────────────────────────


def test_golden_sets_include_cost_baseline_ui_set(tmp_path):
    ui_xlsx = ROOT / "workspace" / "cases" / "成本测算·基线测算_纯UI自动化用例.xlsx"
    if not ui_xlsx.is_file():
        pytest.skip("本机 workspace 缺少纯UI自动化用例金标源文件")
    specs = golden_regression.load_specs(ROOT / "workspace", root=ROOT)
    by_id = {spec["id"]: spec for spec in specs}
    assert "cost-baseline-ui" in by_id
    assert by_id["cost-baseline-ui"]["kind"] == "prose"

    ui = golden_regression.evaluate_set(by_id["cost-baseline-ui"], root=ROOT,
                                        out_dir=tmp_path / "golden-out")
    assert ui["total"] == 10
    # 改动前基线:executable=1,strict_ratio=0.6667 → 收编后 executable 增加、strict_ratio 不降
    assert ui["casegen"]["by_status"].get("executable", 0) >= 6
    assert ui["casegen"]["strict_ratio"] >= 0.6667
    assert (tmp_path / "golden-out" / "cases" / "cost-baseline-ui" / "_casegen-report.json").is_file()

    cost = golden_regression.evaluate_set(by_id["cost-baseline"], root=ROOT)
    # 改动前基线:executable=6,strict_ratio=0.5735 → 不下降
    assert cost["casegen"]["by_status"].get("executable", 0) >= 6
    assert cost["casegen"]["strict_ratio"] >= 0.5735
