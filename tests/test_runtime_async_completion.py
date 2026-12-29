"""Phase 2 二.3 接入:async_completion 在 AgentRuntime 执行主链路生效。

动作带 ``async_completion`` 规格时,act 之后按策略轮询完成判定:
COMPLETED 继续后续动作;FAILED → 本次运行判 FAILED;超时无终态信号 → INCONCLUSIVE。
"""
from __future__ import annotations

import json

import pytest

from core.agent_test_intake import AgentTestPlan
from core.ui_agent.runtime import AgentRuntime


HTML_FETCH = """<!doctype html><html><body>
  <h1>订单列表</h1>
  <button onclick="run()">查询</button>
  <div id="status">空闲</div>
  <script>
    function run() {
      fetch('/api/orders').then(function (r) { return r.json(); }).then(function (data) {
        document.getElementById('status').innerText = data.state || '未知';
      }).catch(function () {});
    }
  </script>
</body></html>"""

HTML_NOOP = """<!doctype html><html><body>
  <h1>订单列表</h1>
  <button onclick="return false;">查询</button>
  <div id="status">空闲</div>
</body></html>"""

HTML_DELAYED = """<!doctype html><html><body>
  <h1>订单列表</h1>
  <button onclick="setTimeout(function () { document.getElementById('status').innerText = '已完成'; }, 2500)">查询</button>
  <div id="status">空闲</div>
</body></html>"""

URL = "http://demo.local/orders"


@pytest.fixture()
def playwright_page():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        yield page
        browser.close()


def _install(page, *, html, api_status=200, api_body=None):
    body = json.dumps(api_body if api_body is not None else {"state": "已完成"})

    def handler(route):
        if route.request.url.endswith("/api/orders"):
            route.fulfill(status=api_status, content_type="application/json", body=body)
        else:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

    page.route("http://demo.local/**", handler)


def _plan(actions):
    return AgentTestPlan(
        plan_id="t", title="t", url=URL, role="default",
        risk_policy="read_only", actions=actions, oracles=[],
        source_instruction="compiled:TC-ASYNC",
    )


def test_async_completion_api_poll_completes(tmp_path, playwright_page):
    _install(playwright_page, html=HTML_FETCH)
    plan = _plan([{
        "action": "click", "text": "查询",
        "async_completion": {
            "strategy": "api_poll",
            "expect": {"path": "/api/orders", "status": 200, "json": {"state": "已完成"}},
            "timeout_s": 5, "interval_s": 0.05,
        },
    }])
    result = AgentRuntime(max_steps=4).run(playwright_page, plan, tmp_path / "ev")

    row = result.actions[0]
    assert row["ok"] is True
    completion = row["async_completion"]
    assert completion["status"] == "COMPLETED"
    assert completion["timeout"] is False
    assert completion["attempts"] >= 1
    assert result.status not in {"FAILED", "BLOCKED"}
    assert playwright_page.locator("#status").inner_text() == "已完成"


def test_async_completion_mismatch_fails_run(tmp_path, playwright_page):
    _install(playwright_page, html=HTML_FETCH, api_status=400, api_body={"state": "rejected"})
    plan = _plan([{
        "action": "click", "text": "查询",
        "async_completion": {
            "strategy": "api_poll",
            "expect": {"path": "/api/orders", "status": 200, "json": {"state": "已完成"}},
            "timeout_s": 5, "interval_s": 0.05,
        },
    }])
    result = AgentRuntime(max_steps=4).run(playwright_page, plan, tmp_path / "ev")

    row = result.actions[0]
    assert row["ok"] is True
    assert row["async_completion"]["status"] == "FAILED"
    assert result.status == "FAILED"
    assert "async completion" in result.error


def test_async_completion_timeout_without_signal_is_inconclusive(tmp_path, playwright_page):
    _install(playwright_page, html=HTML_NOOP)
    plan = _plan([{
        "action": "click", "text": "查询",
        "async_completion": {
            "strategy": "api_poll",
            "expect": {"path": "/api/orders", "status": 200},
            "timeout_s": 0.3, "interval_s": 0.05,
        },
    }])
    result = AgentRuntime(max_steps=4).run(playwright_page, plan, tmp_path / "ev")

    row = result.actions[0]
    assert row["ok"] is True
    completion = row["async_completion"]
    assert completion["status"] == "INCONCLUSIVE"
    assert completion["timeout"] is True
    assert result.status == "INCONCLUSIVE"
    assert "async completion" in result.error


def test_async_completion_ui_flag_reads_selector(tmp_path, playwright_page):
    _install(playwright_page, html=HTML_DELAYED)
    plan = _plan([{
        "action": "click", "text": "查询",
        "async_completion": {
            "strategy": "ui_flag",
            "expect": {"selector": "#status", "equals": "已完成", "pending": ["空闲"]},
            "timeout_s": 5, "interval_s": 0.05,
        },
    }])
    result = AgentRuntime(max_steps=4).run(playwright_page, plan, tmp_path / "ev")

    completion = result.actions[0]["async_completion"]
    assert completion["status"] == "COMPLETED"
    assert completion["timeout"] is False
    assert completion["attempts"] >= 2
    assert result.status not in {"FAILED", "BLOCKED"}
