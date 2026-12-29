"""观察器:弹框自身带大表格时,弹框内的操作按钮仍须保留在 200 条控件上限之内。

W01 真跑(2026-12-29)暴露的缺口:点「新建」后弹框内有 40 行可选模板,每行 5 个
控件(label/input checkbox + 3 个 role=ellipsis-tooltip 文本块),弹框自身就吃满
slice(0, 200),弹框 footer 的「取消/确定」被截掉 → 规划器找不到目标只能 blocked。
修复原则(纯通用):弹框内非表格区域(头/表单/底部按钮)优先于弹框内表格行内容,
表格行内容仍优先于背景页控件,且自身也保留在上限之内。
"""
from __future__ import annotations

from core.ui_agent.capabilities import semantic_map
from core.ui_agent.observer import observe
from core.ui_agent.planner import ObservationPlanner


def _dialog_with_big_table_html(rows: int = 40, bg_rows: int = 40) -> str:
    table_rows = "".join(
        f'<tr><td><label role="checkbox"><input type="checkbox"></label></td>'
        f'<td><div role="ellipsis-tooltip"><span>分类{i}</span></div></td>'
        f'<td><div role="ellipsis-tooltip"><span>模板A{i}</span></div></td>'
        f'<td><div role="ellipsis-tooltip"><span>模板B{i}</span></div></td></tr>'
        for i in range(rows)
    )
    bg_rows_html = "".join(
        f'<tr role="row"><td><div role="ellipsis-tooltip"><span>记录{i}</span></div></td>'
        f'<td><button type="button" role="button">查看</button></td>'
        f'<td><button type="button" role="button">编辑</button></td></tr>'
        for i in range(bg_rows)
    )
    return f"""
<div class="page">
  <table role="grid"><tbody>{bg_rows_html}</tbody></table>
</div>
<div class="hi-v5-modal" role="dialog" aria-modal="true">
  <header>
    <div class="hi-v5-modal__title">选择数据</div>
    <button role="icon-button" type="button"><svg role="icon"></svg></button>
  </header>
  <main>
    <div role="picker">请选择采购品类</div>
    <input placeholder="请输入报价模板名称">
    <button role="button" type="button">搜索</button>
    <button role="button" type="button">重置</button>
    <table class="hi-v5-table"><tbody>{table_rows}</tbody></table>
  </main>
  <footer class="hi-v5-modal__footer">
    <button role="button" type="button">取消</button>
    <button role="button" type="button">确定</button>
  </footer>
</div>
"""


def _load_page(html: str):
    from playwright.sync_api import sync_playwright

    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(
        "<!doctype html><html><head><meta charset=utf-8></head>"
        f"<body>{html}</body></html>"
    )
    return playwright, browser, page


def test_dialog_footer_action_stays_in_observation_when_dialog_table_is_large():
    playwright, browser, page = _load_page(_dialog_with_big_table_html())
    try:
        observation = observe(page)
        names = [item["name"] for item in semantic_map(observation)["controls"]]
        assert "确定" in names, (len(names), names[-10:])
        assert "取消" in names, (len(names), names[-10:])
        # 弹框内的表单/搜索控件也不能被表格行挤掉。
        assert "搜索" in names, (len(names), names[-10:])
    finally:
        browser.close()
        playwright.stop()


def test_dialog_action_controls_rank_ahead_of_dialog_table_rows_and_background():
    playwright, browser, page = _load_page(_dialog_with_big_table_html())
    try:
        observation = observe(page)
        names = [item["name"] for item in semantic_map(observation)["controls"]]
        assert "模板A0" in names, names[:30]
        assert names.index("确定") < names.index("模板A0"), names[:30]
        assert names.index("搜索") < names.index("模板A0"), names[:30]
        # 背景页控件若仍在观察范围内,必须排在弹框操作按钮之后。
        assert "查看" not in names or names.index("确定") < names.index("查看"), names[-30:]
    finally:
        browser.close()
        playwright.stop()


def test_planner_executes_dialog_confirm_click_under_large_dialog_table():
    playwright, browser, page = _load_page(_dialog_with_big_table_html())
    try:
        observation = observe(page)
        planner = ObservationPlanner("选择模板后确定", [{"action": "click", "text": "确定"}])
        decision = planner.decide(observation)
        assert decision.kind == "execute", decision
        assert decision.action == {"action": "click", "text": "确定"}, decision.action
    finally:
        browser.close()
        playwright.stop()
