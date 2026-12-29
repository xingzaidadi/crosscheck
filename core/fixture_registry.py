"""Suite-local fixture registry for reusable, auditable data preconditions."""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import yaml


def load_registry(suite_dir: str | Path) -> dict[str, Any]:
    path = Path(suite_dir) / "fixtures.yaml"
    if not path.exists():
        return {"schema_version": 1, "fixtures": {}}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not isinstance(data.get("fixtures", {}), dict):
        raise ValueError(f"invalid fixture registry: {path}")
    return data


def fixture_for_case(registry: dict[str, Any], case_key: str) -> dict[str, Any] | None:
    for name, fixture in (registry.get("fixtures") or {}).items():
        if case_key in set(fixture.get("case_keys") or []):
            return {"name": name, **fixture}
    return None


def registry_summary(registry: dict[str, Any]) -> dict[str, Any]:
    fixtures = registry.get("fixtures") or {}
    return {
        "total": len(fixtures),
        "verified": sum(bool(item.get("verified")) for item in fixtures.values()),
        "case_bindings": sum(len(item.get("case_keys") or []) for item in fixtures.values()),
        "unverified": sorted(name for name, item in fixtures.items() if not item.get("verified")),
    }


def write_registry(registry: dict[str, Any], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(registry, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return target


def write_summary(registry: dict[str, Any], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(registry_summary(registry), ensure_ascii=False, indent=2), encoding="utf-8")
    return target


# ── R1.2: 数据准备 recipe + fixture ledger ───────────────────────────
# recipe 配置在 workspace(含真实表名/SQL/业务原因),本模块只提供通用的
# 校验与只读探测执行;无法准备的数据保留 blocked 并写明原因,绝不伪造可用。

RECIPE_KINDS = {"db_probe", "http_probe", "local_file", "blocked", "db_seed"}
DEFAULT_MAX_REFS = 5
DEFAULT_SEED_MAX_ROWS = 10

_SQL_WRITE_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|replace|grant|revoke|rename|call)\b",
    re.I,
)


def _empty_recipes() -> dict[str, Any]:
    return {"version": 1, "recipes": {}}


def load_recipes(path: str | Path) -> dict[str, Any]:
    """读取 recipe 配置;文件不存在返回空配置,格式非法抛 ValueError。"""
    target = Path(path)
    if not target.is_file():
        return _empty_recipes()
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not isinstance(data.get("recipes", {}), dict):
        raise ValueError(f"invalid fixture recipes: {target}")
    data.setdefault("version", 1)
    data.setdefault("recipes", {})
    return data


def _sql_body(sql: str) -> str:
    body = str(sql or "").strip()
    if body.endswith(";"):
        body = body[:-1].strip()
    return body


def recipe_errors(recipes: dict[str, Any]) -> list[str]:
    """校验 recipe 配置形状;返回错误列表(空列表表示合法)。"""
    errors: list[str] = []
    rows = recipes.get("recipes") if isinstance(recipes, dict) else None
    if not isinstance(rows, dict):
        return ["recipes 必须是映射"]
    for key, recipe in rows.items():
        if not isinstance(recipe, dict):
            errors.append(f"{key}: recipe 必须是映射")
            continue
        kind = str(recipe.get("kind") or "")
        if kind not in RECIPE_KINDS:
            errors.append(f"{key}: 未知 kind {kind!r}")
            continue
        if kind == "blocked":
            if not str(recipe.get("reason") or "").strip():
                errors.append(f"{key}: blocked 必须写明 reason")
        elif kind == "db_probe":
            if not str(recipe.get("db") or "").strip():
                errors.append(f"{key}: db_probe 缺少 db")
            sql = str(recipe.get("sql") or "").strip()
            body = _sql_body(sql)
            if not body:
                errors.append(f"{key}: db_probe 缺少 sql")
            elif not re.match(r"^select\b", body, re.I):
                errors.append(f"{key}: db_probe 只允许 SELECT")
            elif ";" in body:
                errors.append(f"{key}: db_probe 只允许单条语句")
            elif _SQL_WRITE_RE.search(body):
                errors.append(f"{key}: db_probe 含写操作关键字")
            if not str(recipe.get("ref_column") or "").strip() and not str(
                    recipe.get("value_column") or "").strip():
                errors.append(f"{key}: db_probe 至少需要 ref_column 或 value_column")
        elif kind == "http_probe":
            url = str(recipe.get("url") or "").strip()
            if not re.match(r"^https?://", url, re.I):
                errors.append(f"{key}: http_probe url 必须是 http(s)")
            method = str(recipe.get("method") or "GET").upper()
            if method not in {"GET", "POST"}:
                errors.append(f"{key}: http_probe 只允许 GET/POST")
        elif kind == "local_file":
            spec = recipe.get("spec")
            if not isinstance(spec, dict):
                errors.append(f"{key}: local_file 缺少 spec")
            else:
                from .ui_fixture_lifecycle import SUPPORTED_KINDS
                if str(spec.get("kind") or "") not in SUPPORTED_KINDS:
                    errors.append(f"{key}: local_file kind 不受支持")
                if len(str(spec.get("marker") or "").strip()) < 3:
                    errors.append(f"{key}: local_file marker 至少 3 个字符")
        elif kind == "db_seed":
            if not str(recipe.get("db") or "").strip():
                errors.append(f"{key}: db_seed 缺少 db")
            table = str(recipe.get("table") or "")
            column = str(recipe.get("marker_column") or "")
            if not table:
                errors.append(f"{key}: db_seed 缺少 table")
            if not column:
                errors.append(f"{key}: db_seed 缺少 marker_column")
            allowed = [str(item) for item in (recipe.get("allowed_tables") or [])
                       if str(item)]
            if not allowed or table not in allowed:
                errors.append(f"{key}: db_seed 表 {table!r} 不在 allowed_tables {allowed} 内")
            rows = recipe.get("rows")
            if not isinstance(rows, list) or not rows:
                errors.append(f"{key}: db_seed 需要非空 rows")
                rows = []
            else:
                for index, row in enumerate(rows):
                    if not isinstance(row, dict):
                        errors.append(f"{key}: db_seed rows[{index}] 必须是映射")
                        continue
                    if column and "{marker}" not in str(row.get(column, "")):
                        errors.append(f"{key}: db_seed rows[{index}] 的 {column!r} "
                                      f"必须含 {{marker}} 占位(AUTOTEST_ 命名空间)")
            max_rows = recipe.get("max_rows")
            if not isinstance(max_rows, int) or max_rows < 1:
                errors.append(f"{key}: db_seed 需要正整数 max_rows(行预算)")
            elif rows and len(rows) > max_rows:
                errors.append(f"{key}: db_seed rows {len(rows)} 行超过 max_rows={max_rows}")
    return errors


def _iso_now(now: datetime | str | None) -> str:
    if isinstance(now, str):
        return now
    value = now or datetime.now()
    return value.replace(microsecond=0).isoformat()


def _extract_refs(rows: list[Any], ref_column: str, max_refs: int) -> list[str]:
    refs: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            value = row.get(ref_column)
        else:
            value = row
        if value is None:
            continue
        text = str(value)
        if text and text not in refs:
            refs.append(text)
        if len(refs) >= max_refs:
            break
    return refs


def _first_value(rows: list[Any], column: str) -> str:
    if not rows or not column:
        return ""
    row = rows[0]
    if isinstance(row, dict) and row.get(column) is not None:
        return str(row[column])
    return ""


def _dotted(data: Any, path: str) -> Any:
    node = data
    for part in [p for p in str(path or "").split(".") if p]:
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


def _blocked(key: str, kind: str, reason: str, checked_at: str,
             *, failed_step: str = "") -> dict[str, Any]:
    entry = {"key": key, "kind": kind, "status": "blocked", "refs": [], "value": "",
             "reason": reason, "source": {}, "checked_at": checked_at}
    if failed_step:
        entry["failed_step"] = failed_step
    return entry


def resolve_recipe(key: str, recipe: dict[str, Any], *, workspace: str | Path | None = None,
                   fetcher: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
                   run_dir: str | Path | None = None,
                   db_factory: Callable[..., Any] | None = None,
                   marker: str = "",
                   now: datetime | str | None = None) -> dict[str, Any]:
    """执行单条 recipe,返回 ledger 条目(status=available|blocked)。"""
    checked_at = _iso_now(now)
    kind = str(recipe.get("kind") or "")
    errors = recipe_errors({"recipes": {key: recipe}})
    if errors:
        return _blocked(key, kind, "recipe_invalid: " + "; ".join(errors), checked_at)
    if kind == "blocked":
        return _blocked(key, kind, str(recipe.get("reason") or "").strip(), checked_at)
    if kind == "db_probe":
        return _resolve_db_probe(key, recipe, workspace, db_factory, checked_at)
    if kind == "http_probe":
        return _resolve_http_probe(key, recipe, fetcher, checked_at)
    if kind == "local_file":
        return _resolve_local_file(key, recipe, run_dir, checked_at)
    if kind == "db_seed":
        return _resolve_db_seed(key, recipe, workspace, db_factory, marker, checked_at)
    return _blocked(key, kind, f"recipe_invalid: 未知 kind {kind!r}", checked_at)


def _resolve_db_probe(key: str, recipe: dict[str, Any], workspace: str | Path | None,
                      db_factory: Callable[..., Any] | None,
                      checked_at: str) -> dict[str, Any]:
    sql = _sql_body(str(recipe.get("sql") or ""))
    db_name = str(recipe.get("db") or "")
    factory = db_factory
    if factory is None:
        from .ui_agent.connectors import db_connector as factory
    client = None
    try:
        client = factory(workspace, db_name)
        rows = list(client.query(sql) or [])
    except Exception as exc:  # noqa: BLE001 — 探测失败保留 blocked 并写明原因
        return _blocked(key, "db_probe", f"probe_error: {str(exc)[:160]}", checked_at)
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()
    min_rows = int(recipe.get("min_rows") or 1)
    max_refs = int(recipe.get("max_refs") or DEFAULT_MAX_REFS)
    ref_column = str(recipe.get("ref_column") or "")
    value_column = str(recipe.get("value_column") or "")
    refs = _extract_refs(rows, ref_column, max_refs) if ref_column else []
    value = _first_value(rows, value_column)
    if len(rows) < min_rows or (ref_column and not refs) or (not ref_column and not value):
        reason = str(recipe.get("empty_reason") or f"probe_empty: 返回 {len(rows)} 行,不足 {min_rows} 行")
        return _blocked(key, "db_probe", reason, checked_at)
    digest = hashlib.sha256(" ".join(sql.split()).encode("utf-8")).hexdigest()[:16]
    return {"key": key, "kind": "db_probe", "status": "available", "refs": refs,
            "value": value, "reason": "",
            "source": {"type": "db_probe", "db": db_name, "sql_sha256": digest,
                       "row_count": len(rows)},
            "checked_at": checked_at}


def _resolve_http_probe(key: str, recipe: dict[str, Any],
                        fetcher: Callable[[dict[str, Any]], dict[str, Any]] | None,
                        checked_at: str) -> dict[str, Any]:
    if fetcher is None:
        return _blocked(key, "http_probe", "probe_error: http_probe 未提供 fetcher(需要已登录会话)",
                        checked_at)
    try:
        result = fetcher(dict(recipe)) or {}
    except Exception as exc:  # noqa: BLE001
        return _blocked(key, "http_probe", f"probe_error: {str(exc)[:160]}", checked_at)
    status = int(result.get("status") or 0)
    if status != 200:
        return _blocked(key, "http_probe", f"probe_error: HTTP {status}", checked_at)
    payload = result.get("json")
    records = _dotted(payload, str(recipe.get("records_path") or ""))
    if isinstance(records, dict):
        records = records.get("records") if "records" in records else None
    rows = list(records) if isinstance(records, list) else []
    ref_field = str(recipe.get("ref_field") or "")
    max_refs = int(recipe.get("max_refs") or DEFAULT_MAX_REFS)
    refs = _extract_refs(rows, ref_field, max_refs) if ref_field else [str(len(rows))]
    if not rows or (ref_field and not refs):
        reason = str(recipe.get("empty_reason") or "probe_empty: 接口无匹配记录")
        return _blocked(key, "http_probe", reason, checked_at)
    return {"key": key, "kind": "http_probe", "status": "available", "refs": refs,
            "value": "", "reason": "",
            "source": {"type": "http_probe", "method": str(recipe.get("method") or "GET").upper(),
                       "url": str(recipe.get("url") or ""), "record_count": len(rows)},
            "checked_at": checked_at}


def _resolve_local_file(key: str, recipe: dict[str, Any], run_dir: str | Path | None,
                        checked_at: str) -> dict[str, Any]:
    if run_dir is None:
        return _blocked(key, "local_file", "probe_error: local_file 需要 run_dir", checked_at)
    from .ui_fixture_lifecycle import provision_fixture
    try:
        record = provision_fixture(dict(recipe.get("spec") or {}), run_dir)
    except Exception as exc:  # noqa: BLE001
        return _blocked(key, "local_file", f"probe_error: {str(exc)[:160]}", checked_at)
    return {"key": key, "kind": "local_file", "status": "available",
            "refs": [str(record.get("path") or "")], "value": "", "reason": "",
            "source": {"type": "local_file", "marker": record.get("marker"),
                       "cleanup": record.get("cleanup")},
            "checked_at": checked_at}


def _render_marker(value: Any, marker: str) -> Any:
    if isinstance(value, str):
        return value.replace("{marker}", marker)
    if isinstance(value, dict):
        return {k: _render_marker(v, marker) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_render_marker(v, marker) for v in value]
    return value


def _resolve_db_seed(key: str, recipe: dict[str, Any], workspace: str | Path | None,
                     db_factory: Callable[..., Any] | None, marker: str,
                     checked_at: str) -> dict[str, Any]:
    """db_seed:受护栏约束的造数(白名单表 + AUTOTEST_ 命名空间 + 行预算)→ 回读 → 清理条目。

    marker 原文只落在 cleanup 里(用于清理);失败时保留 blocked 并标记 failed_step。
    """
    marker = str(marker or "")
    if not marker.startswith("AUTOTEST_"):
        return _blocked(key, "db_seed",
                        "seed_marker_required: 需要运行时 AUTOTEST_ 命名空间 marker",
                        checked_at, failed_step="marker")
    from .db_guard import DbWriteGuard
    from .sqlsafe import ident

    db_name = str(recipe.get("db") or "")
    table = str(recipe.get("table") or "")
    column = str(recipe.get("marker_column") or "")
    rows = [dict(row) for row in (recipe.get("rows") or []) if isinstance(row, dict)]
    max_rows = int(recipe.get("max_rows") or DEFAULT_SEED_MAX_ROWS)
    ref_column = str(recipe.get("ref_column") or "")
    value_column = str(recipe.get("value_column") or "")
    max_refs = int(recipe.get("max_refs") or DEFAULT_MAX_REFS)
    factory = db_factory
    if factory is None:
        from .ui_agent.connectors import db_connector as factory
    client = None
    guard = None
    try:
        try:
            client = factory(workspace, db_name)
            guard = DbWriteGuard(
                client, allowed_tables=[str(t) for t in (recipe.get("allowed_tables") or [table])],
                marker_columns={table: column}, max_rows=max_rows,
                environment=str(recipe.get("environment") or "test"))
            rendered = [_render_marker(row, marker) for row in rows]
            guard.insert_many(table, rendered, marker=marker)
        except Exception as exc:  # noqa: BLE001 — 护栏/DB 错误保留 blocked 并定位到 insert
            if guard is not None:
                with contextlib.suppress(Exception):
                    guard.rollback_round()
            return _blocked(key, "db_seed", f"seed_error: {str(exc)[:160]}", checked_at,
                            failed_step="insert")
        sql = str(recipe.get("readback_sql") or "").strip() or (
            f"SELECT * FROM {ident(table, label='table')} "
            f"WHERE {ident(column, label='column')} = :m")
        try:
            back = list(client.query(sql, {"m": marker}) or [])
        except Exception as exc:  # noqa: BLE001
            with contextlib.suppress(Exception):
                guard.rollback_round()
            return _blocked(key, "db_seed", f"seed_error: 回读失败 {str(exc)[:120]}",
                            checked_at, failed_step="readback")
        if not back:
            with contextlib.suppress(Exception):
                guard.rollback_round()
            return _blocked(key, "db_seed", "seed_error: 回读为空(造数未落库)",
                            checked_at, failed_step="readback")
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()
    refs = _extract_refs(back, ref_column, max_refs) if ref_column else [str(len(back))]
    value = _first_value(back, value_column)
    return {"key": key, "kind": "db_seed", "status": "available", "refs": refs,
            "value": value, "reason": "",
            "source": {"type": "db_seed", "db": db_name, "table": table,
                       "inserted": len(rows), "readback": len(back)},
            "cleanup": [{"table": table, "column": column, "marker": marker}],
            "checked_at": checked_at}


def cleanup_seeded(ledger: dict[str, Any], *, workspace: str | Path | None = None,
                   db_factory: Callable[..., Any] | None = None) -> dict[str, Any]:
    """按 ledger 里 db_seed 条目记录的 cleanup 删除本轮造数(白名单单表 + marker 收窄)。"""
    from .db_guard import DbWriteGuard

    factory = db_factory
    if factory is None:
        from .ui_agent.connectors import db_connector as factory
    deleted = 0
    errors: list[str] = []
    fixtures = ledger.get("fixtures") if isinstance(ledger, dict) else None
    for key, entry in (fixtures or {}).items():
        if not isinstance(entry, dict):
            continue
        source = entry.get("source") if isinstance(entry.get("source"), dict) else {}
        db_name = str(source.get("db") or "")
        for item in entry.get("cleanup") or []:
            if not isinstance(item, dict) or not item.get("table"):
                continue
            table = str(item["table"])
            column = str(item.get("column") or "")
            marker = str(item.get("marker") or "")
            client = None
            try:
                client = factory(workspace, db_name)
                guard = DbWriteGuard(client, allowed_tables=[table],
                                     marker_columns={table: column}, max_rows=10000)
                deleted += guard.delete(table, marker=marker)
            except Exception as exc:  # noqa: BLE001 — 清理失败要报告,不能静默
                errors.append(f"{key}: {str(exc)[:160]}")
            finally:
                if client is not None:
                    with contextlib.suppress(Exception):
                        client.close()
    return {"deleted": deleted, "errors": errors}


def resolve_recipes(recipes: dict[str, Any], *, workspace: str | Path | None = None,
                    fetcher: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
                    run_dir: str | Path | None = None,
                    db_factory: Callable[..., Any] | None = None,
                    marker: str = "",
                    now: datetime | str | None = None) -> dict[str, Any]:
    """按配置逐条执行 recipe,产出 fixture ledger。配置非法抛 ValueError。"""
    errors = recipe_errors(recipes)
    if errors:
        raise ValueError("invalid fixture recipes: " + "; ".join(errors))
    fixtures: dict[str, Any] = {}
    for key, recipe in (recipes.get("recipes") or {}).items():
        fixtures[str(key)] = resolve_recipe(
            str(key), recipe, workspace=workspace, fetcher=fetcher,
            run_dir=run_dir, db_factory=db_factory, marker=marker, now=now)
    ledger = {"schema_version": 1, "generated_at": _iso_now(now),
              "workspace": str(workspace or ""), "fixtures": fixtures}
    ledger["summary"] = ledger_summary(ledger)
    return ledger


def ledger_summary(ledger: dict[str, Any]) -> dict[str, Any]:
    fixtures = ledger.get("fixtures") or {}
    available = sorted(key for key, item in fixtures.items()
                       if isinstance(item, dict) and item.get("status") == "available")
    blocked = sorted(key for key, item in fixtures.items()
                     if isinstance(item, dict) and item.get("status") == "blocked")
    return {"total": len(fixtures), "available": len(available), "blocked": len(blocked),
            "available_keys": available, "blocked_keys": blocked}


def write_ledger(ledger: dict[str, Any], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def load_ledger(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def merge_fixture(fixture: dict[str, Any], entry: dict[str, Any] | None) -> dict[str, Any]:
    """把 ledger 条目合并到 profile 夹具声明上。

    available → present=True 并补 refs/value(不覆盖 profile 已有取值);
    blocked   → 保留原样,附 recipe_status/blocked_reason 供 DATA_MISSING 说明原因。
    """
    merged = dict(fixture or {})
    if not isinstance(entry, dict):
        return merged
    if entry.get("status") == "available":
        merged["present"] = True
        merged["recipe_status"] = "available"
        if entry.get("refs") and not merged.get("refs"):
            merged["refs"] = [str(item) for item in entry.get("refs") or []]
        if entry.get("value") and not merged.get("value"):
            merged["value"] = str(entry.get("value"))
        if entry.get("source"):
            merged["ledger_source"] = dict(entry.get("source") or {})
        return merged
    merged["recipe_status"] = "blocked"
    merged["blocked_reason"] = str(entry.get("reason") or "blocked")
    return merged
