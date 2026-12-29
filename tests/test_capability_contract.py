"""Phase 3 三.2:capability pack 标准 —— 契约校验 + 执行 + 失败定位到 capability/action。"""
from __future__ import annotations

import sqlite3

import pytest

from core.capability_contract import run_capability, validate_capability_pack
from core.db_guard import DbWriteGuard
from db.client import DbClient

MARK = "AUTOTEST_run-1_r1_seed"


def _spec(**overrides):
    spec = {
        "capability": "order_seed",
        "domain": "order",
        "version": "1.0",
        "preconditions": ["db 可写", "账号具备造数权限"],
        "idempotency": "round_scoped",
        "allowed_tables": ["orders"],
        "actions": [
            {"type": "db_write", "name": "insert_order", "table": "orders",
             "marker_column": "marker",
             "rows": [{"code": "C-001", "status": "new", "marker": "{marker}"}],
             "max_rows": 5},
            {"type": "api", "name": "submit", "method": "POST", "path": "/api/orders",
             "body": {"code": "C-001"}},
            {"type": "db_verify", "name": "check_status", "table": "orders",
             "query": "SELECT status FROM orders WHERE marker = :marker",
             "expect": {"rows": 1}},
        ],
        "outputs": ["order_id"],
        "cleanup": [{"type": "delete_by_marker", "table": "orders", "column": "marker"}],
        "evidence": ["request_id", "db_rows"],
    }
    spec.update(overrides)
    return spec


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "cap.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, "
        "status TEXT, marker TEXT);"
    )
    conn.commit()
    conn.close()
    url = f"sqlite:///{path.as_posix()}"
    client = DbClient(dsn_readonly=url, dsn_write=url)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture()
def guard(db):
    return DbWriteGuard(db, allowed_tables=["orders"],
                        marker_columns={"orders": "marker"}, max_rows=10)


def test_valid_pack_has_no_errors():
    assert validate_capability_pack({"capabilities": [_spec()]}) == []


def test_missing_required_fields_are_reported_with_capability_name():
    errors = validate_capability_pack({"capabilities": [{}, _spec(capability="bad_seed",
                                                                   domain="")]})
    text = "\n".join(errors)
    for field in ("capability", "domain", "version", "actions", "idempotency",
                  "cleanup", "evidence"):
        assert field in text, field
    assert "bad_seed" in text
    assert validate_capability_pack({"capabilities": []}) != []


def test_db_write_requires_whitelist_marker_budget_and_cleanup():
    not_whitelisted = _spec(actions=[
        {"type": "db_write", "table": "payments", "marker_column": "marker",
         "rows": [{"marker": "{marker}"}], "max_rows": 5}])
    assert any("allowed_tables" in e for e in validate_capability_pack(
        {"capabilities": [not_whitelisted]}))

    no_placeholder = _spec(actions=[
        {"type": "db_write", "table": "orders", "marker_column": "marker",
         "rows": [{"marker": "fixed"}], "max_rows": 5}])
    assert any("{marker}" in e for e in validate_capability_pack({"capabilities": [no_placeholder]}))

    over_budget = _spec(actions=[
        {"type": "db_write", "table": "orders", "marker_column": "marker",
         "rows": [{"marker": "{marker}"}, {"marker": "{marker}"}], "max_rows": 1}])
    assert validate_capability_pack({"capabilities": [over_budget]}) != []

    no_cleanup = _spec(cleanup=[{"type": "compensate", "capability": "order_seed"}])
    assert any("delete_by_marker" in e
               for e in validate_capability_pack({"capabilities": [no_cleanup]}))


def test_db_verify_rejects_writing_sql():
    for sql in ("DELETE FROM orders", "UPDATE orders SET status = 'x'",
                "INSERT INTO orders (code) VALUES ('x')"):
        bad = _spec(actions=[{"type": "db_verify", "name": "v", "table": "orders",
                              "query": sql, "expect": {"rows": 0}}])
        assert validate_capability_pack({"capabilities": [bad]}) != [], sql


def test_api_action_requires_method_and_path():
    bad = _spec(actions=[{"type": "api", "name": "submit", "method": "FETCH",
                          "path": "api/no-slash"}])
    errors = validate_capability_pack({"capabilities": [bad]})
    assert any("method" in e for e in errors)
    assert any("path" in e for e in errors)


def test_unknown_action_type_is_rejected():
    bad = _spec(actions=[{"type": "shell", "name": "run"}])
    assert any("shell" in e for e in validate_capability_pack({"capabilities": [bad]}))


def test_execute_runs_actions_in_order_and_collects_outputs(db, guard):
    calls = []

    def api(method, path, body=None):
        calls.append((method, path))
        return {"status": 200, "body": {"order_id": 42}}

    result = run_capability(_spec(), inputs={"marker": MARK}, db=db, guard=guard, api=api)
    assert result["ok"] is True
    assert result["capability"] == "order_seed"
    assert calls == [("POST", "/api/orders")]
    assert result["outputs"]["submit"]["body"] == {"order_id": 42}
    assert result["outputs"]["check_status"]["rows"] == 1
    rows = db.query("SELECT code, status, marker FROM orders")
    assert rows == [{"code": "C-001", "status": "new", "marker": MARK}]
    assert result["cleanup_plan"] == [
        {"type": "delete_by_marker", "table": "orders", "column": "marker"}]
    assert result["evidence"]["written"] == [{"table": "orders", "rows": 1}]


def test_failure_localizes_to_capability_and_action(db, guard):
    def api(method, path, body=None):
        return {"status": 500, "body": {"error": "boom"}}

    result = run_capability(_spec(), inputs={"marker": MARK}, db=db, guard=guard, api=api)
    assert result["ok"] is False
    assert result["capability"] == "order_seed"
    assert result["failed_action"]["name"] == "submit"
    assert result["failed_action"]["type"] == "api"
    assert "submit" in result["error"] and "order_seed" in result["error"]


def test_db_write_failure_is_localized_and_reported(db, guard):
    result = run_capability(_spec(), inputs={"marker": "bad-marker"}, db=db, guard=guard,
                            api=lambda *a, **k: {"status": 200, "body": {}})
    assert result["ok"] is False
    assert result["failed_action"]["name"] == "insert_order"
    assert "AUTOTEST" in result["error"]


def test_marker_is_required_for_db_write_actions(db, guard):
    result = run_capability(_spec(), inputs={}, db=db, guard=guard,
                            api=lambda *a, **k: {"status": 200, "body": {}})
    assert result["ok"] is False
    assert result["failed_action"]["type"] == "db_write"
