"""P0-2 动作后置条件等待:用声明式条件替代「点完固定等一会儿」。

背景(计划 P0-2):不同接口快慢不同,写死时长要么慢要么抖。改为每个动作后按
声明式条件等待:URL 变化 / 弹窗可见关闭 / 指定文案出现 / DOM 静默(mutation idle)。
本文件覆盖:
  1. 编译器语义推断:点「保存」→ 等写后稳定 + 期望提示;点「确定」→ 等弹窗关闭。
  2. 等待原语本身(text_present / dialog_closed / dom_idle)在离线 fixture 页面上的行为。
  3. 端到端 _run_case:成功提示延迟 1.5s(远超旧固定 settle)时仍能 PASS。
"""
from __future__ import annotations

import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_post_conditions import (  # noqa: E402
    infer_action_post_conditions,
    wait_post_conditions,
)


# ---------------------------------------------------------------- 纯函数:推断

def test_infer_save_waits_dom_idle_and_expected_message():
    conds = infer_action_post_conditions(
        {"action": "click", "text": "保存"}, expected_text="提示“保存成功”")
    kinds = [item["kind"] for item in conds]
    assert "dom_idle" in kinds, conds
    assert any(item["kind"] == "text_present" and item["text"] == "保存成功"
               for item in conds), conds


def test_infer_confirm_waits_dialog_closed():
    conds = infer_action_post_conditions({"action": "click", "text": "确定"})
    assert [item["kind"] for item in conds] == ["dialog_closed"], conds


def test_infer_navigation_waits_dom_idle():
    conds = infer_action_post_conditions({"action": "click", "text": "编辑"})
    assert [item["kind"] for item in conds] == ["dom_idle"], conds


def test_infer_structured_action_waits_dom_idle():
    conds = infer_action_post_conditions({"action": "select_row", "text": "标准模板"})
    assert [item["kind"] for item in conds] == ["dom_idle"], conds


def test_infer_text_input_has_no_post_condition():
    assert infer_action_post_conditions({"action": "text", "label": "名称",
                                        "value": "A"}) == []


def test_explicit_post_conditions_win_over_inference():
    action = {"action": "click", "text": "保存",
              "post_conditions": [{"kind": "url_change"}]}
    assert infer_action_post_conditions(action) == [{"kind": "url_change"}]


# ---------------------------------------------------------------- 离线 fixture

SLOW_SAVE_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<button id="save">保存</button>
<script>
document.getElementById('save').onclick = () => {
  // 真机写接口慢:1.5s 后才出现成功提示,远超旧固定 settle(500ms)。
  setTimeout(() => {
    const toast = document.createElement('div');
    toast.className = 'hi-v5-message';
    toast.textContent = '保存成功';
    document.body.appendChild(toast);
  }, 1500);
};
</script></body></html>"""

CONFIRM_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<div id="dialog" role="dialog">确认要进行该操作吗？
  <button id="ok">确定</button>
</div>
<div id="toast-host"></div>
<script>
document.getElementById('ok').onclick = () => {
  // 二次确认:点确定后 700ms 才关闭弹窗并提示,单次快照会落在未关闭的弹窗上。
  setTimeout(() => {
    document.getElementById('dialog').remove();
    const toast = document.createElement('div');
    toast.className = 'hi-v5-message';
    toast.textContent = '已确认';
    document.getElementById('toast-host').appendChild(toast);
  }, 700);
};
</script></body></html>"""


def _serve(html: str):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


@pytest.fixture()
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def test_wait_text_present_catches_delayed_toast(browser):
    server, url = _serve(SLOW_SAVE_HTML)
    try:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("button", name="保存").click()
        results = wait_post_conditions(page, [{"kind": "text_present", "text": "保存成功"}], 6000)
        assert results and results[0]["ok"] is True, results
        page.close()
    finally:
        server.shutdown()
        server.server_close()


def test_wait_dialog_closed_waits_for_async_close(browser):
    server, url = _serve(CONFIRM_HTML)
    try:
        page = browser.new_page()
        page.goto(url)
        page.get_by_role("button", name="确定").click()
        results = wait_post_conditions(page, [{"kind": "dialog_closed"}], 6000)
        assert results and results[0]["ok"] is True, results
        assert page.locator("#dialog").count() == 0
        page.close()
    finally:
        server.shutdown()
        server.server_close()


def test_wait_dom_idle_returns_quiet_window(browser):
    server, url = _serve(SLOW_SAVE_HTML)
    try:
        page = browser.new_page()
        page.goto(url)
        results = wait_post_conditions(page, [{"kind": "dom_idle", "quiet_ms": 200}], 4000)
        assert results and results[0]["ok"] is True, results
        page.close()
    finally:
        server.shutdown()
        server.server_close()


def test_wait_unknown_condition_is_honest_not_fatal(browser):
    server, url = _serve(SLOW_SAVE_HTML)
    try:
        page = browser.new_page()
        page.goto(url)
        results = wait_post_conditions(page, [{"kind": "no_such_condition"}], 1000)
        assert results and results[0]["ok"] is False
        assert results[0]["skipped"] is True
        page.close()
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- 端到端回放

def _run(url: str, steps: str, expected: str, tmp_path):
    from core.ui_replay import _run_case

    case = SimpleNamespace(name="TC-post", case_id="TC-post", preconditions="",
                           steps_text=steps, expected_text=expected, module="写")
    args = SimpleNamespace(url=url, workspace=str(tmp_path / "ws"), session=None,
                           timeout_ms=8000, wait_ms=0, allow_write=True,
                           business_skill=None)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            return _run_case(instance, case, args, tmp_path / "run")
        finally:
            instance.close()


def test_slow_success_toast_passes_with_post_conditions(tmp_path):
    server, url = _serve(SLOW_SAVE_HTML)
    try:
        result = _run(url, "点击“保存”", "提示“保存成功”", tmp_path)
    finally:
        server.shutdown()
        server.server_close()
    assert result["verdict"] == "PASS", result
    replayed = result["execution"]["actions_replayed"]
    save_row = next(row for row in replayed if row.get("action") == "click")
    assert save_row.get("post_conditions"), replayed


def test_confirm_dialog_close_passes_with_post_conditions(tmp_path):
    server, url = _serve(CONFIRM_HTML)
    try:
        result = _run(url, "点击“确定”", "提示“已确认”", tmp_path)
    finally:
        server.shutdown()
        server.server_close()
    assert result["verdict"] == "PASS", result
