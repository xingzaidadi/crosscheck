"""首屏渲染完成后不再无条件睡满 wait_ms。

缺陷(migou 真机 2026-12-11,P0-2 耗时):
  page.goto → _wait_for_rendered(网络空闲 + loading 消失) 之后仍固定
  wait_for_timeout(wait_ms=1000)。页面已经稳定,这 1 秒是纯 padding,
  直接拖慢每个用例,也与"固定等待换后置条件"的目标相悖。
"""
from __future__ import annotations

import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_replay import _run_case  # noqa: E402

PAGE_HTML = (
    "<!doctype html><html><head><meta charset=utf-8></head><body>"
    "<h1>基线测算</h1><input placeholder=请输入名称>"
    "<button onclick=\"document.body.insertAdjacentHTML('beforeend',"
    "'<div class=\\'hi-v5-message\\'>保存成功</div>')\">保存</button>"
    "</body></html>"
)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = PAGE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_rendered_page_does_not_sleep_full_wait_ms(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/manual"
    case = SimpleNamespace(
        name="TC0-首屏固定等待", case_id="TC0", preconditions="",
        steps_text="在“名称”输入框输入 AUTOTEST_WAIT；点击“保存”",
        expected_text="提示“保存成功”", module="读")
    args = SimpleNamespace(
        url=url, workspace=str(tmp_path / "ws"), session=None, timeout_ms=8000,
        wait_ms=3000, allow_write=True, business_skill=None)
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                result = _run_case(browser, case, args, tmp_path / "run")
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
    assert result["verdict"] == "PASS", result
    # 旧实现至少睡满 3000ms;页面已渲染时应远低于这个值。
    assert result["execution"]["duration_s"] < 2.5, result["execution"]["duration_s"]
