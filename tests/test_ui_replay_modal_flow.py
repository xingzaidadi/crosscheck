"""新建多步弹窗流程:新建 → 勾选模板行 → 确定 → 填名称 → 保存。

缺陷(migou 真机 2026-12-10 手工测算页):
  引擎把所有结构化动作(勾选/填写)排到所有点击之前执行,弹窗还没打开就去勾选;
  且没有「按文本勾选表格行」的动作类型,跨弹窗流程无法用例化。
"""
from __future__ import annotations

import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_replay import _run_case  # noqa: E402

PAGE_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<button id="new">新建</button>
<div id="modal" role="dialog" hidden>
  <table><tbody>
    <tr><td><input type="checkbox"></td><td>标准模板</td></tr>
    <tr><td><input type="checkbox"></td><td>其他模板</td></tr>
  </tbody></table>
  <button id="ok">确定</button>
</div>
<div id="form" hidden>
  <label>名称 <input placeholder="请输入名称"></label>
  <button id="save">保存</button>
</div>
<script>
document.getElementById('new').onclick = () => {
  document.getElementById('modal').hidden = false;
};
document.getElementById('ok').onclick = () => {
  const checked = document.querySelector('#modal input:checked');
  if (!checked) { return; }
  document.getElementById('modal').hidden = true;
  document.getElementById('form').hidden = false;
};
document.getElementById('save').onclick = () => {
  const toast = document.createElement('div');
  toast.className = 'hi-v5-message';
  toast.textContent = '保存成功';
  document.body.appendChild(toast);
};
</script></body></html>"""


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


def test_modal_template_flow_replays_in_case_order(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/manual"
    case = SimpleNamespace(
        name="TC1-新建弹窗模板流程", case_id="TC1", preconditions="",
        steps_text="点击“新建”；勾选模板“标准模板”；点击“确定”；"
                   "填写‘名称’为‘AUTO-1215’；点击“保存”",
        expected_text="提示“保存成功”", module="写")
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
    replayed = result["execution"]["actions_replayed"]
    kinds = [row.get("action") for row in replayed]
    # 动作按用例书写顺序执行:点击新建 → 勾选模板 → 确定 → 填写 → 保存。
    assert kinds == ["click", "select_row", "click", "text", "click"], replayed


RERENDER_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<button id="open">打开</button>
<div id="form" hidden>
  <label>名称 <input id="name" placeholder="请输入名称"></label>
  <button id="save">保存</button>
</div>
<script>
document.getElementById('open').onclick = () => { document.getElementById('form').hidden = false; };
// 真机复现:表单先渲染,异步数据回来后又清空用户刚填的值。
document.getElementById('name').addEventListener('input', () => {
  if (window.__cleared) { return; }
  window.__cleared = true;
  setTimeout(() => { document.getElementById('name').value = ''; }, 300);
});
document.getElementById('save').onclick = () => {
  const ok = document.getElementById('name').value.trim() !== '';
  const toast = document.createElement('div');
  toast.className = 'hi-v5-message';
  toast.textContent = ok ? '保存成功' : '请输入名称';
  document.body.appendChild(toast);
};
</script></body></html>"""


def test_fill_is_reapplied_after_async_rerender_clears_it(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = RERENDER_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/edit"
    case = SimpleNamespace(
        name="TC2-异步重渲染后重填", case_id="TC2", preconditions="",
        steps_text="点击“打开”；填写‘名称’为‘AUTO-RERENDER’；点击“保存”",
        expected_text="提示“保存成功”", module="写")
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

