"""SPA 首屏 loading 等待回归:动作不能在「加载中…」占位页上执行。

缺陷(migou 真机抽检 2026-12-10):
  业务页 domcontentloaded 后仍有 1~3 秒「加载中...」占位;旧实现只等
  wait_ms=1000 就找输入框/按钮 → 定位失败、表格 0 行,断言假 FAIL。
"""
from __future__ import annotations

import contextlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_replay import _wait_for_rendered  # noqa: E402


@contextlib.contextmanager
def _page():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            yield browser.new_page()
        finally:
            browser.close()


def test_waits_until_loading_indicator_disappears():
    with _page() as page:
        page.set_content(
            "<!doctype html><body><div id=loader>加载中...</div>"
            "<button>查询</button>"
            "<script>setTimeout(()=>document.getElementById('loader').remove(),600)</script></body>")
        started = time.monotonic()
        _wait_for_rendered(page, 5000)
        elapsed = time.monotonic() - started
        assert page.locator("#loader").count() == 0
        assert elapsed >= 0.5, elapsed


def test_page_without_loader_returns_quickly():
    with _page() as page:
        page.set_content("<!doctype html><body><button>查询</button></body>")
        started = time.monotonic()
        _wait_for_rendered(page, 5000)
        assert time.monotonic() - started < 4.0
