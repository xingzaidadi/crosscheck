"""
UI 结构化动作矩阵:core/ui_exec.execute_structured_action 与 is_redundant_click。

覆盖 open_first_record(配置选择器 / 行内取操作列 / 无详情控件退化)、select_first_row、
go_to_page、switch_tabs(显式标签 / page_model 配置 / 部分缺失)、prepare_filter、
未知动作、异常路径。每个点击都用 DOM 副作用核验"真的点到了对的那个",不只看 ok。

跑:python tests/test_ui_exec_actions_matrix.py(需本地已装 Playwright Chromium)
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

from core.ui_exec import execute_structured_action, is_redundant_click  # noqa: E402

_MARK = ("<div id=hit></div>"
         "<script>function hit(v){document.getElementById('hit').innerText=v;}</script>")


@contextlib.contextmanager
def _page(html: str):
    """每个用例独立起停 sync Playwright:两个模块同线程常驻驱动会互斥报错。"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(
                f"<!doctype html><html><head><meta charset=utf-8></head><body>{html}{_MARK}</body></html>")
            yield page
        finally:
            browser.close()


def _hit(page) -> str:
    return page.locator("#hit").inner_text()


def test_open_first_record_uses_configured_selector():
    with _page("<a class=rec onclick=\"hit('selector')\">R-1</a>") as page:
        result = execute_structured_action(page, {"action": "open_first_record"},
                                           {"selectors": {"record_link": "a.rec"}})
        assert result["ok"] is True and result["selector"] == "a.rec", result
        assert _hit(page) == "selector"


def test_open_first_record_prefers_last_detail_control_in_row():
    html = ("<table><thead><tr><th>编号</th><th>关联</th><th>操作</th></tr></thead><tbody>"
            "<tr><td>R-1</td><td><button onclick=\"hit('info')\">查看</button></td>"
            "<td><button onclick=\"hit('detail')\">查看</button></td></tr></tbody></table>")
    with _page(html) as page:
        result = execute_structured_action(page, {"action": "open_first_record", "column": "编号"})
        assert result["ok"] is True, result
        assert _hit(page) == "detail", "应点操作列(行尾)的查看,而不是关联信息列的查看"


def test_open_first_record_falls_back_to_first_cell():
    with _page("<table><tbody><tr><td onclick=\"hit('cell')\">R-1</td><td>x</td></tr></tbody></table>") as page:
        result = execute_structured_action(page, {"action": "open_first_record"})
        assert result["ok"] is True, result
        assert _hit(page) == "cell"


def test_select_first_row_and_go_to_page():
    html = ("<table><tbody><tr><td><input type=checkbox id=c1></td></tr>"
            "<tr><td><input type=checkbox></td></tr></tbody></table>"
            "<button onclick=\"hit('p1')\">1</button><button onclick=\"hit('p2')\">2</button>")
    with _page(html) as page:
        assert execute_structured_action(page, {"action": "select_first_row"})["ok"] is True
        assert page.locator("#c1").is_checked()
        assert execute_structured_action(page, {"action": "go_to_page", "page": 2})["ok"] is True
        assert _hit(page) == "p2"


def _checkbox_rows(*names: str) -> str:
    """模拟 migou 组件库表格:input 被 aria-hidden 且不渲染,可见框是 label。"""
    cells = ""
    for index, name in enumerate(names, 1):
        cells += (
            "<tr><td><input type=checkbox aria-hidden=true style='display:none'></td>"
            f"<td><label role=checkbox style='display:inline-block;width:16px;height:16px;"
            f"background:#ccc' onclick=\"hit('label{index}')\"></label></td>"
            f"<td>{name}</td></tr>")
    return f"<table><tbody><tr><td></td></tr>{cells}</tbody></table>"


def test_select_first_row_clicks_visible_checkbox_label_over_hidden_input():
    # 点 aria-hidden 的 input 在真机上必然超时;可见的是 label[role=checkbox]。
    with _page(_checkbox_rows("模板A", "模板B")) as page:
        result = execute_structured_action(page, {"action": "select_first_row"})
        assert result["ok"] is True, result
        assert _hit(page) == "label1"


def test_select_first_row_falls_back_to_hi_v5_checkbox_class():
    html = ("<table><tbody><tr>"
            "<td><input type=checkbox aria-hidden=true style='display:none'></td>"
            "<td><span class=hi-v5-checkbox style='display:inline-block;width:16px;height:16px;"
            "background:#ccc' onclick=\"hit('class-box')\"></span></td><td>模板A</td>"
            "</tr></tbody></table>")
    with _page(html) as page:
        result = execute_structured_action(page, {"action": "select_first_row"})
        assert result["ok"] is True, result
        assert _hit(page) == "class-box"


def test_select_row_clicks_visible_checkbox_label_over_hidden_input():
    with _page(_checkbox_rows("模板A", "模板B")) as page:
        result = execute_structured_action(page, {"action": "select_row", "text": "模板B"})
        assert result["ok"] is True, result
        assert _hit(page) == "label2"


def test_select_first_row_waits_for_async_dialog_rows():
    # 真机点「新建」后弹窗先出现,表格数据异步 1 秒才到;立刻扫描会误判"没有行"。
    html = ("<div role=dialog style='display:block;width:400px;height:200px'>"
            "<table><tbody id=tb><tr><td></td></tr></tbody></table></div>"
            "<script>setTimeout(function(){document.getElementById('tb').insertAdjacentHTML("
            "'beforeend',\"<tr><td><input type=checkbox aria-hidden=true style='display:none'></td>"
            "<td><label role=checkbox style='display:inline-block;width:16px;height:16px;"
            "background:#ccc' onclick=\\\"hit('late')\\\"></label></td><td>模板A</td></tr>\");},900);"
            "</script>")
    with _page(html) as page:
        result = execute_structured_action(page, {"action": "select_first_row"})
        assert result["ok"] is True, result
        assert _hit(page) == "late"


def test_switch_tabs_reports_missing_labels_as_inconclusive():
    html = ("<div role=tablist><div role=tab onclick=\"hit('A')\">全部</div>"
            "<button onclick=\"hit('B')\">待处理</button></div>")
    with _page(html) as page:
        result = execute_structured_action(
            page, {"action": "switch_tabs", "labels": ["全部", "待处理", "已归档"]})
        assert result["ok"] is None, result
        assert [item["clicked"] for item in result["actual"]] == [True, True, False]
        assert "已归档" in result["error"]
        assert _hit(page) == "B"


def test_switch_tabs_reads_labels_from_page_model():
    with _page("<span onclick=\"hit('X')\">甲</span><span onclick=\"hit('Y')\">乙</span>") as page:
        result = execute_structured_action(page, {"action": "switch_tabs"},
                                           {"selectors": {"mode_tabs": "text=甲, text=乙"}})
        assert result["ok"] is True, result
        assert _hit(page) == "Y"


def test_prepare_filter_unknown_and_error_paths():
    with _page("<p>空页面</p>") as page:
        assert execute_structured_action(page, {"action": "prepare_filter"})["ok"] is None
        unknown = execute_structured_action(page, {"action": "teleport"})
        assert unknown["ok"] is None and "不支持" in unknown["error"]
        # 找不到页码按钮 → 点击超时 → ok=False 且带错误信息,不抛出
        failed = execute_structured_action(page, {"action": "go_to_page", "page": 9})
        assert failed["ok"] is False and failed["error"], failed


def test_is_redundant_click():
    structured = [{"action": "switch_tabs", "labels": ["全部", " 待处理 "]}]
    assert is_redundant_click({"action": "click", "text": "待处理"}, structured) is True
    assert is_redundant_click({"action": "click", "text": "导出"}, structured) is False
    assert is_redundant_click({"action": "switch_tabs", "labels": ["全部"]}, structured) is False
    assert is_redundant_click({"action": "click", "text": "全部"}, []) is False


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— execute_structured_action {len(tests)} 组动作分支")


if __name__ == "__main__":
    main()


def test_go_to_page_clicks_pagination_list_item():
    """组件库分页页码是 <li>(hi-v5-pagination),不是 role=button;按文本在分页容器内点。"""
    html = ("<div role=pagination class='hi-v5-pagination'><div>共 24 条</div><ul>"
            "<li onclick=\"hit('p1')\">1</li>"
            "<li onclick=\"hit('p2')\">2</li></ul><span>20 条/页</span></div>")
    with _page(html) as page:
        result = execute_structured_action(page, {"action": "go_to_page", "page": 2})
        assert result["ok"] is True, result
        assert _hit(page) == "p2"
