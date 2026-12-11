"""
自发现补洞:字段值解析(resolver)、自动填表(autofill)、文档口径索引(docs)。

这三个模块此前 0%/13% 覆盖,但它们是"自发现 → 填表"闭环的入口。
全部离线:pages 用 set_content,.docx 用最小合法 zip 现造。

跑:python tests/test_ui_discovery_gaps.py(需本地已装 Playwright Chromium)
"""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.discovery.autofill import autofill, fill_field  # noqa: E402
from core.discovery.docs import DocIndex, docx_paragraphs  # noqa: E402
from core.discovery.resolver import resolve_value  # noqa: E402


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


def _docx(path: Path, paragraphs: list[str], broken_extra: bool = False) -> None:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f"<w:body>{body}</w:body></w:document>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", xml)
        if broken_extra:
            z.writestr("word/header1.xml", "<not-xml")
            z.writestr("word/styles.xml", "<w:x/>")


def test_resolve_value_priority():
    assert resolve_value({"label": "需求名称"}) == "AUTOTEST"
    assert resolve_value({"label": "Title"}) == "AUTOTEST"   # 英文标题也走唯一标记
    assert resolve_value({"label": "标题"}, marker="M1") == "M1"
    assert resolve_value({"label": "金额名称", "control": "text"}, marker="X") == "X"
    # 知识库 > 文档 > 前端选项 > 库样例
    field = {"label": "币种", "control": "select", "options": ["请选择", "--", "美元", "人民币"]}
    assert resolve_value(field, knowledge_field={"value_hint": "港币"}) == "港币"
    assert resolve_value(field, docs_hint="欧元") == "欧元"
    assert resolve_value(field) == "美元"
    assert resolve_value({"label": "币种", "control": "select"}, db_sample=["日元"]) == "日元"
    # 类型兜底
    assert resolve_value({"label": "数量", "control": "number"}) == "1"
    assert resolve_value({"label": "日期", "control": "date"}).count("-") == 2
    assert resolve_value({"label": "备注"}) == "AUTOTEST"
    # 空值知识库不覆盖后续优先级
    assert resolve_value(field, knowledge_field={"value_hint": ""}, docs_hint="欧元") == "欧元"


def test_fill_field_text_paths():
    html = ("<div class='form-item'><span class='label'>描述</span>"
            "<input id=a placeholder='请输入描述'></div>"
            "<div class='form-item'><span class='label'>备注</span><input id=b></div>"
            "<div class='form-item'><span class='label'>简介</span><textarea id=c></textarea></div>")
    with _page(html) as page:
        assert fill_field(page, {"label": "描述", "placeholder": "请输入描述"}, "V1") is True
        assert fill_field(page, {"label": "备注"}, "V2") is True
        assert fill_field(page, {"label": "简介", "control": "textarea"}, "V3") is True
        assert page.locator("#a").input_value() == "V1"
        assert page.locator("#b").input_value() == "V2"
        assert page.locator("#c").input_value() == "V3"
    # 无值/无标签直接 False
    with _page(html) as page:
        assert fill_field(page, {"label": "备注"}, None) is False
        assert fill_field(page, {"label": ""}, "x") is False
        # 控件不存在 → 内部异常吞掉,返回 False
        assert fill_field(page, {"label": "不存在"}, "x") is False


def test_fill_field_select_checkbox_paths():
    html = ("<div class='form-item' onclick=\"document.getElementById('menu').style.display='block'\">"
            "<span class='label'>状态</span><span>请选择</span></div>"
            "<div id=menu style='display:none'><div onclick=\"document.getElementById('picked').innerText='通过'\">通过</div></div>"
            "<div id=picked></div>"
            "<div class='form-item'><span class='label'>币种</span>"
            "<select id=cur><option>美元</option><option>人民币</option></select></div>"
            "<div class='form-item'><span class='label'>同意</span><input type=checkbox id=ok></div>"
            "<div class='form-item'><span class='label'>级别</span>"
            "<input type=radio id=r1 name=r></div>")
    with _page(html) as page:
        assert fill_field(page, {"label": "状态", "control": "select"}, "通过") is True
        assert page.locator("#picked").inner_text() == "通过"
        assert fill_field(page, {"label": "币种", "control": "select"}, "人民币") is True
        assert page.locator("#cur").input_value() == "人民币"
        assert fill_field(page, {"label": "同意", "control": "checkbox"}, True) is True
        assert page.locator("#ok").is_checked()
        assert fill_field(page, {"label": "级别", "control": "radio"}, True) is True
        assert page.locator("#r1").is_checked()
        # 未知控件类型
        assert fill_field(page, {"label": "同意", "control": "slider"}, True) is False


def test_autofill_only_fills_given_labels():
    html = ("<div class='form-item'><span class='label'>甲</span><input id=a></div>"
            "<div class='form-item'><span class='label'>乙</span><input id=b></div>")
    with _page(html) as page:
        result = autofill(page, [{"label": "甲"}, {"label": "乙"}, {"label": "丙"}], {"甲": "A"})
        assert result == {"甲": True}, result
        assert page.locator("#a").input_value() == "A"
        assert page.locator("#b").input_value() == ""


def test_docx_paragraphs_and_search(tmp_path: Path):
    good = tmp_path / "prd.docx"
    _docx(good, ["需求说明", "币种默认为美元", "状态流转：待处理到已处理", "磅同"])
    assert docx_paragraphs(good) == ["需求说明", "币种默认为美元", "状态流转：待处理到已处理", "磅同"]

    broken = tmp_path / "broken.docx"
    _docx(broken, ["正常段落"], broken_extra=True)
    assert docx_paragraphs(broken) == ["正常段落"]   # 坏 header 被跳过,不炸

    index = DocIndex([good])
    assert len(index) == 4
    hits = index.search(["币种", "美元"], k=2, context=1)
    assert hits[0]["source"] == "prd.docx"
    assert "币种默认为美元" in hits[0]["text"]
    assert "需求说明" in hits[0]["text"]        # context=1 带上一段
    assert len(hits) == 1
    assert index.search(["不存在的词"]) == []
    assert index.search([]) == []

    empty = DocIndex([])
    assert len(empty) == 0 and empty.search(["x"]) == []


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    with tempfile.TemporaryDirectory() as tmp:
        for test in tests:
            if "tmp_path" in test.__code__.co_varnames[:test.__code__.co_argcount]:
                test(Path(tmp))
            else:
                test()
            print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— discovery {len(tests)} 组")


if __name__ == "__main__":
    main()
