"""后续点击目标在上一动作后才渲染时,应在执行时重新解析,而不是在首屏快照里判死。

缺陷(migou 真机 2026-12-10,编辑→保存):
  列表页没有「保存」按钮,点「编辑」进入编辑页后才出现;旧实现只用首屏
  body 文本解析全部点击目标,「保存」被记为未发现而跳过 → 写链路跑不通。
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
    "<button>编辑</button>"
    "<script>"
    "document.addEventListener('click', (e) => {"
    "  const t = e.target.textContent;"
    "  if (t === '编辑') { document.body.innerHTML = '<h2>编辑页</h2><button>保存</button>'; }"
    "  else if (t === '保存') {"
    "    document.body.innerHTML = '<div class=\"hi-v5-message\">保存成功</div>'; }"
    "});"
    "</script></body></html>"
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


def test_click_target_rendered_after_previous_action_is_resolved(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/list"
    case = SimpleNamespace(
        name="TC1-编辑后保存", case_id="TC1", preconditions="",
        steps_text="点击“编辑”；点击“保存”", expected_text="提示“保存成功”", module="写")
    args = SimpleNamespace(
        url=url, workspace=str(tmp_path / "ws"), session=None, timeout_ms=8000,
        wait_ms=0, allow_write=True, business_skill=None)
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
    assert [item["kind"] for item in result["oracles"]] == ["validation_message"]
    assert not any("未发现该文案" in str(row.get("error") or "")
                   for row in result["execution"]["actions_replayed"]), result["execution"]
