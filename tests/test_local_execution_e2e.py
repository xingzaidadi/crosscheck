"""P1 端到端:真实浏览器 + 登录态 + UI/API/SQLite 断言 + 报告 + 失败归因。

用本地 HTTP 服务 + SQLite 模拟一套"需要登录的订单系统",走完整的
`case-run --compiled` 执行链(与 CI 里同一入口),验证上一轮指出的 P1 缺口:
  - 声明式凭据登录后拿到登录态并复用到后续运行;
  - 编译步骤真的驱动浏览器执行,UI 严格断言、抓包 API 断言、只读库断言同台判定;
  - summary / coverage / run_quality / HTML 报告 / 证据截图与 trace 全部落盘;
  - 定位失效、断言失败、环境缺失三类失败能区分并保留现场证据。
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ACCOUNT = "demo"
PASSWORD = "demo"

LOGIN_HTML = """<!doctype html><meta charset=utf-8><title>账号认证</title>
<input id=account name=account placeholder=账号>
<input id=password name=password type=password placeholder=密码>
<button id=submit>提交</button>
<script>
document.getElementById('submit').onclick=function(){
  if(document.getElementById('account').value==='%s'
     && document.getElementById('password').value==='%s'){
    document.cookie='e2e_session=ok;path=/';
    location.href='/orders';
  } else { document.title='认证失败'; }
};
</script>""" % (ACCOUNT, PASSWORD)

ORDERS_HTML = """<!doctype html><meta charset=utf-8><title>订单中心</title>
<h1 id=title>订单列表</h1>
<button id=refresh data-testid=refresh>刷新</button>
<p id=summary>共 3 条订单</p>
<table id=orderTable>
<thead><tr><th>订单号</th><th>状态</th></tr></thead>
<tbody>
<tr><td>ORD-1001</td><td>已完成</td></tr>
<tr><td>ORD-1002</td><td>待审核</td></tr>
<tr><td>ORD-1003</td><td>已取消</td></tr>
</tbody></table>
<script>
fetch('/api/orders').then(function(r){return r.json();});
document.getElementById('refresh').onclick=function(){
  document.getElementById('summary').textContent='共 3 条订单';
};
</script>"""

VUE_SOURCE = """<template>
  <el-button id="refresh">刷新</el-button>
  <el-button>{{ t('order.export') }}</el-button>
</template>
"""


class OrdersHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002  静默测试服务日志
        return

    def _cookie_ok(self) -> bool:
        return "e2e_session=ok" in str(self.headers.get("Cookie") or "")

    def _send(self, code: int, body: bytes, content_type: str, extra=None) -> None:
        self.send_response(code)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/login":
            self._send(200, LOGIN_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path in {"/", "/orders"}:
            if not self._cookie_ok():
                self._send(302, b"", "text/plain", {"location": "/login"})
                return
            self._send(200, ORDERS_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/orders":
            if not self._cookie_ok():
                self._send(401, b'{"error": "auth required"}', "application/json")
                return
            body = json.dumps({"total": 3, "orders": [
                {"order_no": "ORD-1001", "status": "已完成"},
                {"order_no": "ORD-1002", "status": "待审核"},
                {"order_no": "ORD-1003", "status": "已取消"},
            ]}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        self._send(404, b"not found", "text/plain")


def _start_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), OrdersHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server, thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _profile_yaml(site: str, base: str, *, db_name: str = "") -> str:
    lines = [
        f"site: {site}",
        f"base_url: {base}",
        "login:",
        "  mode: credential",
        f"  login_url: {base}/login",
        f"  liveness_url: {base}/orders",
        '  logged_in_selector: "#orderTable"',
        "  steps:",
        f"    - goto: {{url: '{base}/login'}}",
        '    - fill: {selector: "#account", value_from: account}',
        '    - fill: {selector: "#password", value_from: password}',
        '    - click: {selector: "#submit"}',
        '    - wait_for: {selector: "#orderTable"}',
    ]
    if db_name:
        lines += ["db:", f"  readonly: {db_name}"]
    return "\n".join(lines) + "\n"


def _workspace(root: Path, base: str, *, with_db: bool, site: str = "e2e") -> Path:
    workspace = root / "ws"
    (workspace / "profiles").mkdir(parents=True, exist_ok=True)
    (workspace / "profiles" / f"{site}.yaml").write_text(
        _profile_yaml(site, base, db_name="e2e_db" if with_db else ""), encoding="utf-8")
    if with_db:
        database = workspace / "e2e.sqlite3"
        connection = sqlite3.connect(database)
        try:
            connection.execute("CREATE TABLE orders(order_no TEXT PRIMARY KEY, status TEXT)")
            connection.executemany("INSERT INTO orders(order_no, status) VALUES (?, ?)", [
                ("ORD-1001", "已完成"), ("ORD-1002", "待审核"), ("ORD-1003", "已取消")])
            connection.commit()
        finally:
            connection.close()
        (workspace / "config").mkdir(exist_ok=True)
        dsn = "sqlite:///" + database.as_posix()
        (workspace / "config" / "db.yaml").write_text(
            f"readonly:\n  dsn: \"{dsn}\"\n", encoding="utf-8")
    (workspace / "vue").mkdir(exist_ok=True)
    (workspace / "vue" / "OrderView.vue").write_text(VUE_SOURCE, encoding="utf-8")
    return workspace


def _case_yaml(case_id: str, base: str, *, steps: str, oracles: str) -> str:
    return "\n".join([
        "schema_version: 2",
        f"case_id: {case_id}",
        f"title: {case_id} 本地端到端",
        "traceability:",
        "  requirements: [R1]",
        "  rules: [RULE-1]",
        "  risks: []",
        "intent: {under_test: 订单列表}",
        "preconditions: []",
        "action: {capability: order.list}",
        "write_risk: read",
        "steps:",
        f'  - {{action: page, value: "{base}/orders"}}',
        steps,
        "oracles:",
        oracles,
        "risk: read_only",
        "wait: {}",
        "open_questions: []",
        "",
    ])


def _pass_oracles() -> str:
    return "\n".join([
        "  - id: ui-summary",
        "    subject: 汇总文案",
        "    operator: equals",
        "    expected: 共 3 条订单",
        "    proof: ui",
        "    strength: strict",
        "    source: 需求 R1",
        '    exec: {kind: text_equals, selector: "#summary", value: "共 3 条订单"}',
        "  - id: ui-count",
        "    subject: 订单行数",
        "    operator: equals",
        "    expected: 3",
        "    proof: ui",
        "    strength: strict",
        "    source: 需求 R1",
        '    exec: {kind: count, selector: "#orderTable tbody tr", value: 3}',
        "  - id: api-status",
        "    subject: 订单接口状态",
        "    operator: equals",
        "    expected: 200",
        "    proof: api",
        "    strength: strict",
        "    source: 需求 R1",
        "    exec: {kind: api_status, method: GET, path_template: /api/orders, value: 200}",
        "  - id: api-total",
        "    subject: 订单接口总数",
        "    operator: equals",
        "    expected: 3",
        "    proof: api",
        "    strength: strict",
        "    source: 需求 R1",
        "    exec: {kind: api_field, method: GET, path_template: /api/orders, field_path: total, value: 3}",
        "  - id: db-status",
        "    subject: 首单状态",
        "    operator: equals",
        "    expected: 已完成",
        "    proof: db",
        "    strength: strict",
        "    source: 需求 R1",
        "    exec:",
        "      kind: db_scalar",
        "      db: e2e_db",
        "      table: orders",
        "      column: status",
        "      where: \"order_no = 'ORD-1001'\"",
        "      value: 已完成",
        "  - id: db-row",
        "    subject: 订单行存在",
        "    operator: equals",
        "    expected: true",
        "    proof: db",
        "    strength: strict",
        "    source: 需求 R1",
        "    exec: {kind: db_row_exists, db: e2e_db, table: orders, where: {order_no: ORD-1001}}",
    ])


def _write_cases(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _run_case_run(workspace: Path, cases: Path, run_id: str, *, site: str = "e2e",
                  url: str = "") -> subprocess.CompletedProcess:
    command = [sys.executable, str(ROOT / "crosscheck_cli.py"), "case-run",
               "--compiled", "--cases", str(cases), "--workspace", str(workspace),
               "--source", str(workspace / "vue"), "--run-id", run_id,
               "--browser", "chromium"]
    if site:
        command += ["--site", site]
    if url:
        command += ["--url", url]
    environment = dict(os.environ)
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONPATH"] = str(ROOT)
    environment[f"VTA_CRED_E2E__ACCOUNT"] = ACCOUNT
    environment[f"VTA_CRED_E2E__PASSWORD"] = PASSWORD
    return subprocess.run(command, cwd=str(ROOT), env=environment,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)


def _summary(workspace: Path, run_id: str) -> dict:
    path = workspace / "reports" / "case-runs" / run_id / "summary.json"
    assert path.is_file(), f"summary.json 未生成: {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_compiled_case_run_executes_login_ui_api_db_and_writes_reports(tmp_path):
    server, thread = _start_server()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        workspace = _workspace(tmp_path, base, with_db=True)
        cases = _write_cases(tmp_path / "cases" / "pass.yaml", _case_yaml(
            "E2E-PASS-01", base,
            steps='  - {action: click, target: "刷新"}',
            oracles=_pass_oracles()))
        proc = _run_case_run(workspace, cases, "e2e-pass")
        assert proc.returncode == 0, proc.stdout + proc.stderr

        summary = _summary(workspace, "e2e-pass")
        report_dir = workspace / "reports" / "case-runs" / "e2e-pass"
        assert summary["status"] == "PASSED", summary
        case = summary["cases"][0]
        assert case["verdict"] == "PASS", case
        assert case["layers"]["api"]["status"] == "PASSED", case["layers"]
        assert case["layers"]["db"]["status"] == "PASSED", case["layers"]

        # 登录态:凭据登录生成并复用 session 文件
        assert (workspace / ".auth" / "e2e.json").is_file()

        # 绑定:源码 selector 注入编译步骤;未解析的 i18n 文案作为缺口留档
        plan = json.loads((report_dir / "compiled_plan.json").read_text(encoding="utf-8"))
        assert plan["ui_bindings"]["count"] >= 1
        assert plan["ui_bindings"]["unresolved_count"] == 1

        # 产物:coverage / 评分 JSON+MD / HTML 报告
        assert (report_dir / "coverage.json").is_file()
        quality = json.loads((report_dir / "run_quality.json").read_text(encoding="utf-8"))
        assert quality["grade"] in {"A", "B", "C", "D"}
        assert (report_dir / "run_quality.md").is_file()
        assert list(report_dir.glob("*.html")), "HTML 报告未生成"

        # 证据:截图、trace、API 抓包、质量报告
        evidence = report_dir / "cases" / "E2E-PASS-01"
        for name in ("before.png", "after.png", "trace.json",
                     "api-events.json", "quality.json"):
            assert (evidence / name).is_file(), f"缺少证据 {name}"
    finally:
        _stop_server(server, thread)


def test_failures_are_attributed_and_keep_on_site_evidence(tmp_path):
    server, thread = _start_server()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        workspace = _workspace(tmp_path, base, with_db=True)

        fail_dir = tmp_path / "cases" / "fail"
        _write_cases(fail_dir / "locate.yaml", _case_yaml(
            "E2E-LOCATE-01", base,
            steps='  - {action: click, target: "不存在的按钮"}',
            oracles="\n".join([
                "  - id: ui-summary", "    subject: 汇总文案", "    operator: equals",
                "    expected: 共 3 条订单", "    proof: ui", "    strength: strict",
                "    source: 需求 R1",
                '    exec: {kind: text_equals, selector: "#summary", value: "共 3 条订单"}',
            ])))
        _write_cases(fail_dir / "wrong.yaml", _case_yaml(
            "E2E-ASSERT-01", base, steps="",
            oracles="\n".join([
                "  - id: ui-summary", "    subject: 汇总文案", "    operator: equals",
                "    expected: 共 99 条订单", "    proof: ui", "    strength: strict",
                "    source: 需求 R1",
                '    exec: {kind: text_equals, selector: "#summary", value: "共 99 条订单"}',
            ])))
        proc = _run_case_run(workspace, fail_dir, "e2e-fail")
        # 存在真实失败用例时,运行结果必须非 0(不能把 FAILED 当成功退出)。
        assert proc.returncode == 1, proc.stdout + proc.stderr

        summary = _summary(workspace, "e2e-fail")
        report_dir = workspace / "reports" / "case-runs" / "e2e-fail"
        rows = {row["case_id"]: row for row in summary["cases"]}
        # 目标控件不存在时规划器拒绝盲点(安全闸),归因仍是"定位失效",而不是环境问题。
        assert rows["E2E-LOCATE-01"]["status"] == "BLOCKED"
        assert "no safe semantic path" in rows["E2E-LOCATE-01"]["reason"]
        assert rows["E2E-ASSERT-01"]["status"] == "FAILED"
        # 定位失效的现场证据(trace)必须落盘,失败才可定位。
        assert (report_dir / "cases" / "E2E-LOCATE-01" / "trace.json").is_file()

        quality = json.loads((report_dir / "run_quality.json").read_text(encoding="utf-8"))
        attribution = quality["facts"]["failure_attribution"]
        assert attribution["locator"] >= 1
        assert attribution["assertion"] >= 1
        assert quality["facts"]["failure_locatable"]["rate"] > 0

        # 环境缺失:workspace 没有 config/db.yaml → DB 层 NEEDS_CONFIG,整体 INCONCLUSIVE
        bare = _workspace(tmp_path / "bare", base, with_db=False)
        db_case = _write_cases(tmp_path / "cases" / "db.yaml", _case_yaml(
            "E2E-ENV-DB-01", base, steps="",
            oracles="\n".join([
                "  - id: ui-summary", "    subject: 汇总文案", "    operator: equals",
                "    expected: 共 3 条订单", "    proof: ui", "    strength: strict",
                "    source: 需求 R1",
                '    exec: {kind: text_equals, selector: "#summary", value: "共 3 条订单"}',
                "  - id: db-status", "    subject: 首单状态", "    operator: equals",
                "    expected: 已完成", "    proof: db", "    strength: strict",
                "    source: 需求 R1",
                "    exec: {kind: db_scalar, db: e2e_db, table: orders, column: status, value: 已完成}",
            ])))
        proc = _run_case_run(bare, db_case, "e2e-env-db", site="e2e")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        env_summary = _summary(bare, "e2e-env-db")
        env_case = env_summary["cases"][0]
        assert env_case["status"] == "INCONCLUSIVE", env_case
        assert env_summary["results"][0]["layers"]["db"]["status"] == "NEEDS_CONFIG"

        # 环境不可达:没有 profile,URL 指向关闭端口 → 执行异常收敛成 ENV_ERROR
        dead = _free_port()
        reach = _write_cases(tmp_path / "cases" / "reach.yaml", _case_yaml(
            "E2E-ENV-URL-01", base, steps="",
            oracles="\n".join([
                "  - id: ui-summary", "    subject: 汇总文案", "    operator: equals",
                "    expected: 共 3 条订单", "    proof: ui", "    strength: strict",
                "    source: 需求 R1",
                '    exec: {kind: text_equals, selector: "#summary", value: "共 3 条订单"}',
            ])))
        dead_ws = tmp_path / "dead"
        dead_ws.mkdir()
        proc = _run_case_run(dead_ws, reach, "e2e-env-url", site="",
                             url=f"http://127.0.0.1:{dead}")
        # 环境不可达不能当成功退出:CI 必须看到红灯。
        assert proc.returncode == 1, proc.stdout + proc.stderr
        reach_summary = _summary(dead_ws, "e2e-env-url")
        assert reach_summary["results"][0]["status"] == "ENV_ERROR", reach_summary["results"]
        quality = json.loads((dead_ws / "reports" / "case-runs" / "e2e-env-url"
                              / "run_quality.json").read_text(encoding="utf-8"))
        assert quality["facts"]["failure_attribution"]["environment"] >= 1
    finally:
        _stop_server(server, thread)
