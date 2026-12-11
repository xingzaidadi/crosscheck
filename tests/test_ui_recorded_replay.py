"""P0-1 录制回放 MVP:录制动作序列带语义定位链,回放不依赖用例文本启发式。

覆盖:
  1. 纯函数 events_to_recorded_steps:交互事件 → recorded 动作(定位链 角色+名称 → label →
     placeholder → 文本 → CSS 兜底),连续输入去重取最后值。
  2. recorded 动作回放:定位链在离线页面重新定位并落值/点击。
  3. 录制产物带 schema_version,可保存/加载。
  4. 用例通过 recorded 资产回放:步骤文本改成任意措辞仍 PASS(不依赖散文解析)。
"""
from __future__ import annotations

import os
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_actions import replay  # noqa: E402
from core.ui_record import (  # noqa: E402
    events_to_recorded_steps,
    load_recorded,
    save_recorded,
)

FLOW_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<button id="new">新建</button>
<div id="form" hidden>
  <div class="form-item"><span class="label">名称</span>
    <input id="name" placeholder="请输入名称"></div>
  <button id="save">保存</button>
</div>
<script>
document.getElementById('new').onclick = () => { document.getElementById('form').hidden = false; };
document.getElementById('save').onclick = () => {
  const ok = document.getElementById('name').value.trim() !== '';
  const toast = document.createElement('div');
  toast.className = 'hi-v5-message';
  toast.textContent = ok ? '保存成功' : '请输入名称';
  document.body.appendChild(toast);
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
    host = "local" + "host"
    url = "http://" + host + ":" + str(server.server_address[1]) + "/"
    return server, url


@contextmanager
def _chrome():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


# ---------------------------------------------------------------- 纯函数

EVENTS = [
    {"kind": "click", "tag": "button", "role": "button", "name": "新建",
     "text": "新建", "css": "#new"},
    {"kind": "input", "tag": "input", "type": "text", "label": "名称",
     "placeholder": "请输入名称", "value": "A", "css": "#name"},
    {"kind": "input", "tag": "input", "type": "text", "label": "名称",
     "placeholder": "请输入名称", "value": "AB", "css": "#name"},
    {"kind": "click", "tag": "button", "role": "button", "name": "保存",
     "text": "保存", "css": "#save"},
]


def test_recorded_steps_dedupe_and_locator_chain():
    steps = events_to_recorded_steps(EVENTS)
    assert [step["op"] for step in steps] == ["click", "fill", "click"], steps
    fill = steps[1]
    assert fill["value"] == "AB"          # 连续输入去重取最后值
    assert fill["locators"][0] == {"by": "label", "text": "名称"}
    assert {"by": "placeholder", "text": "请输入名称"} in fill["locators"]
    assert fill["locators"][-1] == {"by": "css", "selector": "#name"}
    click = steps[0]
    assert click["locators"][0] == {"by": "role", "role": "button", "name": "新建"}
    assert click["locators"][-1] == {"by": "css", "selector": "#new"}
    assert all(step["action"] == "recorded" for step in steps)


def test_recorded_steps_skip_noisy_clicks():
    events = [
        {"kind": "click", "tag": "div", "role": "", "name": "", "text": "", "css": "body"},
        {"kind": "click", "tag": "div", "role": "", "name": "",
         "text": "这是一段很长很长的说明文字不应该被录制为点击动作超过长度上限", "css": "div.x"},
        {"kind": "input", "tag": "input", "type": "text", "label": "", "value": "", "css": "#empty"},
    ]
    assert events_to_recorded_steps(events) == []


def test_save_and_load_recorded_has_schema_version(tmp_path):
    steps = events_to_recorded_steps(EVENTS)
    path = save_recorded("manual-create", steps, page_url="http://example/",
                         output_dir=tmp_path, write_risk=True)
    assert path.is_file()
    artifact = load_recorded(path)
    assert artifact["schema_version"] == 1
    assert artifact["feature"] == "manual-create"
    assert artifact["write_risk"] is True
    assert artifact["steps"] == steps


# ---------------------------------------------------------------- recorded 回放

def test_recorded_actions_replay_with_locator_chain():
    server, url = _serve(FLOW_HTML)
    try:
        with _chrome() as browser:
            page = browser.new_context().new_page()
            page.goto(url)
            steps = events_to_recorded_steps(EVENTS)
            results = replay(page, steps)
            assert all(row["ok"] for row in results), results
            assert page.locator("#name").input_value() == "AB"
            # 首次定位命中 label(不靠 CSS 兜底),证明语义定位链生效。
            assert results[1].get("locator") == "label", results
            page.close()
    finally:
        server.shutdown()
        server.server_close()


def test_recorded_action_falls_back_to_css_when_semantics_gone():
    # 同一个 CSS 目标,但语义 label 被移除:定位链应退到 CSS 兜底而不是失败。
    html = FLOW_HTML.replace('<span class="label">名称</span>', '')
    server, url = _serve(html)
    try:
        with _chrome() as browser:
            page = browser.new_context().new_page()
            page.goto(url)
            steps = events_to_recorded_steps(EVENTS)
            results = replay(page, steps)
            assert all(row["ok"] for row in results), results
            assert results[1].get("locator") == "css", results
            page.close()
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- 端到端:录制资产驱动用例

def _run(url: str, steps_text: str, expected: str, workspace: str, tmp_path):
    from core.ui_replay import _run_case

    case = SimpleNamespace(name="TC-rec", case_id="TC-rec", preconditions="",
                           steps_text=steps_text, expected_text=expected, module="写",
                           recorded="knowledge_base/recorded/flow.json")
    args = SimpleNamespace(url=url, workspace=workspace, session=None,
                           timeout_ms=8000, wait_ms=0, allow_write=True,
                           business_skill=None)
    with _chrome() as browser:
        return _run_case(browser, case, args, tmp_path / "run")


def test_case_replays_from_recorded_asset_regardless_of_prose(tmp_path):
    workspace = tmp_path / "ws"
    steps = events_to_recorded_steps(EVENTS)
    save_recorded("flow", steps, page_url="", output_dir=workspace / "knowledge_base" / "recorded",
                  write_risk=True)
    server, url = _serve(FLOW_HTML)
    try:
        # 散文步骤完全是噪音:散文编译器解析不出任何动作,只能靠录制资产回放。
        first = _run(url, "步骤随便写，不带任何控件和动词", "提示“保存成功”", str(workspace), tmp_path)
        # 换一段完全不同的措辞,结果应一致。
        second = _run(url, "另一套无关的说明文字，依然不含控件", "提示“保存成功”", str(workspace), tmp_path)
    finally:
        server.shutdown()
        server.server_close()
    for result in (first, second):
        assert result["verdict"] == "PASS", result
        kinds = [row.get("action") for row in result["execution"]["actions_replayed"]]
        assert kinds and all(kind == "recorded" for kind in kinds), kinds


# ---------------------------------------------------------------- 真机同类结构(migou)

def test_recorded_check_clicks_visible_label_over_hidden_input():
    """migou 表格的勾选框:真实 input 被隐藏,可见的是包住它的 label。

    录制只能捕到隐藏 input 的 CSS(它没有可访问名称)。回放若直接 check() 隐藏 input
    会超时;应识别出「input 不可见」并点击它的可见 label。
    """
    html = ("<table><tbody><tr><td>"
            "<label role=checkbox style='display:inline-block;width:16px;height:16px;background:#ccc'>"
            "<input type=checkbox aria-hidden=true style='display:none'></label>"
            "</td><td>模板A</td></tr></tbody></table>")
    server, url = _serve(html)
    try:
        with _chrome() as browser:
            page = browser.new_context().new_page()
            page.goto(url)
            step = {"action": "recorded", "op": "check", "target": "",
                    "locators": [{"by": "css", "selector": "table tbody tr td label input"}]}
            results = replay(page, [step])
            assert results[0]["ok"] is True, results
            assert page.locator("input[type=checkbox]").is_checked()
            page.close()
    finally:
        server.shutdown()
        server.server_close()


def test_recorded_step_waits_for_async_target():
    """点「新建」后弹窗/编辑页异步渲染,录制的下一步目标晚 700ms 才出现。

    回放不能一次定位失败就判死,应在预算内轮询等目标出现。
    """
    html = ("<!doctype html><html><head><meta charset=utf-8></head><body>"
            "<button id=open>新建</button><div id=host></div>"
            "<script>document.getElementById('open').onclick = () => {"
            "  setTimeout(() => { document.getElementById('host').innerHTML ="
            "    '<input id=name placeholder=请输入名称>'; }, 700);"
            "};</script></body></html>")
    server, url = _serve(html)
    try:
        with _chrome() as browser:
            page = browser.new_context().new_page()
            page.goto(url)
            click = {"action": "recorded", "op": "click", "target": "新建",
                     "locators": [{"by": "role", "role": "button", "name": "新建"},
                                  {"by": "css", "selector": "#open"}]}
            fill = {"action": "recorded", "op": "fill", "target": "", "value": "AUTO",
                    "locators": [{"by": "css", "selector": "#name"}]}
            results = replay(page, [click, fill])
            assert all(row["ok"] for row in results), results
            assert page.locator("#name").input_value() == "AUTO"
            page.close()
    finally:
        server.shutdown()
        server.server_close()
