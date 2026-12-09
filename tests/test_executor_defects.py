"""执行器缺陷回归:D1 观察器浮层优先、D2 写授权不再被 planner 重复拦截、
D3 多行容器不得冒充精确命中、D4 组件库表单取字段值,以及 4 个结构性动作。

D1–D4 来自成本测算基线测算 68 条用例的实跑:每处缺陷都有对应的失败用例
(TC48/TC18/TC68/TC07-TC09/TC19)。结构性动作用于列表勾选、行尾菜单、刷新、后退。
跑:python -m pytest tests/test_executor_defects.py -q(需本地 Playwright Chromium)
"""
from __future__ import annotations

import contextlib
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.case_execution import steps_to_actions  # noqa: E402
from core.case_v2 import validate_v2  # noqa: E402
from core.ui_agent import observer, planner  # noqa: E402
from core.ui_exec import evaluate_oracle, execute_structured_action  # noqa: E402


@contextlib.contextmanager
def _page(html: str):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(
                "<!doctype html><html><head><meta charset=utf-8></head><body>"
                f"{html}</body></html>")
            yield page
        finally:
            browser.close()


# ---------------------------------------------------------------- D1 观察器

def test_observer_keeps_overlay_controls_beyond_first_200():
    """220 个普通按钮之后才渲染的弹框按钮,仍必须被观察器收集。

    回归:文档序截前 200 个把挂在 body 末尾的「确定」「取消」截掉,planner 报
    no safe semantic path(TC48 复制确认框点不了)。
    """
    filler = "".join(f"<button>普通{i}</button>" for i in range(220))
    html = (f"{filler}"
            "<div role='dialog'><h3>确认复制</h3>"
            "<button>确定</button><button>取消</button></div>")
    with _page(html) as page:
        observation = page.evaluate(observer.OBSERVE_JS)
    names = [item.get("text") for item in observation["controls"]]
    assert "确定" in names and "取消" in names, names[-10:]
    overlays = [item for item in observation["controls"] if item.get("overlay")]
    assert {item["text"] for item in overlays} >= {"确定", "取消"}


# ---------------------------------------------------------------- D2 写授权

def test_planner_no_longer_blocks_authorized_write_controls():
    """保存/提交不再被 planner 当危险控件打 -1 分;删除仍然被排除。"""
    assert planner._is_dangerous({"text": "保存"}) is False
    assert planner._is_dangerous({"text": "提交"}) is False
    assert planner._is_dangerous({"text": "删除"}) is True
    assert planner._is_dangerous({"text": "作废"}) is True
    assert planner._score_control({"text": "保存", "role": "button"}, "保存", "保存") >= 70


def test_planner_executes_write_click_when_case_requests_it():
    observation = {
        "controls": [{"text": "保存", "role": "button"}, {"text": "取消", "role": "button"}],
        "body_text": "编辑测算单 保存 取消",
        "fields": [], "tables": 0, "rows": [],
    }
    planner_ = planner.ObservationPlanner("保存", [{"action": "click", "text": "保存"}])
    decision = planner_.decide(observation)
    assert decision.kind == "execute", decision
    assert (decision.action or {}).get("text") == "保存"


# ---------------------------------------------------------------- D3 容器误命中

def test_multiline_container_text_does_not_beat_exact_button():
    """整块筛选区文本含「查询」二字时,不得以满分压过真正的「查询」按钮。"""
    container = {"text": "测算单编号\n采购品类\n状态\n查询\n重置", "role": ""}
    button = {"text": "查询", "role": "button"}
    assert planner._score_control(container, "查询", "查询") < planner._score_control(button, "查询", "查询")
    planner_ = planner.ObservationPlanner("查询", [{"action": "click", "text": "查询"}])
    decision = planner_.decide({
        "controls": [container, button], "body_text": "", "fields": [], "tables": 0, "rows": [],
    })
    assert decision.kind == "execute", decision
    assert (decision.action or {}).get("text") == "查询"


# ---------------------------------------------------------------- D4 字段取值

def test_field_value_equals_reads_component_library_form_item():
    """标签文字与 input 分居 label / form-item 兄弟节点时,仍要读到输入值。

    回归:hi-v5 表单上 field_value_equals 取不到值(TC19 名称截断断言失败,
    而产品行为本身正确)。
    """
    html = ("<div class='hi-v5-form-item'>"
            "<label class='hi-v5-form-label'>"
            "<span class='hi-v5-form-label__content__text'>名称</span></label>"
            "<div class='hi-v5-form-content'><input value='abc'></div></div>")
    with _page(html) as page:
        result = evaluate_oracle(page, {"kind": "field_value_equals", "value": "名称", "expected": "abc"})
    assert result["passed"] is True, result
    assert result["actual"] == "abc"


# ---------------------------------------------------------------- 结构性动作

def test_check_row_ticks_the_requested_row():
    html = ("<table><thead><tr><th></th><th>编号</th></tr></thead><tbody>"
            "<tr><td><input type=checkbox id=r0></td><td>R-1</td></tr>"
            "<tr><td><input type=checkbox id=r1></td><td>R-2</td></tr></tbody></table>")
    with _page(html) as page:
        result = execute_structured_action(page, {"action": "check_row", "row": 1})
        assert result["ok"] is True, result
        assert page.locator("#r1").is_checked() and not page.locator("#r0").is_checked()


def test_check_row_reports_missing_row():
    with _page("<table><tbody><tr><td>R-1</td></tr></tbody></table>") as page:
        result = execute_structured_action(page, {"action": "check_row", "row": 3})
    assert result["ok"] is False and "第 4 行" in result["error"]


def test_row_menu_opens_and_clicks_menu_item():
    html = ("<div id=hit></div>"
            "<table><tbody><tr><td>R-1</td>"
            "<td><button class='icon-more' onclick=\"document.getElementById('menu').style.display='block'\">···</button>"
            "</td></tr></tbody></table>"
            "<ul id=menu role='menu' style='display:none'>"
            "<li role='menuitem' onclick=\"document.getElementById('hit').textContent='edit'\">编辑</li>"
            "<li role='menuitem' onclick=\"document.getElementById('hit').textContent='delete'\">删除</li></ul>")
    with _page(html) as page:
        result = execute_structured_action(page, {"action": "row_menu", "row": 0, "text": "编辑"})
        assert result["ok"] is True, result
        assert page.locator("#hit").inner_text() == "edit"


def test_row_menu_reports_missing_item():
    html = ("<table><tbody><tr><td>R-1</td>"
            "<td><button class='icon-more' onclick=\"document.getElementById('menu').style.display='block'\">···</button>"
            "</td></tr></tbody></table>"
            "<ul id=menu role='menu' style='display:none'><li role='menuitem'>编辑</li></ul>")
    with _page(html) as page:
        result = execute_structured_action(page, {"action": "row_menu", "row": 0, "text": "导出"})
    assert result["ok"] is False and "导出" in result["error"]


def test_reload_and_back_replay():
    with _page("<h1>页一</h1>") as page:
        reload_result = execute_structured_action(page, {"action": "reload"})
        assert reload_result["ok"] is True
        page.goto("data:text/html,<h1>页二</h1>")
        back_result = execute_structured_action(page, {"action": "back"})
        assert back_result["ok"] is True


# ---------------------------------------------------------------- 契约与映射

def test_new_step_actions_are_accepted_by_v2_schema():
    base = {
        "schema_version": 2, "case_id": "T-1", "title": "结构性动作用例",
        "traceability": {"requirements": ["R-1"]}, "intent": {"under_test": "列表"},
        "preconditions": [],
        "action": {"capability": "list.row"}, "write_risk": "read",
        "steps": [
            {"action": "page", "target": "https://example.test/list"},
            {"action": "check_row", "row": 0},
            {"action": "row_menu", "row": 0, "target": "编辑"},
            {"action": "reload"},
            {"action": "back"},
        ],
        "oracles": [{"id": "O1", "subject": "x", "operator": "equals", "expected": True,
                     "proof": "ui", "exec": {"kind": "visibility", "value": "x"}}],
    }
    assert validate_v2(base) == []


def test_new_step_actions_map_to_replayable_actions():
    actions = steps_to_actions([
        {"action": "check_row", "row": 2},
        {"action": "row_menu", "row": 1, "target": "编辑"},
        {"action": "reload"},
        {"action": "back"},
    ])
    assert actions == [
        {"action": "check_row", "row": 2},
        {"action": "row_menu", "row": 1, "text": "编辑"},
        {"action": "reload"},
        {"action": "back"},
    ]


# ---------------------------------------------------------------- 计划风险等级

def test_compiled_write_risk_string_is_parsed_not_truthy():
    """YAML 里 write_risk 是 "read"/"write"，不能一律按字符串非空转成 True。"""
    from core.case_execution import build_plan_from_case

    def build(risk):
        return build_plan_from_case({
            "schema_version": 2,
            "case_id": f"T-{risk}",
            "steps": [{"action": "page", "target": "https://example.test/list"}],
            "oracles": [],
            "write_risk": risk,
        })

    assert build("read").write_risk is False
    assert build("write").write_risk is True
    assert build("delete").write_risk is True
    assert build(True).write_risk is True
    assert build(None).write_risk is False
    assert build("").write_risk is False


# ------------------------------------------------- D5 表头不得冒充字段值

def test_field_value_equals_header_label_is_inconclusive():
    """列表页表头「成本测算编号」不是字段控件:不得把它绑到相邻表头「状态」。

    回归:GEN-06 的 follow::*[1] 兜底把 <th>成本测算编号</th> 与
    <th>状态</th> 绑成一对,actual="状态"。定位不到字段值 → INCONCLUSIVE。
    """
    html = ("<table><thead><tr><th>成本测算编号</th><th>状态</th></tr></thead>"
            "<tbody><tr><td>CREQ2026120900015</td><td>待审批</td></tr></tbody></table>")
    with _page(html) as page:
        result = evaluate_oracle(
            page, {"kind": "field_value_equals",
                   "value": "成本测算编号", "expected": "状态"})
    assert result["passed"] is not True, result


def test_field_value_equals_table_cell_reads_next_cell_only():
    """正文单元格「名称 | abc」应按同一行的下一个 td 取值。"""
    html = "<table><tbody><tr><td>名称</td><td>abc</td></tr></tbody></table>"
    with _page(html) as page:
        result = evaluate_oracle(
            page, {"kind": "field_value_equals",
                   "value": "名称", "expected": "abc"})
    assert result["passed"] is True, result
    assert result["actual"] == "abc", result


def test_field_value_equals_does_not_cross_table_row_boundary():
    """行尾单元格不能跨行去取下一行的第一个单元格。"""
    html = ("<table><tbody><tr><td>名称</td></tr>"
            "<tr><td>别的行</td></tr></tbody></table>")
    with _page(html) as page:
        result = evaluate_oracle(
            page, {"kind": "field_value_equals",
                   "value": "名称", "expected": "别的行"})
    assert result["passed"] is not True, result
