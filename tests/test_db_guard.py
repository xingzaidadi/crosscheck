"""Phase 3 三.2:DB 读写护栏 —— 仅测试库 + AUTOTEST_ 命名空间 + 白名单表 + 行预算 + 残留门禁。"""
from __future__ import annotations

import sqlite3

import pytest

from core.db_guard import DbWriteGuard, DbWriteRejected, ResidueFound
from db.client import DbClient, WriteBudgetExceeded

MARK_A = "AUTOTEST_case_a_1700000000000"
MARK_B = "AUTOTEST_case_b_1700000000001"


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "guard.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT,
                             status TEXT, marker TEXT);
        CREATE TABLE lines (id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT, marker TEXT);
        CREATE TABLE notes (body TEXT);
        """
    )
    conn.commit()
    conn.close()
    url = f"sqlite:///{path.as_posix()}"
    client = DbClient(dsn_readonly=url, dsn_write=url)
    try:
        yield client
    finally:
        client.close()


def _guard(db, **overrides):
    kwargs = {"allowed_tables": ["orders", "lines"],
              "marker_columns": {"orders": "marker", "lines": "marker"},
              "max_rows": 5}
    kwargs.update(overrides)
    return DbWriteGuard(db, **kwargs)


def test_rejects_production_environment(db):
    with pytest.raises(DbWriteRejected):
        _guard(db, environment="prod")
    with pytest.raises(DbWriteRejected):
        _guard(db, environment="生产环境")


def test_rejects_table_outside_whitelist(db):
    guard = _guard(db)
    with pytest.raises(DbWriteRejected):
        guard.insert("notes", {"body": "x", "marker": MARK_A}, marker=MARK_A)
    with pytest.raises(DbWriteRejected):
        DbWriteGuard(db, allowed_tables=[])


def test_rejects_bad_marker_namespace(db):
    guard = _guard(db)
    with pytest.raises(DbWriteRejected):
        guard.insert("orders", {"code": "c", "marker": "case_a"}, marker="case_a")
    guard.insert("orders", {"code": "c", "status": "new", "marker": MARK_A}, marker=MARK_A)


def test_insert_requires_marker_value_in_marker_column(db):
    guard = _guard(db)
    with pytest.raises(DbWriteRejected):
        guard.insert("orders", {"code": "c", "status": "new"}, marker=MARK_A)
    with pytest.raises(DbWriteRejected):
        guard.insert("orders", {"code": "c", "marker": MARK_B}, marker=MARK_A)
    guard.insert("orders", {"code": "c", "status": "new", "marker": MARK_A}, marker=MARK_A)
    rows = db.query("SELECT code, status, marker FROM orders")
    assert rows == [{"code": "c", "status": "new", "marker": MARK_A}]


def test_budget_exceeded_rolls_back_whole_batch(db):
    guard = _guard(db, max_rows=2)
    guard.insert("orders", {"code": "1", "marker": MARK_A}, marker=MARK_A)
    with pytest.raises(WriteBudgetExceeded):
        guard.insert_many("orders", [{"code": "2", "marker": MARK_A},
                                     {"code": "3", "marker": MARK_A}], marker=MARK_A)
    assert db.query("SELECT COUNT(*) AS c FROM orders")[0]["c"] == 1


def test_update_and_delete_are_marker_scoped(db):
    guard = _guard(db)
    guard.insert("orders", {"code": "a", "status": "new", "marker": MARK_A}, marker=MARK_A)
    guard.insert("orders", {"code": "b", "status": "new", "marker": MARK_B}, marker=MARK_B)
    assert guard.update("orders", {"status": "done"}, marker=MARK_A) == 1
    assert guard.delete("orders", marker=MARK_B) == 1
    rows = db.query("SELECT code, status, marker FROM orders ORDER BY id")
    assert rows == [{"code": "a", "status": "done", "marker": MARK_A}]


def test_rollback_round_removes_everything_written(db):
    guard = _guard(db)
    guard.insert("orders", {"code": "a", "marker": MARK_A}, marker=MARK_A)
    guard.insert("lines", {"ref": "x", "marker": MARK_A}, marker=MARK_A)
    result = guard.rollback_round()
    assert result["deleted"] == 2
    assert db.query("SELECT COUNT(*) AS c FROM orders")[0]["c"] == 0
    assert db.query("SELECT COUNT(*) AS c FROM lines")[0]["c"] == 0
    assert guard.check_no_residue() == []


def test_residue_gate_reports_and_raises_on_leftovers(db):
    guard = _guard(db)
    guard.insert("orders", {"code": "a", "marker": MARK_A}, marker=MARK_A)
    left = guard.check_no_residue()
    assert left == [{"table": "orders", "column": "marker", "value": MARK_A}]
    with pytest.raises(ResidueFound) as excinfo:
        guard.require_no_residue()
    assert MARK_A in str(excinfo.value)


def test_history_records_operations_without_secrets(db):
    guard = _guard(db)
    guard.insert("orders", {"code": "a", "marker": MARK_A}, marker=MARK_A)
    guard.delete("orders", marker=MARK_A)
    ops = [(item["op"], item["table"], item["marker"], item["rows"]) for item in guard.history]
    assert ops == [("insert", "orders", MARK_A, 1), ("delete", "orders", MARK_A, 1)]
