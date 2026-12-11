"""
编排层分支:scripts/ui_test.run 的 BLOCKED / DEFERRED / INCONCLUSIVE / ENV_ERROR / NEEDS_INPUT。

已有 test_ui_test_e2e 覆盖 PASS 主路径;这里补它不走的判定分支——这些分支决定
"不该测的不测、测不了的说清楚",一旦被重构误改,报告会静默变成假通过或假失败。

跑:python tests/test_ui_test_orchestrator.py(需本地已装 Playwright Chromium)
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.ui_test import run  # noqa: E402


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = ("<html><body><button>详情</button><div id=order>订单编号</div>"
                "<script>document.querySelector('button').onclick=()=>"
                "document.getElementById('order').hidden=false</script></body></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


def _server(handler=_Page):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _args(cases: Path, url: str, workspace: Path, **overrides) -> SimpleNamespace:
    base = {"cases": str(cases), "url": url, "workspace": str(workspace), "session": None,
            "run_id": "orc", "only": None, "allow_write": False, "headed": False,
            "timeout_ms": 10000, "wait_ms": 50}
    base.update(overrides)
    return SimpleNamespace(**base)


def _cases(path: Path, rows: list[tuple[str, str, str]]) -> Path:
    lines = ["name,steps_text,expected_text"]
    for name, steps, expected in rows:
        quote = lambda text: '"' + text.replace('"', '""') + '"'  # noqa: E731
        lines.append(f"{name},{quote(steps)},{quote(expected)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_write_case_is_blocked_without_allow_write(tmp_path: Path):
    cases = _cases(tmp_path / "cases.csv", [
        ("TC1-提交", '点击"提交"', '"提交成功"'),
    ])
    report = run(_args(cases, "https://example.invalid/list", tmp_path / "ws"))
    assert report["status"] == "COMPLETED"
    assert report["counts"] == {"BLOCKED": 1}, report["counts"]
    case = report["cases"][0]
    assert "allow-write" in case["reason"]
    assert case["execution"] == {}
    assert case["acceptance"] == {"coverage": 0.0, "verdict": "NOT_RUN"}


def test_non_ui_case_is_deferred_not_executed(tmp_path: Path):
    cases = _cases(tmp_path / "cases.csv", [
        ("TC1-接口", "调用 /api/orders 查询", "返回 200"),
    ])
    report = run(_args(cases, "https://example.invalid/list", tmp_path / "ws"))
    assert report["counts"] == {"DEFERRED": 1}, report["counts"]
    case = report["cases"][0]
    assert case["case_id"] == "TC1"
    assert "未识别到 UI 场景" in case["reason"]


def test_env_error_when_page_unreachable(tmp_path: Path):
    server, thread = _server()
    port = server.server_port
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()   # 关掉监听套接字,确保是"连不上"而不是"卡到超时"
    cases = _cases(tmp_path / "cases.csv", [("TC1-详情", '点击"详情"', '显示"订单编号"')])
    report = run(_args(cases, f"http://127.0.0.1:{port}/", tmp_path / "ws", timeout_ms=3000))
    assert report["counts"] == {"ENV_ERROR": 1}, report["counts"]
    case = report["cases"][0]
    assert case["execution"]["browser_opened"] is False
    assert case["reason"]
    assert case["acceptance"] == {"coverage": 0.0, "verdict": "NOT_RUN"}


def test_unresolved_expectation_is_inconclusive_and_becomes_candidate(tmp_path: Path):
    server, thread = _server()
    cases = _cases(tmp_path / "cases.csv", [("TC1-规则", '点击"详情"', "状态映射符合业务规则")])
    try:
        report = run(_args(cases, f"http://127.0.0.1:{server.server_port}/", tmp_path / "ws"))
    finally:
        server.shutdown()
        thread.join(timeout=2)
    assert report["counts"] == {"INCONCLUSIVE": 1}, report["counts"]
    case = report["cases"][0]
    assert case["acceptance"]["coverage"] == 0.0
    assert case["acceptance"]["unresolved"] == ["状态映射符合业务规则"]
    assert case["exploration_candidates"], "未解析断言应落成待评审候选,而不是被丢弃"
    assets = list((tmp_path / "ws" / "knowledge_base" / "asset_candidates").glob("*.json"))
    assert len(assets) == len(case["exploration_candidates"])


def test_needs_input_for_missing_cases_and_empty_selection(tmp_path: Path):
    report = run(_args(tmp_path / "nope.csv", "https://example.invalid/list", tmp_path / "ws"))
    assert report["status"] == "NEEDS_INPUT"
    assert any(item["field"] == "cases" for item in report["missing_information"])

    cases = _cases(tmp_path / "cases.csv", [("TC1-详情", '点击"详情"', '显示"订单编号"')])
    report = run(_args(cases, "https://example.invalid/list", tmp_path / "ws", only="TC9"))
    assert report["status"] == "NEEDS_INPUT"
    assert any(item["field"] == "only" for item in report["missing_information"])


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    with tempfile.TemporaryDirectory() as tmp:
        for test in tests:
            directory = Path(tmp) / test.__name__
            directory.mkdir()
            test(directory)
            print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— ui_test 编排 {len(tests)} 组分支")


if __name__ == "__main__":
    main()
