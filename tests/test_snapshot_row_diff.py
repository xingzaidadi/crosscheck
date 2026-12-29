"""Phase 3 三.2:行级快照 diff —— 主键集合 + 行内容 hash,未声明变化 → FAIL。"""
from __future__ import annotations

import sqlite3

import pytest

from core import snapshot as snap
from core.interfaces import Expected, Verdict
from db.client import DbClient

MARK = "AUTOTEST_case_1_1700000000000"


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "row_diff.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE orders (id INTEGER PRIMARY KEY, code TEXT, status TEXT);
        CREATE TABLE notes (body TEXT);
        CREATE TABLE shipments (id INTEGER PRIMARY KEY, ref TEXT);
        CREATE TABLE pairs (a INTEGER, b INTEGER, v TEXT, PRIMARY KEY (a, b));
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


def test_primary_key_lists_sqlite_key_columns(db):
    assert db.primary_key("orders") == ["id"]
    assert db.primary_key("pairs") == ["a", "b"]
    assert db.primary_key("notes") == []


def test_primary_key_unknown_table_is_empty(db):
    assert db.primary_key("no_such_table") == []


def test_row_hash_is_column_order_independent():
    assert snap.row_hash({"a": 1, "b": "x"}) == snap.row_hash({"b": "x", "a": 1})
    assert snap.row_hash({"a": 1}) != snap.row_hash({"a": 2})


def test_row_diff_classifies_inserted_updated_deleted():
    before = {("1",): snap.row_hash({"id": 1, "v": "a"}),
              ("2",): snap.row_hash({"id": 2, "v": "b"})}
    after = {("1",): snap.row_hash({"id": 1, "v": "a2"}),
             ("3",): snap.row_hash({"id": 3, "v": "c"})}
    diff = snap.diff_rows(before, after)
    assert diff == {"inserted": [("3",)], "deleted": [("2",)], "updated": [("1",)]}


def _guard(db):
    return snap.SnapshotGuard(db, full_scan=False)


def test_undeclared_insert_fails_with_primary_key(db):
    expected = Expected(allowed_tables=["orders"],
                        declared_row_changes=[{"table": "shipments", "change": "delete"}])
    guard = _guard(db)
    guard.snapshot_before(expected)
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (:i, :c, :s)",
                     {"i": 1, "c": "plain", "s": "new"})
    verdict, details = guard.snapshot_after(expected, MARK)
    assert verdict == Verdict.FAIL
    text = " ".join(details)
    assert "orders" in text and "insert" in text and "1" in text


def test_declared_marker_insert_passes_but_unmarked_insert_fails(db):
    expected = Expected(allowed_tables=["orders"],
                        declared_row_changes=[{"table": "orders", "change": "insert"}])
    guard = _guard(db)
    guard.snapshot_before(expected)
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (:i, :c, :s)",
                     {"i": 1, "c": MARK, "s": "new"})
    assert guard.snapshot_after(expected, MARK) == (Verdict.PASS, [])

    guard2 = _guard(db)
    expected2 = Expected(allowed_tables=["orders"],
                         declared_row_changes=[{"table": "orders", "change": "insert"}])
    guard2.snapshot_before(expected2)
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (:i, :c, :s)",
                     {"i": 2, "c": "no-marker", "s": "new"})
    verdict, details = guard2.snapshot_after(expected2, MARK)
    assert verdict == Verdict.FAIL
    text = " ".join(details)
    assert "insert" in text and "2" in text


def test_undeclared_update_and_delete_are_detected(db):
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (1, 'KEEP', 'old')")
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (3, 'DROP', 'old')")
    expected = Expected(allowed_tables=["orders"],
                        declared_row_changes=[{"table": "orders", "change": "insert"}])
    guard = _guard(db)
    guard.snapshot_before(expected)
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (2, :c, 'new')", {"c": MARK})
    db.execute_write("UPDATE orders SET status = 'changed' WHERE id = 1")
    db.execute_write("DELETE FROM orders WHERE id = 3")
    verdict, details = guard.snapshot_after(expected, MARK)
    assert verdict == Verdict.FAIL
    text = " ".join(details)
    assert "update" in text and "delete" in text and "orders" in text
    assert "pk=(1)" in text and "pk=(3)" in text


def test_declared_update_and_delete_pass_with_matching_declaration(db):
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (1, 'KEEP', 'old')")
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (3, 'DROP', 'old')")
    expected = Expected(allowed_tables=["orders"], declared_row_changes=[
        {"table": "orders", "change": "any", "contains": ""}])
    guard = _guard(db)
    guard.snapshot_before(expected)
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (2, :c, 'new')", {"c": MARK})
    db.execute_write("UPDATE orders SET status = 'changed' WHERE id = 1")
    db.execute_write("DELETE FROM orders WHERE id = 3")
    assert guard.snapshot_after(expected, MARK) == (Verdict.PASS, [])


def test_declared_max_rows_budget_is_enforced(db):
    expected = Expected(allowed_tables=["orders"], declared_row_changes=[
        {"table": "orders", "change": "insert", "max_rows": 1}])
    guard = _guard(db)
    guard.snapshot_before(expected)
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (1, :c, 'new')", {"c": MARK})
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (2, :c, 'new')", {"c": MARK})
    verdict, details = guard.snapshot_after(expected, MARK)
    assert verdict == Verdict.FAIL
    assert "max_rows=1" in " ".join(details)


def test_table_without_primary_key_falls_back_to_count_inside_allowed(db):
    expected = Expected(allowed_tables=["orders", "notes"],
                        declared_row_changes=[{"table": "orders", "change": "any"}])
    guard = _guard(db)
    guard.snapshot_before(expected)
    db.execute_write("INSERT INTO notes (body) VALUES ('loose row')")
    assert guard.snapshot_after(expected, MARK) == (Verdict.PASS, [])


def test_count_mode_unchanged_without_declarations(db):
    expected = Expected(allowed_tables=["orders"])
    guard = _guard(db)
    guard.snapshot_before(expected)
    db.execute_write("INSERT INTO orders (id, code, status) VALUES (1, :c, 'new')", {"c": MARK})
    assert guard.snapshot_after(expected, MARK) == (Verdict.PASS, [])

    guard2 = snap.SnapshotGuard(db, full_scan=True)
    guard2.snapshot_before(expected)
    db.execute_write("INSERT INTO shipments (id, ref) VALUES (1, 'oops')")
    verdict, details = guard2.snapshot_after(expected, MARK)
    assert verdict == Verdict.FAIL
    assert "shipments" in " ".join(details)


def test_full_scan_still_flags_new_table_in_row_mode(db):
    expected = Expected(allowed_tables=["orders"],
                        declared_row_changes=[{"table": "orders", "change": "any"}])
    guard = snap.SnapshotGuard(db, full_scan=True)
    guard.snapshot_before(expected)
    db.execute_write("CREATE TABLE surprise (id INTEGER PRIMARY KEY)")
    verdict, details = guard.snapshot_after(expected, MARK)
    assert verdict == Verdict.FAIL
    assert "surprise" in " ".join(details)
