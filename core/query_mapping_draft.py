"""只读库探库 → query_mapping 草稿(阶段 C)。

probe 只做只读内省:表结构、主键、状态/类型字段的真实取值。产出永远是草稿:

    workspace/knowledge_base/query_mapping/<feature>.draft.json

`verify_status` 固定为 draft,`_needs_review` 列出人工必须补齐的项
(param_map 要按抓包接口参数映射、fixed_where 要按租户/软删条件确认)。
人工审核通过后再另存为 `<feature>.json`(verify_status=human_verified),
执行链只读审核过的正式文件,不读草稿。
"""
from __future__ import annotations

import time
from typing import Any

from core.sqlsafe import ident

_SENSITIVE = ("password", "passwd", "secret", "token", "authorization", "cookie",
              "credential", "salt", "private_key")
_STATE_HINT = ("status", "state", "stage", "type", "mode", "flag", "kind")
_COMPARE_ORDER = ("id", "no", "code", "name", "title", "remark")

DRAFT_SUFFIX = ".draft.json"


def _is_sensitive(column: str) -> bool:
    low = column.lower()
    return any(token in low for token in _SENSITIVE)


def _primary_key(db, table: str) -> str:
    """取主键列名;取不到时留空,草稿里标待审。"""
    dialect = getattr(db, "dialect", "")
    if dialect == "sqlite":
        rows = db.query(f"PRAGMA table_info({ident(table, label='table')})")
        for row in rows:
            if row.get("pk"):
                return str(row.get("name") or "")
        return ""
    if dialect == "mysql":
        rows = db.query(
            "SELECT COLUMN_NAME AS name FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
            "AND CONSTRAINT_NAME = 'PRIMARY' ORDER BY ORDINAL_POSITION", {"t": table})
        return str(rows[0].get("name") or "") if rows else ""
    return ""


def _distinct_values(db, table: str, column: str, limit: int) -> list[str]:
    rows = db.query(
        f"SELECT DISTINCT {ident(column, label='column')} AS v FROM {ident(table, label='table')} "
        f"WHERE {ident(column, label='column')} IS NOT NULL AND {ident(column, label='column')} <> '' "
        f"LIMIT {int(limit)}")
    return [str(row.get("v")) for row in rows if row.get("v") not in (None, "")]


def _pick_compare_fields(columns: list[str], pk: str, limit: int = 6) -> list[str]:
    """比对字段:优先主键与编号/名称类列,排除敏感与状态枚举列。"""
    ordered: list[str] = []
    for want in _COMPARE_ORDER:
        for column in columns:
            low = column.lower()
            if column in ordered or _is_sensitive(column):
                continue
            if low == want or low.endswith("_" + want) or low.startswith(want + "_"):
                ordered.append(column)
    for column in columns:
        if len(ordered) >= limit:
            break
        low = column.lower()
        if (column in ordered or _is_sensitive(column)
                or any(hint in low for hint in _STATE_HINT)):
            continue
        ordered.append(column)
    if pk and pk not in ordered:
        ordered.insert(0, pk)
    return ordered[:limit]


def draft_query_mapping(db, table: str, *, feature: str = "", db_name: str = "",
                        max_values: int = 20) -> dict[str, Any]:
    """单表 → query_mapping 草稿。只读,不改数据;产物必须人工审核后才能用。"""
    from core.discovery.db_intel import table_constraints

    table = ident(table, label="table")
    constraints = table_constraints(db, table)
    columns = list(constraints)
    pk = _primary_key(db, table)
    state_fields: dict[str, list[str]] = {}
    for column in columns:
        if _is_sensitive(column) or not any(hint in column.lower() for hint in _STATE_HINT):
            continue
        values = _distinct_values(db, table, column, max_values)
        if values:
            state_fields[column] = values
    needs_review = ["param_map:按抓包接口参数补齐列映射(op/wrap)"]
    if not pk:
        needs_review.append("pk:未识别到主键,需人工指定")
    if not state_fields:
        needs_review.append("state_fields:未发现状态/类型字段,若业务有状态需人工补")
    return {
        "feature": feature or table,
        "db": db_name,
        "table": table,
        "table_alias": "t",
        "pk": pk,
        "columns": columns,
        "state_fields": state_fields,
        "compare_fields": _pick_compare_fields(columns, pk),
        "param_map": {},
        "fixed_where": "",
        "verify_status": "draft",
        "_needs_review": needs_review,
        "_generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
