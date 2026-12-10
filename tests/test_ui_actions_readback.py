"""输入动作回读验证:成功 / 不一致 / 不可读三态,以及 check_cascader。

背景:replay 过去只以「动作不抛异常」判成功,选择类动作点偏、级联没生效、
网格没落值都会假绿。本文件锁定:

* verified     控件值可读且与期望一致
* mismatch     控件值可读但与期望不一致 → replay 必须 ok=False
* unverifiable 控件不暴露可读值 → 诚实标记,不伪造通过也不误判失败

跑:python -m pytest tests/test_ui_actions_readback.py(需 Playwright Chromium)
"""
from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import ui_readback  # noqa: E402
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


def test_text_verified_and_mismatch():
    html = "<div class='form-item'><span class='label'>描述</span><input id=d></div>"
    with _page(html) as page:
        good = replay(page, [{"action": "text", "label": "描述", "value": "订单 A"}])[0]
        assert good["ok"] is True and good["readback"] == "verified", good
        # 写入后页面被脚本改写 → 回读必须发现不一致
        page.evaluate("document.getElementById('d').value='被改掉了'")
        status, got = ui_readback.readback(
            page, {"action": "text", "label": "描述", "value": "订单 A"})
        assert status == "mismatch" and "被改掉了" in got


def test_date_equivalent_format_verified():
    html = "<div class='form-item'><span class='label'>日期</span><input id=dt></div>"
    with _page(html) as page:
        page.evaluate("document.getElementById('dt').value='2026/11/20'")
        status, _got = ui_readback.readback(
            page, {"action": "date", "label": "日期", "value": "2026-11-20"})
        assert status == "verified"


def test_select_native_verified_and_mismatch():
    html = ("<div class='form-item'><span class='label'>币种</span><select id=cur>"
            "<option>人民币</option><option>美元</option></select></div>")
    with _page(html) as page:
        ok = replay(page, [{"action": "select", "label": "币种", "value": "美元"}])[0]
        assert ok["ok"] is True and ok["readback"] == "verified", ok
        status, got = ui_readback.readback(
            page, {"action": "select", "label": "币种", "value": "人民币"})
        assert status == "mismatch" and "美元" in got


def test_custom_select_without_trigger_update_fails():
    html = ("<div class='form-item' id=fi onclick=\"document.getElementById('menu').style.display='block'\">"
            "<span class='label'>状态</span><span>请选择</span></div>"
            "<div id=menu style='display:none'><div id=opt>通过</div></div>"
            "<script>document.getElementById('opt').onclick=()=>{};</script>")
    with _page(html) as page:
        result = replay(page, [{"action": "select", "label": "状态", "value": "通过"}])[0]
        assert result["ok"] is False
        assert "readback mismatch" in result["error"], result


def test_custom_select_with_trigger_update_passes():
    html = ("<div class='form-item' id=fi onclick=\"document.getElementById('menu').style.display='block'\">"
            "<span class='label'>状态</span><span id=trigger>请选择</span></div>"
            "<div id=menu style='display:none'><div id=opt>通过</div></div>"
            "<script>document.getElementById('opt').onclick=()=>"
            "document.getElementById('trigger').innerText='通过';</script>")
    with _page(html) as page:
        result = replay(page, [{"action": "select", "label": "状态", "value": "通过"}])[0]
        assert result["ok"] is True and result["readback"] == "verified", result


def test_search_select_verified_and_mismatch():
    html = ("<input id=trigger placeholder='选择供应商'>"
            "<div class='fn-search-select-overlay' style='display:none'>"
            "<input id=search><div class=option id=o1>甲供应商 ABC</div>"
            "<div class=option id=o2>乙供应商 XYZ</div></div>"
            "<script>document.getElementById('trigger').onclick=()=>"
            "document.querySelector('.fn-search-select-overlay').style.display='block';"
            "document.getElementById('o2').onclick=()=>"
            "document.getElementById('trigger').value='乙供应商 XYZ';</script>")
    with _page(html) as page:
        ok = replay(page, [{"action": "search_select", "label": "供应商", "value": "乙供应商"}])[0]
        assert ok["ok"] is True and ok["readback"] == "verified", ok
        status, _got = ui_readback.readback(
            page, {"action": "search_select", "label": "供应商", "value": "甲供应商"})
        assert status == "mismatch"


def test_search_select_without_value_is_unverifiable():
    html = ("<input id=trigger placeholder='选择供应商'>"
            "<div class='fn-search-select-overlay' style='display:none'>"
            "<div class=option>甲供应商</div></div>"
            "<script>document.getElementById('trigger').onclick=()=>"
            "document.querySelector('.fn-search-select-overlay').style.display='block';</script>")
    with _page(html) as page:
        ok = replay(page, [{"action": "search_select", "label": "供应商"}])[0]
        assert ok["ok"] is True and ok["readback"] == "unverifiable", ok


def test_cascader_verified_and_mismatch():
    html = ("<div class='form-item' id=fi><span class='label'>类目</span>"
            "<span id=trigger>请选择</span></div>"
            "<div id=panel style='display:none'><div class=option id=a>一级</div>"
            "<div class=option id=b>二级</div></div>"
            "<script>document.getElementById('fi').onclick=()=>"
            "document.getElementById('panel').style.display='block';"
            "['a','b'].forEach(id=>document.getElementById(id).onclick=()=>"
            "document.getElementById('trigger').innerText+=document.getElementById(id).innerText);"
            "</script>")
    with _page(html) as page:
        ok = replay(page, [{"action": "cascader", "label": "类目",
                            "path": ["一级", "二级"]}])[0]
        assert ok["ok"] is True and ok["readback"] == "verified", ok
        status, _got = ui_readback.readback(
            page, {"action": "cascader", "label": "类目", "path": ["一级", "三级"]})
        assert status == "mismatch"


def test_cascader_without_trigger_update_fails():
    html = ("<div class='form-item' id=fi onclick=\"document.getElementById('panel').style.display='block'\">"
            "<span class='label'>类目</span><span>请选择</span></div>"
            "<div id=panel style='display:none'><div>一级</div></div>")
    with _page(html) as page:
        result = replay(page, [{"action": "cascader", "label": "类目", "path": ["一级"]}])[0]
        assert result["ok"] is False and "readback mismatch" in result["error"], result


def test_radio_verified_mismatch_unverifiable():
    html = ("<div class='form-item'><span class='label'>类型</span>"
            "<label><input type=radio name=t id=r1 checked>工商风险</label>"
            "<label><input type=radio name=t id=r2>税务风险</label></div>")
    with _page(html) as page:
        ok = replay(page, [{"action": "radio", "label": "类型", "value": "工商风险"}])[0]
        assert ok["ok"] is True and ok["readback"] == "verified", ok
        status, _got = ui_readback.readback(
            page, {"action": "radio", "label": "类型", "value": "税务风险"})
        assert status == "mismatch"
        # 只有文案、没有可判定 checked 的载体 → 不可读
        page.evaluate("document.getElementById('r1').remove()")
        page.evaluate("document.getElementById('r2').remove()")
        status, _got = ui_readback.readback(
            page, {"action": "radio", "label": "类型", "value": "工商风险"})
        assert status == "unverifiable"


def test_grid_cell_readback_and_portal_editor():
    html = ("<table><thead><tr><th>单价</th></tr></thead><tbody>"
            "<tr><td><input id=price></td></tr></tbody></table>"
            "<input id=portal>")
    with _page(html) as page:
        ok = replay(page, [{"action": "grid_cell", "column": "单价", "value": "25"}])[0]
        assert ok["ok"] is True and ok["readback"] == "verified", ok
        # 编辑器浮在格外(单元格内没有 input):聚焦中的页面级 input 也算回读证据
        page.evaluate("document.getElementById('price').remove()")
        page.locator("#portal").focus()
        status, got = ui_readback.readback(
            page, {"action": "grid_cell", "column": "单价", "value": "9"})
        page.locator("#portal").fill("9")
        status, got = ui_readback.readback(
            page, {"action": "grid_cell", "column": "单价", "value": "9"})
        assert status == "verified" and "9" in got


def test_grid_cell_mismatch_when_value_not_committed():
    html = ("<table><thead><tr><th>数量</th></tr></thead><tbody>"
            "<tr><td id=cell>1</td></tr></tbody></table>")
    with _page(html) as page:
        status, got = ui_readback.readback(
            page, {"action": "grid_cell", "column": "数量", "value": "9"})
        assert status == "mismatch", got


def test_upload_readback(tmp_path: Path):
    source = tmp_path / "对账单.xlsx"
    source.write_bytes(b"PK\x03\x04demo")
    html = "<div class='form-item'><span class='label'>附件</span><input type=file id=f></div>"
    with _page(html) as page:
        ok = replay(page, [{"action": "upload", "label": "附件", "path": str(source)}])[0]
        assert ok["ok"] is True and ok["readback"] == "verified", ok
        wrong = tmp_path / "别的文件.xlsx"
        status, got = ui_readback.readback(
            page, {"action": "upload", "label": "附件", "path": str(wrong)})
        assert status == "mismatch" and "对账单" in got


def test_check_uncheck_readback():
    html = ("<div class='form-item'><span class='label'>同意</span>"
            "<input type=checkbox id=agree></div>")
    with _page(html) as page:
        ok = replay(page, [{"action": "check", "label": "同意"}])[0]
        assert ok["ok"] is True and ok["readback"] == "verified", ok
        status, _got = ui_readback.readback(page, {"action": "uncheck", "label": "同意"})
        assert status == "mismatch"


def test_check_cascader_checks_leaf_box():
    html = ("<div class='form-item' id=cc onclick=\"document.getElementById('ccPanel').style.display='block'\">"
            "<span class='label'>地区</span><span>请选择</span></div>"
            "<div id=ccPanel class=popper style='display:none'><ul>"
            "<li class=option onclick=\"document.getElementById('lv2').style.display='block'\">浙江</li></ul>"
            "<ul id=lv2 style='display:none'><li class=option>杭州 <input type=checkbox id=hz></li></ul>"
            "</div>"
            "<script>document.getElementById('hz').onclick=e=>e.stopPropagation();</script>")
    with _page(html) as page:
        result = replay(page, [{"action": "check_cascader", "label": "地区",
                                "path": ["浙江", "杭州"]}])[0]
        assert result["ok"] is True, result
        assert page.locator("#hz").is_checked()


def test_check_cascader_unverifiable_without_checkbox():
    html = ("<div class='form-item' id=cc onclick=\"document.getElementById('p').style.display='block'\">"
            "<span class='label'>地区</span><span>请选择</span></div>"
            "<div id=p class=popper style='display:none'><ul>"
            "<li class=option>浙江</li></ul></div>")
    with _page(html) as page:
        result = replay(page, [{"action": "check_cascader", "label": "地区", "path": ["浙江"]}])[0]
        assert result["ok"] is True and result["readback"] == "unverifiable", result


def test_custom_select_hidden_value_verified():
    """封装下拉只回填隐藏域、触发器文本还是"请选择":直读隐藏值应判 verified。"""
    html = ("<div class='form-item' id=fi onclick=\"document.getElementById('menu').style.display='block'\">"
            "<span class='label'>状态</span><span>请选择</span><input type=hidden id=hv></div>"
            "<div id=menu style='display:none'><div id=opt>通过</div></div>"
            "<script>document.getElementById('opt').onclick=()=>"
            "document.getElementById('hv').value='通过';</script>")
    with _page(html) as page:
        result = replay(page, [{"action": "select", "label": "状态", "value": "通过"}])[0]
        assert result["ok"] is True and result["readback"] == "verified", result
        status, _got = ui_readback.readback(
            page, {"action": "select", "label": "状态", "value": "驳回"})
        assert status == "mismatch"      # 隐藏值明确了不等于期望,仍是可判定失败


def test_cascader_hidden_json_verified():
    """级联只把路径 JSON 写进隐藏域:末级出现在隐藏值里即视为已生效。"""
    html = ("<div class='form-item' id=fi><span class='label'>类目</span>"
            "<span id=trigger>请选择</span><input type=hidden id=hv></div>"
            "<div id=panel style='display:none'><div class=option id=a>一级</div>"
            "<div class=option id=b>二级</div></div>"
            "<script>document.getElementById('fi').onclick=()=>"
            "document.getElementById('panel').style.display='block';"
            "['a','b'].forEach(id=>document.getElementById(id).onclick=()=>"
            "document.getElementById('hv').value+=(document.getElementById('hv').value?',':'')"
            "+document.getElementById(id).innerText);</script>")
    with _page(html) as page:
        result = replay(page, [{"action": "cascader", "label": "类目",
                                "path": ["一级", "二级"]}])[0]
        assert result["ok"] is True and result["readback"] == "verified", result


def test_radio_without_checked_class_falls_back_to_hidden():
    """单选组件没有 checked 类/aria 状态,但隐藏域带当前值:直读隐藏值判 verified。"""
    html = ("<div class='form-item'><span class='label'>类型</span>"
            "<span>工商风险</span><span>税务风险</span>"
            "<input type=hidden id=hv value='通过'></div>")
    with _page(html) as page:
        status, got = ui_readback.readback(
            page, {"action": "radio", "label": "类型", "value": "通过"})
        assert status == "verified", got
