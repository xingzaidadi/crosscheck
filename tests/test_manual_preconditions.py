"""前置条件分流回归:散文前置说明不是造数步骤,不能当 data_prep 执行。

缺陷(P3 表格数据前置):
  用例写「列表中存在一条待审批单据」这类前置,case_compile 把它放进 preconditions;
  to_legacy_execution 又把 preconditions 原样塞进 execution.data_prep,
  engine 的 _run_setup 对字符串调 .get() → AttributeError,整条用例被记成
  ENV_ERROR「执行异常」,真正要测的功能根本没跑。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.case_v2 import migrate_v1, to_legacy_execution  # noqa: E402
from core.engine import run_write_spec, spec_to_testcase  # noqa: E402
from core.interfaces import Verdict  # noqa: E402
from core.spec import ExecSpec  # noqa: E402

PROSE = "列表中存在一条待审批单据"
PREP = {"method": "POST", "url": "/prepare", "body": {}}


def _v2(preconditions, execution=None):
    return {
        "schema_version": 2, "case_id": "TC-P3-1", "title": "审批单据",
        "traceability": {}, "intent": {"under_test": "approve"},
        "preconditions": list(preconditions),
        "action": {"capability": "ui_run", "inputs": {}},
        "oracles": [],
        "execution": dict(execution or {}),
    }


def test_prose_preconditions_are_not_executable_data_prep():
    projected = to_legacy_execution(_v2([PROSE, "用户已登录"]))
    execution = projected["execution"]
    assert execution["data_prep"] == [], execution["data_prep"]
    assert execution["manual_preconditions"] == [PROSE, "用户已登录"]
    # 原文仍保留在 projected.preconditions,报告可引用
    assert projected["preconditions"] == [PROSE, "用户已登录"]


def test_structured_prep_step_stays_executable_alongside_prose():
    projected = to_legacy_execution(_v2([PROSE, PREP]))
    execution = projected["execution"]
    assert execution["data_prep"] == [PREP]
    assert execution["manual_preconditions"] == [PROSE]


def test_authored_data_prep_is_kept_and_prose_moved_out():
    projected = to_legacy_execution(_v2([PROSE], {"data_prep": [PREP, "缩影散文"]}))
    execution = projected["execution"]
    assert execution["data_prep"] == [PREP]
    assert set(execution["manual_preconditions"]) == {PROSE, "缩影散文"}


def test_migrate_v1_lifts_data_preconditions_into_case_preconditions():
    case = {"schema_version": 1, "case_id": "c1", "title": "t", "status": "draft",
            "layers": {"required": ["ui"]}, "actions": [], "assertions": {},
            "data": {"preconditions": [PROSE]}}
    migrated = migrate_v1(case)
    assert migrated["preconditions"] == [PROSE]


def test_migrate_v1_normalizes_string_preconditions():
    migrated = migrate_v1({"schema_version": 1, "case_id": "c2", "title": "t",
                           "preconditions": f"{PROSE}\n用户已登录"})
    assert migrated["preconditions"] == [PROSE, "用户已登录"]


# ── 执行侧:散文前置不崩溃、不误判 ENV_ERROR,并在报告里说明需人工准备 ──


class _Handler(BaseHTTPRequestHandler):
    db_path = ""

    def log_message(self, *args):
        pass

    def do_POST(self):
        from sqlalchemy import create_engine, text

        length = int(self.headers.get("Content-Length", 0) or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        engine = create_engine(f"sqlite:///{self.db_path}")
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO t (name) VALUES (:name)"),
                         {"name": body.get("name", "")})
        engine.dispose()
        payload = json.dumps({"code": 0, "data": {"name": body.get("name", "")}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)


def _serve(db_path: str):
    handler = type("_BoundHandler", (_Handler,), {"db_path": db_path})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_spec_to_testcase_carries_manual_preconditions():
    spec = ExecSpec(case_id="PC1", manual_preconditions=[PROSE])
    case = spec_to_testcase(spec)
    assert case.raw["manual_preconditions"] == [PROSE]


def test_prose_data_prep_does_not_crash_execution(tmp_path: Path):
    from sqlalchemy import create_engine, text

    from db.client import DbClient

    dsn = f"sqlite:///{(tmp_path / 'p3.db').as_posix()}"
    engine = create_engine(dsn)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)"))
    engine.dispose()
    db = DbClient(dsn_readonly=dsn, dsn_write=dsn)
    server, base = _serve((tmp_path / "p3.db").as_posix())
    try:
        spec = ExecSpec(
            case_id="PC2", title="散文前置不崩溃", kind="write", mode="api",
            verify_status="human_verified", base_url=base,
            data_prep=[PROSE],
            manual_preconditions=[PROSE],
            request={"method": "POST", "url": "/do",
                     "body": {"name": "{{AUTOTEST_标记值}}"}},
            assertions={"db": [{"table": "t", "where": "name='{{AUTOTEST_标记值}}'",
                                "row_count": 1}]},
            cleanup=[{"table": "t", "column": "name"}], allowed_tables=["t"])
        result = run_write_spec(spec, db, registry_path=str(tmp_path / "registry.json"))
        assert result.verdict is Verdict.PASS, (result.verdict, result.details)
        assert not any("执行异常" in item for item in result.details), result.details
        assert any("人工前置条件" in item and PROSE in item for item in result.report["did"])
    finally:
        db.close()
        server.shutdown()
        server.server_close()
