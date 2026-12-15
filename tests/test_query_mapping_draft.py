"""只读库探库草稿:结构/主键/状态取值与待审清单。

草稿永远不能直接用于判定:verify_status 必须是 draft,人工补齐 param_map
与 fixed_where 后另存为正式 query_mapping。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from core.query_mapping_draft import DRAFT_SUFFIX, draft_query_mapping
from db.client import DbClient
from scripts.db_probe import _target_path


def _client(tmp_path: Path) -> DbClient:
    path = tmp_path / "probe.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE order_main(
            id INTEGER PRIMARY KEY,
            order_no TEXT,
            name TEXT,
            status TEXT,
            password TEXT
        );
        INSERT INTO order_main(order_no, name, status, password)
        VALUES ('O-1', '机器 A', 'draft', 'p1'),
               ('O-2', '机器 B', 'approved', 'p2'),
               ('O-3', '机器 C', 'approved', NULL);
        CREATE TABLE no_pk(name TEXT, kind TEXT);
        INSERT INTO no_pk(name, kind) VALUES ('a', 'x');
    """)
    conn.commit()
    conn.close()
    return DbClient(dsn_readonly=f"sqlite:///{path}")


def test_draft_collects_columns_pk_and_state_values(tmp_path: Path):
    client = _client(tmp_path)
    draft = draft_query_mapping(client, "order_main", feature="订单", db_name="probe")
    client.close()

    assert draft["table"] == "order_main" and draft["pk"] == "id"
    assert draft["db"] == "probe" and draft["feature"] == "订单"
    assert draft["state_fields"] == {"status": ["draft", "approved"]}
    assert "order_no" in draft["columns"] and "password" in draft["columns"]
    assert draft["verify_status"] == "draft"
    assert any("param_map" in item for item in draft["_needs_review"])


def test_sensitive_values_never_enter_compare_or_state_fields(tmp_path: Path):
    client = _client(tmp_path)
    draft = draft_query_mapping(client, "order_main", db_name="probe")
    client.close()

    assert "password" not in draft["compare_fields"]
    assert "password" not in draft["state_fields"]
    assert draft["compare_fields"][0] == "id"


def test_missing_pk_is_flagged_for_review(tmp_path: Path):
    client = _client(tmp_path)
    draft = draft_query_mapping(client, "no_pk", db_name="probe")
    client.close()

    assert draft["pk"] == ""
    assert any(item.startswith("pk:") for item in draft["_needs_review"])


def test_target_path_uses_feature_and_table_for_multi_table(tmp_path: Path):
    single = _target_path(tmp_path, "需求管理", "demand_request", 1)
    multi = _target_path(tmp_path, "需求管理", "demand_request", 2)
    assert single.name == f"需求管理{DRAFT_SUFFIX}"
    assert multi.name == f"需求管理.demand_request{DRAFT_SUFFIX}"


def test_invalid_identifier_is_rejected(tmp_path: Path):
    client = _client(tmp_path)
    try:
        draft_query_mapping(client, "order_main; DROP TABLE order_main", db_name="probe")
    except ValueError as exc:
        assert "Unsafe" in str(exc)
    else:  # pragma: no cover - 防御性断言
        raise AssertionError("非法表名必须被拒绝")
    finally:
        client.close()


def test_draft_file_roundtrip_has_no_password_values(tmp_path: Path):
    client = _client(tmp_path)
    draft = draft_query_mapping(client, "order_main", db_name="probe")
    client.close()
    path = tmp_path / "probe.draft.json"
    path.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    assert "p1" not in text and "p2" not in text
