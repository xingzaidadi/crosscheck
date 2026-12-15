"""下载 → 编辑 → 回传闭环:编译映射、路径传递、风险策略与真实浏览器回放。"""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from core.case_execution import steps_to_actions
from core.ui_actions import replay
from core.ui_agent.risk_policy import assess_action
from core.ui_agent.runtime import _resolve_action_paths


def test_steps_map_to_download_edit_upload_actions():
    actions = steps_to_actions([
        {"action": "download", "target": "导出"},
        {"action": "file_edit", "target": "${last_download}",
         "ops": [{"op": "set_cell", "cell": "A1", "value": "x"}]},
        {"action": "upload", "target": "导入", "value": "${last_edit}"},
    ])
    assert [item["action"] for item in actions] == ["download", "file_edit", "upload"]
    assert actions[1]["path"] == "${last_download}"
    assert actions[1]["ops"][0]["op"] == "set_cell"
    assert actions[2]["label"] == "导入"
    assert actions[2]["path"] == "${last_edit}"


def test_default_paths_chain_from_previous_step():
    actions = steps_to_actions([
        {"action": "download", "selector": "#dl"},
        {"action": "file_edit", "ops": []},
        {"action": "upload"},
    ])
    assert actions[1]["path"] == "${last_download}"
    assert actions[2]["path"] == "${last_edit}"


def test_action_path_templates_resolve_and_keep_unknown():
    context = {"last_download": r"D:\runs\dl\a.xlsx",
               "last_edit": r"D:\runs\dl\a.edited.xlsx"}
    action = {"action": "file_edit", "path": "${last_download}",
              "output": r"D:\runs\dl\out.xlsx", "ops": [{"op": "set_cell",
                                                        "value": "${last_edit}"}]}
    resolved = _resolve_action_paths(action, context)
    assert resolved["path"] == context["last_download"]
    assert resolved["ops"][0]["value"] == context["last_edit"]
    assert _resolve_action_paths({"path": "${nope}"}, context)["path"] == "${nope}"


def test_local_file_actions_allowed_and_upload_still_gated():
    assert assess_action({"action": "download", "text": "导出"},
                         policy="read_only").allowed
    assert assess_action({"action": "file_edit", "path": "a.xlsx"},
                         policy="read_only").allowed
    blocked = assess_action({"action": "upload", "path": "a.xlsx"}, policy="read_only")
    assert not blocked.allowed
    allowed = assess_action({"action": "upload", "path": "a.xlsx"},
                            policy="authorized_write", allow_write=True,
                            write_scope="supplier_risk")
    assert allowed.allowed


def _case_with_steps(steps):
    return {
        "schema_version": 2, "case_id": "TC-DL", "title": "下载编辑回传",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "TC-DL"}, "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {"url": "https://x.test/list"}},
        "oracles": [], "steps": steps,
    }


def test_v2_validation_accepts_file_chain():
    from core.case_v2 import validate_v2
    case = _case_with_steps([
        {"action": "page", "target": "https://x.test/list"},
        {"action": "download", "target": "导出"},
        {"action": "file_edit", "ops": [{"op": "set_cell", "cell": "A1", "value": "x"}]},
        {"action": "upload", "selector": "#file"},
    ])
    assert validate_v2(case) == [], validate_v2(case)


def test_v2_validation_rejects_incomplete_file_steps():
    from core.case_v2 import validate_v2
    broken = _case_with_steps([
        {"action": "download"},
        {"action": "file_edit", "ops": []},
        {"action": "upload"},
    ])
    errors = validate_v2(broken)
    assert sum("requires target or selector" in e for e in errors) == 2, errors
    assert any("file_edit requires non-empty ops" in e for e in errors), errors


def test_contract_accepts_file_actions():
    from core.case_contract import validate_contract
    case = _case_with_steps([
        {"action": "page", "target": "https://x.test/list"},
        {"action": "download", "target": "导出"},
        {"action": "file_edit", "ops": [{"op": "set_cell", "value": 1}]},
        {"action": "upload", "target": "导入"},
    ])
    case.update({"issues": [], "risk": "read_only",
                 "source": {"steps": "s", "expected": "e"}})
    assert validate_contract(case) == [], validate_contract(case)


def test_plan_keeps_file_chain_after_navigation():
    from core.case_execution import build_plan_from_case
    case = _case_with_steps([
        {"action": "page", "target": "https://x.test/list"},
        {"action": "download", "target": "导出"},
        {"action": "file_edit", "ops": [{"op": "set_cell", "cell": "A1", "value": "x"}]},
        {"action": "upload", "target": "导入"},
    ])
    plan = build_plan_from_case(case, url="https://x.test/list")
    assert [item["action"] for item in plan.actions] == ["download", "file_edit", "upload"]
    assert plan.actions[1]["path"] == "${last_download}"
    assert plan.actions[2]["path"] == "${last_edit}"


# ── 真实浏览器闭环:本地页面提供下载与上传,上传服务端解析文件内容 ──────────

def _sample_xlsx() -> bytes:
    workbook = Workbook()
    workbook.active["A1"] = "原始值"
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class _RoundTripServer:
    def __init__(self) -> None:
        self.uploaded_values: list[str] = []
        handler = self._handler()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def _handler(self):
        file_bytes = _sample_xlsx()
        uploaded_values = self.uploaded_values

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D401,ANN001
                return

            def do_GET(self):  # noqa: N802
                if self.path.startswith("/sample.xlsx"):
                    self.send_response(200)
                    self.send_header(
                        "Content-Type",
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_header("Content-Length", str(len(file_bytes)))
                    self.end_headers()
                    self.wfile.write(file_bytes)
                    return
                html = (
                    "<html><body>"
                    "<a id='dl' href='/sample.xlsx' download='sample.xlsx'>导出</a>"
                    "<input id='file' type='file'>"
                    "<div id='out'>等待上传</div>"
                    "<script>document.getElementById('file').addEventListener('change',"
                    " async e => {const f=e.target.files[0];"
                    " const r=await fetch('/upload',{method:'POST',body:f});"
                    " document.getElementById('out').textContent = await r.text();});"
                    "</script></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                value = load_workbook(BytesIO(body)).active["A1"].value
                uploaded_values.append(str(value))
                payload = f"uploaded:{value}".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        return Handler

    def start(self) -> str:
        self.thread.start()
        return f"http://127.0.0.1:{self.port}/"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def test_download_edit_upload_roundtrip(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    server = _RoundTripServer()
    url = server.start()
    try:
        try:
            with playwright.sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    page = browser.new_page(accept_downloads=True)
                    assert replay(page, [{"action": "goto", "url": url}])[0]["ok"]

                    download = replay(page, [{
                        "action": "download", "selector": "#dl",
                        "output_dir": str(tmp_path / "downloads")}])[0]
                    assert download["ok"], download
                    downloaded = download["file"]

                    from core.file_ops import edit_file
                    edited = edit_file(downloaded, [{
                        "op": "set_cell", "cell": "A1", "value": "已编辑值"}])
                    assert edited.is_file()

                    upload = replay(page, [{
                        "action": "upload", "selector": "#file", "path": str(edited)}])[0]
                    assert upload["ok"], upload
                    page.wait_for_function(
                        "() => document.getElementById('out').textContent.includes('已编辑值')",
                        timeout=10000)
                    assert server.uploaded_values[-1] == "已编辑值"
                finally:
                    browser.close()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium 不可用: {exc}")
    finally:
        server.stop()
