"""
语义动作回放的分支矩阵:core/ui_actions.replay 里此前无测试的动作与失败路径。

已有 test_ui_actions 只跑通 text/select/cascader/grid_cell/date 的成功路径;
这里补 fill/upload/download/frame_click/frame_fill/press/hover/check/uncheck/
wait_for/scroll/assert_visible/wait_ms/未知动作,以及各类失败兜底。
断言都以 DOM 副作用或 ok/error 为依据,不只看不抛异常。

跑:python tests/test_ui_actions_branches.py(需本地已装 Playwright Chromium)
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_actions import replay  # noqa: E402


@contextlib.contextmanager
def _page(html: str):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(
                f"<!doctype html><html><head><meta charset=utf-8></head><body>{html}</body></html>")
            yield page
        finally:
            browser.close()


def test_fill_by_placeholder_and_selector():
    html = "<input id=q placeholder='请输入关键字'><input id=kw>"
    with _page(html) as page:
        result = replay(page, [{"action": "fill", "placeholder": "关键字", "value": "订单"},
                               {"action": "fill", "selector": "#kw", "value": "abc"}])
        assert all(item["ok"] for item in result), result
        assert page.locator("#q").input_value() == "订单"
        assert page.locator("#kw").input_value() == "abc"


def test_press_hover_scroll_wait_and_visibility():
    html = ("<input id=k><div id=tip>提示</div>"
            "<div style='height:2000px'></div><div id=foot>底部</div>")
    with _page(html) as page:
        result = replay(page, [
            {"action": "press", "selector": "#k", "key": "Enter"},
            {"action": "hover", "text": "提示"},
            {"action": "scroll", "selector": "#foot"},
            {"action": "wait_for", "text": "底部", "timeout_ms": 1000},
            {"action": "assert_visible", "selector": "#foot", "timeout_ms": 1000},
            {"action": "wait_ms", "ms": 60},
        ])
        assert all(item["ok"] for item in result), result
        assert result[5]["action"] == "wait_ms"


def test_wait_and_visibility_fail_loudly():
    with _page("<p>只有这段</p>") as page:
        result = replay(page, [
            {"action": "wait_for", "text": "不存在的文案", "timeout_ms": 600},
            {"action": "assert_visible", "selector": "#missing", "timeout_ms": 600},
        ])
        assert [item["ok"] for item in result] == [False, False], result
        assert "Timeout" in result[0]["error"] or "timeout" in result[0]["error"].lower()


def test_check_and_uncheck():
    html = ("<div class='form-item'><span class='label'>同意</span>"
            "<input type=checkbox id=agree></div>")
    with _page(html) as page:
        assert replay(page, [{"action": "check", "label": "同意"}])[0]["ok"] is True
        assert page.locator("#agree").is_checked()
        assert replay(page, [{"action": "uncheck", "label": "同意"}])[0]["ok"] is True
        assert not page.locator("#agree").is_checked()
        missing = replay(page, [{"action": "check", "label": "不存在"}])[0]
        assert missing["ok"] is False and "找不到复选框" in missing["error"]


def test_select_custom_dropdown_and_missing_label():
    html = ("<div class='form-item' id=fi onclick=\"document.getElementById('menu').style.display='block'\">"
            "<span class='label'>状态</span><span id=trigger>请选择</span></div>"
            "<div id=menu style='display:none'><div onclick=\"document.getElementById('picked').innerText='通过'\">通过</div></div>"
            "<div id=picked></div>")
    with _page(html) as page:
        ok = replay(page, [{"action": "select", "label": "状态", "value": "通过"}])[0]
        assert ok["ok"] is True, ok
        assert page.locator("#picked").inner_text() == "通过"
        missing = replay(page, [{"action": "select", "label": "不存在", "value": "x"}])[0]
        assert missing["ok"] is False


def test_select_prefers_dropdown_option_over_table_cell():
    """自定义下拉选项挂在 body 级 popper,且选项文本与表格单元格同名时,
    必须点弹层里的选项,不能点到表格单元格(供应商风险-处理状态的真实场景)。"""
    html = ("<table><tbody><tr><td>风险关闭</td><td>2026-12-11</td></tr></tbody></table>"
            "<div class='form-item' id=fi onclick=\"document.getElementById('pop').style.display='block'\">"
            "<span class='label'>处理状态</span><span>请选择</span></div>"
            "<div class='picker__popper' id=pop style='display:none'>"
            "<div role='option' onclick=\"document.getElementById('picked').innerText='风险监控'\">风险监控</div>"
            "<div role='option' onclick=\"document.getElementById('picked').innerText='风险关闭'\">风险关闭</div></div>"
            "<div id=picked></div>")
    with _page(html) as page:
        ok = replay(page, [{"action": "select", "label": "处理状态", "value": "风险关闭"}])[0]
        assert ok["ok"] is True, ok
        assert page.locator("#picked").inner_text() == "风险关闭"


def test_select_fails_instead_of_clicking_table_cell_when_option_missing():
    """弹层已展开但选项里没有目标值:应失败,不能退回点页面上的同名表格单元格。"""
    html = ("<table><tbody><tr><td>风险关闭</td></tr></tbody></table>"
            "<div class='form-item' id=fi onclick=\"document.getElementById('pop').style.display='block'\">"
            "<span class='label'>处理状态</span><span>请选择</span></div>"
            "<div class='picker__popper' id=pop style='display:none'>"
            "<div role='option' onclick=\"document.getElementById('picked').innerText='风险监控'\">风险监控</div></div>"
            "<div id=picked></div>")
    with _page(html) as page:
        res = replay(page, [{"action": "select", "label": "处理状态", "value": "风险关闭"}])[0]
        assert res["ok"] is False, res
        assert page.locator("#picked").inner_text() == ""


def test_select_skips_hidden_duplicate_form_item():
    """筛选抽屉的表单项常被预渲染在 DOM(隐藏副本):同标签有隐藏与可见两份时,
    必须操作可见的那份,否则点击会挂在隐藏项上超时(供应商风险-财务是否处理的真实场景)。"""
    html = ("<div class='form-item' style='display:none'><span class='label'>财务是否处理</span>"
            "<div role='picker'>请选择</div></div>"
            "<div class='hi-v5-drawer'><div class='hi-v5-form-item'>"
            "<span class='label'>财务是否处理</span>"
            "<div role='picker' onclick=\"document.getElementById('pop').style.display='block'\">全部</div>"
            "</div></div>"
            "<div class='hi-v5-popper__content' id=pop style='display:none'>"
            "<div class='hi-v5-select-option' onclick=\"document.getElementById('picked').innerText='否'\">否</div>"
            "</div><div id=picked></div>")
    with _page(html) as page:
        ok = replay(page, [{"action": "select", "label": "财务是否处理", "value": "否"}])[0]
        assert ok["ok"] is True, ok
        assert page.locator("#picked").inner_text() == "否"


def test_expand_row_uses_switcher_and_click_row_text_scopes():
    """行展开与行内按钮:expand_row 点表格行 switcher 展开子表;click 的 row_text
    把同名按钮限定到某一行的记录(履历页同名『处理/查看』的真实场景)。"""
    html = ("<table><thead><tr><th>名称</th><th>操作</th></tr></thead><tbody>"
            "<tr><td>甲</td><td><button class='hi-v5-table__switcher' "
            "onclick=\"document.getElementById('sub').style.display='table-row'\">+</button></td></tr>"
            "<tr id=sub style='display:none'><td>展开内容</td></tr>"
            "<tr><td>乙</td><td><button onclick=\"document.getElementById('picked').innerText='乙'\">处理</button></td></tr>"
            "</tbody></table><div id=picked></div>")
    with _page(html) as page:
        result = replay(page, [{"action": "expand_row"}])
        assert result[0]["ok"] is True, result
        assert page.locator("#sub").is_visible()
        clicked = replay(page, [{"action": "click", "text": "处理", "role": "button",
                                 "row_text": "乙"}])[0]
        assert clicked["ok"] is True, clicked
        assert page.locator("#picked").inner_text() == "乙"


def test_select_uses_picker_trigger_inside_form_item():
    """hi-v5 表单项里 label 与 picker 并列:必须点 role=picker,不能点表单项本身(label 会吃掉点击)。"""
    html = ("<div class='form-item'><span class='label'>处理状态</span>"
            "<div role='picker' onclick=\"document.getElementById('pop').style.display='block'\">请选择</div></div>"
            "<div class='hi-v5-picker__popper' id=pop style='display:none'>"
            "<div class='hi-v5-select-option' onclick=\"document.getElementById('picked').innerText='风险关闭'\">风险关闭</div></div>"
            "<div id=picked></div>")
    with _page(html) as page:
        ok = replay(page, [{"action": "select", "label": "处理状态", "value": "风险关闭"}])[0]
        assert ok["ok"] is True, ok
        assert page.locator("#picked").inner_text() == "风险关闭"


def test_search_select_picks_option():
    html = ("<input id=trigger placeholder='选择供应商'>"
            "<div class=fn-search-select-overlay style='display:none'>"
            "<input id=search><div class=option>甲供应商 ABC</div><div class=option>乙供应商 XYZ</div></div>"
            "<div id=picked></div>"
            "<script>document.getElementById('trigger').onclick=()=>"
            "document.querySelector('.fn-search-select-overlay').style.display='block';"
            "document.querySelectorAll('.option').forEach(o=>o.onclick=()=>"
            "document.getElementById('picked').innerText=o.innerText);</script>")
    with _page(html) as page:
        result = replay(page, [{"action": "search_select", "label": "供应商",
                                "value": "乙供应商"}])
        assert result[0]["ok"] is True, result
        assert "乙供应商" in page.locator("#picked").inner_text()


def test_grid_cell_missing_column_and_portal_editor():
    html = ("<table><thead><tr><th>数量</th></tr></thead><tbody>"
            "<tr><td onclick=\"document.getElementById('portal').focus()\">1</td></tr></tbody></table>"
            "<input id=portal>")
    with _page(html) as page:
        missing = replay(page, [{"action": "grid_cell", "column": "单价", "value": "5"}])[0]
        assert missing["ok"] is False and "找不到列" in missing["error"]
        # 单元格无内嵌编辑器 → 退回聚焦中的页面级 input
        page.locator("#portal").focus()
        ok = replay(page, [{"action": "grid_cell", "column": "数量", "value": "9"}])[0]
        assert ok["ok"] is True, ok
        assert page.locator("#portal").input_value() == "9"


def test_frame_click_and_fill():
    html = ("<iframe srcdoc=\"<button onclick=&quot;this.innerText='已点'&quot;>内层按钮</button>"
            "<input id=fin>\"></iframe>")
    with _page(html) as page:
        clicked = replay(page, [{"action": "frame_click", "frame": "iframe", "name": "内层按钮"}])[0]
        assert clicked["ok"] is True, clicked
        filled = replay(page, [{"action": "frame_fill", "frame": "iframe", "selector": "#fin",
                                "value": "F1"}])[0]
        assert filled["ok"] is True, filled
        frame = page.frame_locator("iframe")
        assert frame.locator("button").inner_text() == "已点"
        assert frame.locator("#fin").input_value() == "F1"


def test_upload_by_label_and_missing_file(tmp_path: Path):
    html = ("<div class='form-item'><span class='label'>附件</span>"
            "<input type=file id=f></div>")
    source = tmp_path / "a.txt"
    source.write_text("hello", encoding="utf-8")
    with _page(html) as page:
        ok = replay(page, [{"action": "upload", "label": "附件", "path": str(source)}])[0]
        assert ok["ok"] is True, ok
        assert ok["sha256"] == hashlib.sha256(b"hello").hexdigest()
        assert page.locator("#f").evaluate("el => el.files.length") == 1
    with _page(html) as page:
        missing = replay(page, [{"action": "upload", "label": "附件",
                                 "path": str(tmp_path / "nope.txt")}])[0]
        assert missing["ok"] is False and "nope.txt" in missing["error"]


def test_download_real_browser_and_name_mismatch(tmp_path: Path):
    html = "<a id=dl download='report.txt' href='data:text/plain,hello'>下载</a>"
    with _page(html) as page:
        ok = replay(page, [{"action": "download", "text": "下载", "output_dir": str(tmp_path),
                            "expected_name": "report.txt", "min_size": 1}])[0]
        assert ok["ok"] is True, ok
        assert (tmp_path / "report.txt").read_text(encoding="utf-8") == "hello"
        bad = replay(page, [{"action": "download", "text": "下载", "output_dir": str(tmp_path),
                             "expected_name": "other.txt"}])[0]
        assert bad["ok"] is False and "filename" in bad["error"]


def test_click_role_prefers_row_button_over_same_named_header():
    """表头列名与行内按钮同名（供应商风险-状态履历）：带 role=button 时
    必须点按钮，不能点无交互的表头单元格。"""
    html = ("<table><thead><tr><th>状态履历</th></tr></thead><tbody>"
            "<tr><td><button onclick=\"document.getElementById('hit').innerText='btn'\">状态履历</button></td></tr>"
            "</tbody></table><div id=hit></div>")
    with _page(html) as page:
        result = replay(page, [{"action": "click", "text": "状态履历", "role": "button"}])
        assert result[0]["ok"] is True, result
        assert page.locator("#hit").inner_text() == "btn"


def test_unknown_action_is_reported_not_raised():
    with _page("<p>x</p>") as page:
        result = replay(page, [{"action": "teleport"}, {"action": "click", "text": "x"}])
        assert result[0]["ok"] is False and "未知动作" in result[0]["error"]


def test_date_and_text_failure_paths():
    with _page("<p>x</p>") as page:
        assert replay(page, [{"action": "date", "label": "日期", "value": "2026-01-01"}])[0]["ok"] is False
        assert replay(page, [{"action": "text", "label": "字段", "value": "v"}])[0]["ok"] is False


def test_click_row_index_targets_the_nth_row():
    """row_index:同名行内按钮没有唯一文本时,按 0 起的行序号定位(第 2 行 = 1)。"""
    html = ("<table><thead><tr><th>名称</th><th>操作</th></tr></thead><tbody>"
            "<tr><td>甲</td><td><button onclick=\"document.getElementById('picked').innerText='甲'\">编辑</button></td></tr>"
            "<tr><td>乙</td><td><button onclick=\"document.getElementById('picked').innerText='乙'\">编辑</button></td></tr>"
            "<tr><td>丙</td><td><button onclick=\"document.getElementById('picked').innerText='丙'\">编辑</button></td></tr>"
            "</tbody></table><div id=picked></div>")
    with _page(html) as page:
        clicked = replay(page, [{"action": "click", "text": "编辑", "role": "button",
                                 "row_index": 1}])[0]
        assert clicked["ok"] is True, clicked
        assert page.locator("#picked").inner_text() == "乙"


def test_click_row_text_wins_over_row_index():
    """行文本比行号稳:同时给出时按 row_text 过滤,row_index 不再生效。"""
    html = ("<table><tbody>"
            "<tr><td>甲</td><td><button onclick=\"document.getElementById('picked').innerText='甲'\">编辑</button></td></tr>"
            "<tr><td>乙</td><td><button onclick=\"document.getElementById('picked').innerText='乙'\">编辑</button></td></tr>"
            "</tbody></table><div id=picked></div>")
    with _page(html) as page:
        clicked = replay(page, [{"action": "click", "text": "编辑", "role": "button",
                                 "row_text": "乙", "row_index": 0}])[0]
        assert clicked["ok"] is True, clicked
        assert page.locator("#picked").inner_text() == "乙"


def test_click_row_index_out_of_range_reports_row_count():
    """行号越界要报清楚:命中几行、想要第几行,而不是落到别的行点错按钮。"""
    html = ("<table><tbody>"
            "<tr><td>甲</td><td><button>编辑</button></td></tr>"
            "</tbody></table>")
    with _page(html) as page:
        result = replay(page, [{"action": "click", "text": "编辑", "row_index": 3}])[0]
        assert result["ok"] is False, result
        assert "3" in result["error"] and "1" in result["error"], result["error"]


def main():
    import tempfile
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    with tempfile.TemporaryDirectory() as tmp:
        for test in tests:
            if "tmp_path" in test.__code__.co_varnames[:test.__code__.co_argcount]:
                test(Path(tmp))
            else:
                test()
            print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— replay {len(tests)} 组动作分支")


if __name__ == "__main__":
    main()
