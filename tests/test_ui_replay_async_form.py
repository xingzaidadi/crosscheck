"""编辑页异步渲染:点击「确定」后表单 1 秒才出现,填写动作要在预算内重试。

缺陷(migou 真机 2026-12-11,新建基线测算):
  「确定」关闭模板弹窗 → 站点异步建单并渲染编辑页(>1s)。填写动作紧跟其后执行,
  一次定位失败就被记为"找不到字段",名称填不进去,保存的是空名草稿。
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
    "<button>新建</button><button>确定</button>"
    "<script>"
    "document.addEventListener('click', (e) => {"
    "  const t = e.target.textContent;"
    "  if (t === '确定') {"
    "    document.body.innerHTML = '<span class=hi-v5-loading__content>加载中...</span>';"
    "    setTimeout(() => {"
    "      document.body.innerHTML = '<input placeholder=\"请输入名称\"><button>保存</button>';"
    "    }, 900);"
    "  } else if (t === '保存') {"
    "    const value = document.querySelector('input') ? document.querySelector('input').value : '';"
    "    document.body.innerHTML = '<div class=\"hi-v5-message\">保存成功 ' + value + '</div>';"
    "  }"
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


def test_text_action_retries_when_form_renders_after_click(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/create"
    case = SimpleNamespace(
        name="TC9-异步表单填写", case_id="TC9", preconditions="",
        steps_text="点击“新建”；点击“确定”；在“名称”输入框输入 AUTOTEST_ASYNC；点击“保存”",
        expected_text="提示“保存成功”", module="新建")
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
    text_rows = [row for row in result["execution"]["actions_replayed"]
                 if row.get("action") == "text"]
    assert text_rows and text_rows[0].get("ok") is True, result["execution"]
