"""
单测:NetworkActivity + wait_for_network_quiet。

背景:wait_for_settle 只等可见文本稳定,保存/删除类动作触发的接口未返回前
按钮 loading 不改变文本 → settle 过早通过 → 下一步在响应到达前执行。
这里验证在途 XHR/fetch 的跟踪与静默等待。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.ui_agent.observer import NetworkActivity, wait_for_network_quiet  # noqa: E402


class _FakeContext:
    def __init__(self):
        self.handlers: dict[str, list] = {}

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def emit(self, event, payload):
        for fn in self.handlers.get(event, []):
            fn(payload)


class _Req:
    def __init__(self, resource_type):
        self.resource_type = resource_type


class _FakePage:
    def __init__(self, on_poll=None):
        self.calls = 0
        self.on_poll = on_poll

    def wait_for_timeout(self, ms):
        self.calls += 1
        if self.on_poll:
            self.on_poll(self.calls)


def test_tracks_only_xhr_fetch_and_clears_on_finish():
    ctx = _FakeContext()
    activity = NetworkActivity().attach(ctx)
    xhr, doc, fetch = _Req("xhr"), _Req("document"), _Req("fetch")
    ctx.emit("request", xhr)
    assert activity.pending() == 1
    ctx.emit("request", doc)
    assert activity.pending() == 1  # document 不计入
    ctx.emit("request", fetch)
    assert activity.pending() == 2
    ctx.emit("requestfinished", xhr)
    assert activity.pending() == 1
    ctx.emit("requestfailed", fetch)
    assert activity.pending() == 0


def test_attach_is_idempotent_and_tolerates_missing_context():
    ctx = _FakeContext()
    activity = NetworkActivity()
    assert activity.attach(ctx) is activity
    activity.attach(ctx)
    assert all(len(fns) == 1 for fns in ctx.handlers.values())
    assert NetworkActivity().attach(None).pending() == 0


def test_wait_without_activity_returns_immediately():
    page = _FakePage()
    assert wait_for_network_quiet(page, None) is True
    assert page.calls == 0


def test_wait_blocks_until_inflight_request_finishes():
    ctx = _FakeContext()
    activity = NetworkActivity().attach(ctx)
    req = _Req("xhr")
    ctx.emit("request", req)
    pending_at_first_poll: list[int] = []

    def on_poll(call_no):
        if call_no == 1:
            pending_at_first_poll.append(activity.pending())
            ctx.emit("requestfinished", req)

    page = _FakePage(on_poll)
    assert wait_for_network_quiet(page, activity, timeout_ms=2000, quiet_ms=120, poll_ms=20) is True
    assert pending_at_first_poll == [1]
    assert page.calls >= 1 and activity.pending() == 0


def test_wait_returns_true_when_idle():
    ctx = _FakeContext()
    activity = NetworkActivity().attach(ctx)
    page = _FakePage()
    started = time.monotonic()
    assert wait_for_network_quiet(page, activity, timeout_ms=2000, quiet_ms=100, poll_ms=10) is True
    assert (time.monotonic() - started) * 1000 < 1500
    assert page.calls >= 1


def test_wait_times_out_when_request_never_finishes():
    ctx = _FakeContext()
    activity = NetworkActivity().attach(ctx)
    ctx.emit("request", _Req("fetch"))
    page = _FakePage()
    assert wait_for_network_quiet(page, activity, timeout_ms=200, quiet_ms=50, poll_ms=20) is False
    assert page.calls >= 1


# ── 端到端:点击触发的慢接口未返回前,下一步不得提前观察 ──────────────

def test_runtime_waits_for_inflight_xhr_before_next_observation(tmp_path):
    import threading
    import pytest as _pytest
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    _pytest.importorskip("playwright.sync_api")
    page_html = """<!doctype html><html><body>
      <h1>系统清单</h1>
      <button id="save">保存</button>
      <div id="out">未完成</div>
      <ul id="rows"></ul>
      <script>
        document.getElementById('save').addEventListener('click', function () {
          fetch('/api/save', {method: 'POST', body: '{"code":"AUTOTEST-X"}'})
            .then(function (r) { return r.json(); })
            .then(function () {
              document.getElementById('out').textContent = 'DONE';
              var li = document.createElement('li');
              li.textContent = 'AUTOTEST-X';
              document.getElementById('rows').appendChild(li);
            });
        });
      </script>
    </body></html>"""

    class _Handler(BaseHTTPRequestHandler):
        def _send(self, content_type, body):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send("text/html; charset=utf-8", page_html.encode("utf-8"))

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            time.sleep(1.5)  # 模拟慢接口:文本稳定早于响应返回
            self._send("application/json", b'{"code":200,"message":"success","data":{"id":1}}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        from core.ui_agent.runtime import AgentRuntime
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            plan = _runtime_plan(f"http://127.0.0.1:{server.server_port}/page.html", [
                {"action": "click", "text": "保存"},
                {"action": "observe", "target": "current_page"},
            ])
            result = AgentRuntime(max_steps=4, policy="authorized_write", allow_write=True,
                                  write_scope="environment=test; marker=AUTOTEST; "
                                              "actions=create,update,delete; cleanup=按 AUTOTEST 标记清理"
                                  ).run(page, plan, tmp_path / "ev")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
    # 点击后的那次观测必须已经看到接口返回后的 DOM 变化
    assert result.status != "BLOCKED", result.error
    after_click = [o for o in result.observations if "DONE" in (o.get("body_text") or "")]
    assert after_click, "下一步观测在慢接口返回前就发生了(未等待在途 XHR)"


def _runtime_plan(url, actions):
    from core.agent_test_intake import AgentTestPlan
    return AgentTestPlan(
        plan_id="t", title="t", url=url, role="default",
        risk_policy="read_only", actions=actions, oracles=[
            {"kind": "text_contains", "value": "DONE", "expected": True,
             "source": "保存后显示完成"}
        ],
        source_instruction="compiled:TC-X",
    )
