"""
UI 写入主链(run_ui_write_spec)的分支矩阵:真实环境异常/回放失败 + 各校验层与走单门禁。

已有 tests/test_ui_write_e2e.py 覆盖"真页面 + 真库"的快乐路径;
这里补它没覆盖的分支,且不依赖数据库:

  * 真实分支:页面打不开 → ENV_ERROR(带"渲染"失败层);
  * 真实分支:页面能开但目标字段不存在 → 回放失败 → FAIL;
  * 假 Prober(不启浏览器):expect_validation / field_check / visibility_check /
    提交接口层 / 三源同单审计 / strict 门禁降级 / no_cleanup 跳过清理。

跑:python tests/test_ui_check_write.py(真实分支需本地 Playwright Chromium)
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import ui_check  # noqa: E402
from core.interfaces import Verdict  # noqa: E402
from core.spec import ExecSpec  # noqa: E402

PAGE = """<!doctype html><html><head><meta charset=utf-8></head><body>
<div class="form-item"><span class="label">标题</span><input id="t"></div>
<button id="save">保存</button>
</body></html>"""


class _PageHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401  静默访问日志
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(PAGE.encode("utf-8"))


@contextlib.contextmanager
def _serve_page():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _spec(base: str, *, ui_extra: dict | None = None, **overrides) -> ExecSpec:
    ui = {"page_url": base + "/", "video": False, "wait_ms": 300,
          "page_model": [{"action": "text", "label": "标题", "value": "{{marker}}"}]}
    ui.update(ui_extra or {})
    fields = dict(
        case_id="TCW01", title="UI写入分支", kind="write", mode="ui",
        verify_status="human_verified", base_url=base,
        allowed_tables=["orders"], cleanup=[{"table": "orders", "column": "title"}],
    )
    fields.update(overrides)
    return ExecSpec(ui=ui, **fields)


class _FakeProber:
    """替换 ui_check.Prober:不启浏览器,用 preset 注入回放/校验结果。"""

    instances: list["_FakeProber"] = []
    preset: dict = {}

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.replay_results = [{"action": "text", "target": "标题", "ok": True, "heal": ""}]
        self.validation_errors: list[str] = []
        self.field_check = None
        self.visibility_check = None
        self.screenshots: list[dict] = []
        self.video_path = ""
        self._write = None
        self.probe_args = None
        _FakeProber.instances.append(self)

    def probe(self, url, **kwargs):
        self.probe_args = (url, kwargs)
        artifacts = str(self.kwargs["artifacts_dir"])
        self.screenshots = [{"name": "loaded", "path": artifacts + "/01_loaded.png"}]
        if self.kwargs.get("video_dir"):
            self.video_path = str(self.kwargs["video_dir"]) + "/replay.webm"
        for name, value in _FakeProber.preset.items():
            setattr(self, name, value)

    def pick_write_call(self):
        return self._write


@contextlib.contextmanager
def _fake_prober(**preset):
    _FakeProber.instances = []
    _FakeProber.preset = preset
    try:
        with patch.object(ui_check, "Prober", _FakeProber):
            yield
    finally:
        _FakeProber.preset = {}


def test_env_error_when_page_unreachable():
    result = ui_check.run_ui_write_spec(_spec("http://127.0.0.1:1"))
    assert result.verdict is Verdict.ENV_ERROR, result.verdict
    assert "页面渲染/回放异常" in result.details[0], result.details
    layer = result.report["layers"][0]
    assert layer["name"] == "渲染" and layer["ok"] is False


def test_real_replay_failure_marks_fail():
    with _serve_page() as base, tempfile.TemporaryDirectory() as tmp:
        spec = _spec(base, ui_extra={"page_model": [
            {"action": "text", "label": "不存在的字段ZZZ", "value": "{{marker}}"}]})
        result = ui_check.run_ui_write_spec(spec, run_dir=Path(tmp))
    assert result.verdict is Verdict.FAIL, (result.verdict, result.details)
    assert any("回放失败" in d for d in result.details), result.details
    layer = next(ly for ly in result.report["layers"] if ly["name"].startswith("UI 操作回放"))
    assert layer["ok"] is False and layer["rows"], layer


def test_validation_branch_without_db():
    with _fake_prober(validation_errors=["标题必填"]):
        spec = _spec("http://example.invalid", ui_extra={"expect_validation": ["必填"]})
        result = ui_check.run_ui_write_spec(spec)
        prober = _FakeProber.instances[-1]
    assert prober.kwargs["launch_mode"] == "isolated" and prober.kwargs["headless"] is True
    assert result.verdict is Verdict.PASS, (result.verdict, result.details)
    layer = next(ly for ly in result.report["layers"] if ly["name"] == "前端校验报错")
    assert layer["ok"] is True
    # 纯前端校验:不要求库腿,三源审计不应给出一致性结论
    assert result.audit["consistency_sources"] == {}


def test_validation_failure_downgrades_pass():
    with _fake_prober(validation_errors=["其它报错"]):
        spec = _spec("http://example.invalid", ui_extra={"expect_validation": ["必填"]})
        result = ui_check.run_ui_write_spec(spec)
    assert result.verdict is Verdict.FAIL, (result.verdict, result.details)


def test_field_check_failure_and_visibility_layer():
    bad_field = {"name": "字段联动", "ok": False,
                 "rows": [["金额", "100", "✗"]], "cols": ["字段", "期望", "判定"]}
    good_vis = {"name": "元素可见性", "ok": True, "rows": [["提交按钮", "可见", "✓"]],
                "cols": ["元素", "期望", "判定"]}
    with _fake_prober(field_check=(False, bad_field), visibility_check=(True, good_vis)):
        result = ui_check.run_ui_write_spec(_spec("http://example.invalid"))
    assert result.verdict is Verdict.FAIL, (result.verdict, result.details)
    assert any("字段校验不一致" in d for d in result.details), result.details
    names = [ly["name"] for ly in result.report["layers"]]
    assert "字段联动" in names and "元素可见性" in names, names


def test_write_layer_audit_and_evidence(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    fake_write = SimpleNamespace(method="POST", url="http://example.invalid/api/orders",
                                 status=201, response_json={"code": 0},
                                 request_body={"title": "AUTOTEST"})
    with _fake_prober(_write=fake_write):
        spec = _spec("http://example.invalid")
        result = ui_check.run_ui_write_spec(spec, run_dir=tmp_path)
    names = [ly["name"] for ly in result.report["layers"]]
    assert "提交接口" in names, names
    submit = next(ly for ly in result.report["layers"] if ly["name"] == "提交接口")
    assert submit["ok"] is True and "HTTP 201" in submit["actual"], submit
    assert result.audit["ui_triggered"] is True
    assert result.audit["ui_triggered_calls"][0]["status"] == 201
    assert result.report["evidence"]["screenshots"], result.report["evidence"]
    assert (tmp_path / "cases" / spec.case_id / "audit.json").is_file()


def test_strict_gate_downgrades_when_no_write_call():
    with _fake_prober(), patch.dict(os.environ, {"CROSSCHECK_STRICT_WALK": "1"}):
        result = ui_check.run_ui_write_spec(_spec("http://example.invalid"))
    assert result.verdict is Verdict.FAIL, (result.verdict, result.details)
    assert result.audit["strict_gate"] is True
    assert any("走单对账门禁" in d for d in result.details), result.details


def test_no_cleanup_notes_retained_data():
    with _fake_prober():
        result = ui_check.run_ui_write_spec(_spec("http://example.invalid"), no_cleanup=True)
    assert result.cleanup_ok is True
    layer = next(ly for ly in result.report["layers"] if ly["name"] == "数据清理")
    assert "已跳过清理" in layer["actual"], layer


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    with tempfile.TemporaryDirectory() as tmp:
        for test in tests:
            if "tmp_path" in test.__code__.co_varnames[:test.__code__.co_argcount]:
                test(Path(tmp) / test.__name__)
            else:
                test()
            print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— run_ui_write_spec 分支 {len(tests)} 组")


if __name__ == "__main__":
    main()
