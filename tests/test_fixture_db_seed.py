"""Phase 3 三.2:fixture recipe 读写升级 —— db_seed 造数(护栏 + 回读 + 清理)。"""
from __future__ import annotations

import json
import sqlite3

import pytest

from core.fixture_registry import (cleanup_seeded, recipe_errors, resolve_recipe,
                                   resolve_recipes)
from core.residue import scan_residue
from db.client import DbClient

MARK = "AUTOTEST_run-1_r1_fixture"


def _seed_recipe(**overrides):
    recipe = {
        "kind": "db_seed",
        "db": "aux",
        "table": "orders",
        "allowed_tables": ["orders"],
        "marker_column": "marker",
        "rows": [
            {"code": "C-001", "status": "new", "marker": "{marker}"},
            {"code": "C-002", "status": "new", "marker": "{marker}"},
        ],
        "max_rows": 5,
        "ref_column": "code",
        "value_column": "id",
    }
    recipe.update(overrides)
    return recipe


@pytest.fixture()
def dbfile(tmp_path):
    path = tmp_path / "seed.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, "
        "status TEXT, marker TEXT);"
    )
    conn.commit()
    conn.close()
    return path


@pytest.fixture()
def factory(dbfile):
    created: list[DbClient] = []

    def make(workspace, db_name=""):
        url = f"sqlite:///{dbfile.as_posix()}"
        client = DbClient(dsn_readonly=url, dsn_write=url)
        created.append(client)
        return client

    yield make
    for client in created:
        client.close()


def test_recipe_errors_accepts_valid_db_seed_and_rejects_unsafe_variants():
    assert recipe_errors({"recipes": {"a": _seed_recipe()}}) == []

    no_placeholder = _seed_recipe(rows=[{"code": "C", "marker": "fixed"}])
    assert any("{marker}" in e for e in recipe_errors({"recipes": {"a": no_placeholder}}))

    not_whitelisted = _seed_recipe(allowed_tables=["other"])
    assert any("allowed_tables" in e
               for e in recipe_errors({"recipes": {"a": not_whitelisted}}))

    over_budget = _seed_recipe(max_rows=1)
    assert any("max_rows" in e for e in recipe_errors({"recipes": {"a": over_budget}}))

    no_marker_column = _seed_recipe(marker_column="")
    assert recipe_errors({"recipes": {"a": no_marker_column}}) != []


def test_resolve_db_seed_requires_autotest_marker(factory, tmp_path):
    entry = resolve_recipe("seed", _seed_recipe(), workspace=tmp_path,
                           db_factory=factory, marker="plain-marker")
    assert entry["status"] == "blocked"
    assert "AUTOTEST" in entry["reason"]
    assert entry["failed_step"] == "marker"


def test_resolve_db_seed_inserts_reads_back_and_cleans_up(factory, dbfile, tmp_path):
    entry = resolve_recipe("seed", _seed_recipe(), workspace=tmp_path,
                           db_factory=factory, marker=MARK)
    assert entry["status"] == "available", entry
    assert entry["refs"] == ["C-001", "C-002"]
    assert entry["value"] != ""
    assert entry["source"]["type"] == "db_seed"
    assert entry["source"]["inserted"] == 2
    assert entry["cleanup"] == [{"table": "orders", "column": "marker", "marker": MARK}]
    assert MARK not in json.dumps({k: v for k, v in entry.items() if k != "cleanup"})

    conn = sqlite3.connect(dbfile)
    rows = conn.execute("SELECT code FROM orders WHERE marker = ?", (MARK,)).fetchall()
    conn.close()
    assert sorted(row[0] for row in rows) == ["C-001", "C-002"]

    ledger = {"schema_version": 1, "fixtures": {"seed": entry}}
    result = cleanup_seeded(ledger, workspace=tmp_path, db_factory=factory)
    assert result["deleted"] == 2
    assert result["errors"] == []

    readonly = DbClient(dsn_readonly=f"sqlite:///{dbfile.as_posix()}")
    try:
        assert scan_residue(readonly, [("orders", "marker")]) == []
    finally:
        readonly.close()


def test_db_seed_write_error_is_blocked_with_failed_step(factory, tmp_path):
    bad = _seed_recipe(rows=[{"code": "C", "no_such_column": 1, "marker": "{marker}"}])
    entry = resolve_recipe("seed", bad, workspace=tmp_path, db_factory=factory, marker=MARK)
    assert entry["status"] == "blocked"
    assert entry["failed_step"] == "insert"
    assert "seed_error" in entry["reason"]


def test_resolve_recipes_threads_marker_to_db_seed_only(factory, tmp_path):
    recipes = {"version": 1, "recipes": {
        "seed": _seed_recipe(),
        "probe": {"kind": "blocked", "reason": "不可准备"},
    }}
    ledger = resolve_recipes(recipes, workspace=tmp_path, db_factory=factory, marker=MARK)
    assert ledger["fixtures"]["seed"]["status"] == "available"
    assert ledger["fixtures"]["probe"]["status"] == "blocked"
    assert ledger["summary"]["available"] == 1
