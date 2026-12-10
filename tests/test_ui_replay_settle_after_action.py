"""点击导致 SPA 路由跳转后,断言必须等新页渲染完成再评估。

缺陷(migou 真机 TC08 2026-12-10):
  列表点「编辑」后进入编辑页,页面先显示「加载中...」约 1 秒;旧实现只在
  页面首次 goto 后做沉降,点击后固定等 500ms 就截图断言 → 字段断言假 FAIL。
"""
from __future__ import annotations

import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_replay import _run_case  # noqa: E402

LIST_HTML = (
    "<!doctype html><html><head><meta charset=utf-8></head><body>"
    "<button onclick=\"document.body.innerHTML='<div>加载中...</div>';"
    "setTimeout(()=>{document.body.innerHTML='<h1>申请信息</h1>'},900)\">编辑</button>"
    "</body></html>"
)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = LIST_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # 静默
        pass


def test_click_navigation_waits_for_loading_before_oracles(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/list"
    case = SimpleNamespace(
        name="TC1-点击编辑进入编辑页", case_id="TC1", preconditions="",
        steps_text="点击“编辑”", expected_text="页面展示“申请信息”", module="编辑")
    args = SimpleNamespace(
        url=url, workspace=str(tmp_path / "ws"), session=None, timeout_ms=8000,
        wait_ms=0, allow_write=False, business_skill=None)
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
    assert [item["kind"] for item in result["oracles"]] == ["visibility"]
