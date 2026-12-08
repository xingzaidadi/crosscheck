"""P5 定位健壮性：scope helper(dialog/form_item/table_row/dropdown)、
HiUI 语义定位候选、点击同义词自愈与 healed 标记。"""
from __future__ import annotations

import contextlib

from core import ui_scope
from core.ui_agent.recovery import recover_and_click


@contextlib.contextmanager
def _page(html: str):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(
                f"<!doctype html><html><head><meta charset=utf-8></head>"
                f"<body>{html}</body></html>")
            yield page
        finally:
            browser.close()


TABLE = """
<table>
  <thead><tr><th>组织</th><th>处理人</th><th>状态</th></tr></thead>
  <tbody>
    <tr><td>自动化测试部-P2</td><td>刘四星</td><td>启用</td></tr>
    <tr><td>自动化测试部-P2</td><td>张三</td><td>停用</td></tr>
    <tr><td>财务部</td><td>李四</td><td>启用</td></tr>
  </tbody>
</table>
"""


# ── form_item ──────────────────────────────────────────────────────
def test_form_item_finds_hiui_container_by_label():
    with _page("<div class='hi-v5-form-item'><label>估算名称</label>"
               "<input value='A'></div>") as page:
        node = ui_scope.form_item(page, "估算名称")
        assert node is not None
        assert node.locator("input").count() == 1
    with _page("<p>没有表单</p>") as page:
        assert ui_scope.form_item(page, "估算名称") is None


# ── dialog ─────────────────────────────────────────────────────────
def test_dialog_returns_last_visible_container():
    with _page("<div role='dialog' id='d1'>一</div>"
               "<div class='hi-v5-drawer' id='d2'>二</div>") as page:
        node = ui_scope.dialog(page)
        assert node is not None
        assert node.get_attribute("id") == "d2"
    with _page("<div role='dialog' style='display:none'>隐藏</div>"
               "<p>正文</p>") as page:
        assert ui_scope.dialog(page) is None


# ── table_row ──────────────────────────────────────────────────────
def test_table_row_matches_text_columns_and_all_of():
    with _page(TABLE) as page:
        row = ui_scope.table_row(page, row_text="自动化测试部-P2",
                                 columns={"状态": "停用"})
        assert row is not None
        assert "张三" in row.inner_text()
        assert ui_scope.table_row(page, row_text="自动化测试部-P2",
                                  all_of=["李四"]) is None
        assert ui_scope.table_row(page, row_text="不存在") is None
    with _page("<p>没有表格</p>") as page:
        assert ui_scope.table_row(page, row_text="x") is None


# ── dropdown ───────────────────────────────────────────────────────
def test_dropdown_returns_last_visible_popper():
    with _page("<div class='hi-v5-select__popper'>甲</div>"
               "<div class='hi-v5-select__popper' id='last'>乙</div>"
               "<div role='listbox' style='display:none'>隐藏</div>") as page:
        node = ui_scope.dropdown(page)
        assert node is not None
        assert node.get_attribute("id") == "last"
    with _page("<p>没有弹层</p>") as page:
        assert ui_scope.dropdown(page) is None


# ── 点击同义词自愈 ─────────────────────────────────────────────────
def test_recover_and_click_heals_synonym_and_reports_it():
    with _page("<button id='q' onclick=\"window.hit='query'\">查询</button>") as page:
        result = recover_and_click(page, "搜索")
        assert result["ok"] is True
        assert result["strategy"] == "synonym"
        assert result["healed"] == {"from": "搜索", "to": "查询"}
        assert page.evaluate("window.hit") == "query"


def test_recover_and_click_without_synonym_still_fails_clearly():
    with _page("<p>无关内容</p>") as page:
        result = recover_and_click(page, "搜索")
        assert result["ok"] is False
        assert "unable to locate" in result["error"]
        assert "healed" not in result


def test_recover_and_click_uses_hiui_button_class():
    # 组件库图标按钮只有 aria-label 契约、没有可命中的可见文案:
    # 靠 hi-v5 语义定位候选优先命中,而不是退到最后的 title/aria 模糊兜底。
    # 图标尺寸由组件样式表给出,夹具用内联样式还原（零尺寸元素不可真实点击）。
    with _page("<div class='hi-v5-btn' id='hi' aria-label='导出' "
               "style='display:inline-flex;width:32px;height:32px' "
               "onclick=\"window.hit='hi'\"><i></i></div>") as page:
        result = recover_and_click(page, "导出")
        assert result["ok"] is True
        assert result["strategy"].startswith("hi_")
        assert page.evaluate("window.hit") == "hi"


# ── 动作层直接用 scope helper ──────────────────────────────────────
def test_runtime_row_records_healed_click():
    from core.ui_agent.runtime import _click_row_update
    healed = {"from": "搜索", "to": "查询"}
    row = _click_row_update({"step": 1},
                            {"ok": True, "strategy": "synonym", "healed": healed})
    assert row["ok"] is True
    assert row["strategy"] == "synonym"
    assert row["healed"] == healed
    failed = _click_row_update({}, {"ok": False, "strategy": "exhausted", "error": "boom"})
    assert failed["error"] == "boom"
    assert "healed" not in failed


def test_dialog_click_prefers_dialog_scope():
    from core.ui_actions import _dialog_click
    html = ("<button onclick=\"window.hit='page'\">确定</button>"
            "<div role='dialog'><button onclick=\"window.hit='dialog'\">确定</button></div>")
    with _page(html) as page:
        _dialog_click(page, "确定")
        assert page.evaluate("window.hit") == "dialog"


def test_row_click_uses_table_row_scope():
    from core.ui_actions import _row_click
    html = TABLE.replace(
        "<td>停用</td>",
        "<td>停用 <button onclick=\"window.hit='zhang'\">删除</button></td>")
    with _page(html) as page:
        _row_click(page, {"row_text": "张三", "text": "删除"})
        assert page.evaluate("window.hit") == "zhang"
