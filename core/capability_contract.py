"""capability pack 标准(方案 v1.6 §3.12 ①):契约字段、DB 写入护栏、执行与失败定位。

一个 capability 的标准字段:
  capability / domain / version / preconditions / actions / outputs /
  idempotency / cleanup / evidence。

actions 只有三类:
  * ``api``       :method ∈ GET/POST/PUT/PATCH/DELETE,path 以 "/" 开头;
  * ``db_verify`` :只读 SQL,禁止写/DDL 关键字;
  * ``db_write``  :表必须在 allowed_tables 白名单内,marker_column 必须带 ``{marker}``
                    占位(AUTOTEST_ 命名空间),rows 行数不超过 max_rows 行预算,
                    且 cleanup 必须给出对应的 delete_by_marker(可回滚)。

执行失败时返回 ``failed_action``(index/type/name)+ 错误串里带 capability 名,
造数失败能直接定位到具体 capability 与动作。
"""
from __future__ import annotations

import re
from typing import Any, Callable

REQUIRED_FIELDS = ("capability", "domain", "version", "preconditions", "actions",
                   "outputs", "idempotency", "cleanup", "evidence")
ACTION_TYPES = {"api", "db_verify", "db_write"}
CLEANUP_TYPES = {"delete_by_marker", "compensate", "transaction_rollback"}
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_WRITE_SQL_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|replace|merge|grant|revoke)\b", re.I)


def _as_list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def validate_capability_spec(spec: Any) -> list[str]:
    """校验单个 capability 契约,返回错误列表(空 = 合法)。"""
    if not isinstance(spec, dict):
        return ["capability: 必须是映射(dict)"]
    label = str(spec.get("capability") or "") or "<unnamed>"
    errors: list[str] = []

    def err(message: str) -> None:
        errors.append(f"{label}: {message}")

    for field in REQUIRED_FIELDS:
        if field not in spec:
            err(f"缺少必填字段 {field}")

    capability = str(spec.get("capability") or "")
    if not capability:
        err("capability 不能为空")
    elif not _NAME_RE.match(capability):
        err(f"capability 名字不合法: {capability!r}")
    if not str(spec.get("domain") or "").strip():
        err("domain 不能为空")
    if not str(spec.get("version") or "").strip():
        err("version 不能为空")
    if not isinstance(spec.get("preconditions"), (list, tuple)):
        err("preconditions 必须是列表")
    if not _as_list(spec.get("outputs")):
        err("outputs 必须是非空列表")
    if not isinstance(spec.get("idempotency"), str) or not spec.get("idempotency", "").strip():
        err("idempotency 必须是非空字符串(如 round_scoped / idempotent / compensated)")
    if not _as_list(spec.get("evidence")):
        err("evidence 必须是非空列表")

    cleanup = _as_list(spec.get("cleanup"))
    if not cleanup:
        err("cleanup 必须是非空列表")
    for index, item in enumerate(cleanup):
        if not isinstance(item, dict):
            err(f"cleanup[{index}] 必须是映射")
            continue
        kind = str(item.get("type") or "")
        if kind not in CLEANUP_TYPES:
            err(f"cleanup[{index}] 类型不合法: {kind!r}(允许 {sorted(CLEANUP_TYPES)})")
        if kind == "delete_by_marker" and not (item.get("table") and item.get("column")):
            err(f"cleanup[{index}] delete_by_marker 需要 table + column")

    allowed_tables = [str(t) for t in _as_list(spec.get("allowed_tables")) if str(t)]
    actions = _as_list(spec.get("actions"))
    if not actions:
        err("actions 必须是非空列表")
    db_writes: list[dict] = []
    for index, action in enumerate(actions):
        if not isinstance(action, dict):
            err(f"actions[{index}] 必须是映射")
            continue
        kind = str(action.get("type") or "")
        name = str(action.get("name") or "")
        if not name:
            err(f"actions[{index}] 需要 name(失败定位用)")
        if kind not in ACTION_TYPES:
            err(f"actions[{index}] 类型不合法: {kind!r}(允许 {sorted(ACTION_TYPES)})")
            continue
        if kind == "api":
            method = str(action.get("method") or "").upper()
            if method not in HTTP_METHODS:
                err(f"actions[{index}] api method 不合法: {action.get('method')!r}")
            path = str(action.get("path") or "")
            if not path.startswith("/"):
                err(f"actions[{index}] api path 必须以 '/' 开头: {path!r}")
        elif kind == "db_verify":
            query = str(action.get("query") or "")
            if not query.strip():
                err(f"actions[{index}] db_verify 需要 query")
            elif _WRITE_SQL_RE.search(query):
                err(f"actions[{index}] db_verify 只允许只读 SQL: {query[:60]!r}")
        elif kind == "db_write":
            db_writes.append(action)
            table = str(action.get("table") or "")
            column = str(action.get("marker_column") or "")
            if not table:
                err(f"actions[{index}] db_write 需要 table")
            elif table not in allowed_tables:
                err(f"actions[{index}] db_write 表 {table!r} 不在 allowed_tables {allowed_tables} 内")
            if not column:
                err(f"actions[{index}] db_write 需要 marker_column")
            rows = _as_list(action.get("rows"))
            if not rows:
                err(f"actions[{index}] db_write 需要非空 rows")
            for row_index, row in enumerate(rows):
                if not isinstance(row, dict):
                    err(f"actions[{index}].rows[{row_index}] 必须是映射")
                    continue
                value = str(row.get(column, "")) if column else ""
                if "{marker}" not in value:
                    err(f"actions[{index}].rows[{row_index}] 的 {column or 'marker_column'} "
                        f"必须含 {{marker}} 占位(AUTOTEST_ 命名空间)")
            max_rows = action.get("max_rows")
            if not isinstance(max_rows, int) or max_rows < 1:
                err(f"actions[{index}] db_write 需要正整数 max_rows(行预算)")
            elif len(rows) > max_rows:
                err(f"actions[{index}] db_write rows {len(rows)} 行超过 max_rows={max_rows}")
            has_cleanup = any(
                isinstance(item, dict) and str(item.get("type") or "") == "delete_by_marker"
                and str(item.get("table") or "") == table
                and str(item.get("column") or "") == column
                for item in cleanup)
            if not has_cleanup:
                err(f"actions[{index}] db_write 表 {table!r} 缺少 delete_by_marker 清理声明")

    if db_writes and not allowed_tables:
        err("存在 db_write 动作时必须声明 allowed_tables 白名单")
    return errors


def validate_capability_pack(doc: Any) -> list[str]:
    """校验 capability pack 文档 ``{"capabilities": [...]}``,返回全部错误。"""
    if not isinstance(doc, dict):
        return ["pack: 必须是映射(dict)"]
    caps = doc.get("capabilities")
    if not isinstance(caps, (list, tuple)) or not caps:
        return ["pack: capabilities 必须是非空列表"]
    errors: list[str] = []
    seen: set[str] = set()
    for spec in caps:
        errors.extend(validate_capability_spec(spec))
        if isinstance(spec, dict):
            name = str(spec.get("capability") or "")
            if name and name in seen:
                errors.append(f"{name}: capability 重复定义")
            seen.add(name)
    return errors


def _render(value: Any, marker: str) -> Any:
    if isinstance(value, str):
        return value.replace("{marker}", marker)
    if isinstance(value, dict):
        return {key: _render(item, marker) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_render(item, marker) for item in value]
    return value


def run_capability(
    spec: dict,
    *,
    inputs: dict[str, Any] | None = None,
    api: Callable[..., dict] | None = None,
    db: Any = None,
    guard: Any = None,
) -> dict[str, Any]:
    """按声明顺序执行 actions;失败返回可定位到 capability/action 的 error。"""
    inputs = dict(inputs or {})
    marker = str(inputs.get("marker") or "")
    capability = str(spec.get("capability") or "")
    result: dict[str, Any] = {
        "ok": False,
        "capability": capability,
        "outputs": {},
        "cleanup_plan": _as_list(spec.get("cleanup")),
        "evidence": {"written": []},
    }

    def fail(index: int, action: dict, message: str) -> dict[str, Any]:
        kind = str(action.get("type") or "")
        name = str(action.get("name") or "") or f"action{index}"
        result["failed_action"] = {"index": index, "type": kind, "name": name}
        result["error"] = (f"capability {capability} 动作[{index}] {kind}:{name} 失败: {message}")
        return result

    for index, action in enumerate(_as_list(spec.get("actions"))):
        if not isinstance(action, dict):
            return fail(index, {}, "动作不是映射")
        kind = str(action.get("type") or "")
        name = str(action.get("name") or "") or f"action{index}"
        if kind == "db_write":
            if not marker.startswith("AUTOTEST_"):
                return fail(index, action, "db_write 需要运行时 AUTOTEST_ marker")
            if guard is None:
                return fail(index, action, "未提供 DB 写护栏")
            table = str(action.get("table") or "")
            rows = [_render(row, marker) for row in _as_list(action.get("rows"))]
            try:
                guard.insert_many(table, rows, marker=marker)
            except Exception as exc:  # noqa: BLE001  护栏/DB 错误一律定位到本动作
                return fail(index, action, str(exc))
            result["evidence"]["written"].append({"table": table, "rows": len(rows)})
            result["outputs"][name] = {"rows": len(rows)}
        elif kind == "api":
            if api is None:
                return fail(index, action, "未提供 api 客户端")
            try:
                response = api(str(action.get("method") or "").upper(),
                               str(action.get("path") or ""),
                               _render(action.get("body"), marker))
            except Exception as exc:  # noqa: BLE001
                return fail(index, action, str(exc))
            status = int((response or {}).get("status") or 0)
            if status < 200 or status >= 300:
                return fail(index, action, f"HTTP {status}")
            result["outputs"][name] = response
        elif kind == "db_verify":
            if db is None:
                return fail(index, action, "未提供 DB 只读客户端")
            try:
                rows = db.query(str(action.get("query") or ""), {"marker": marker})
            except Exception as exc:  # noqa: BLE001
                return fail(index, action, str(exc))
            expect = action.get("expect") if isinstance(action.get("expect"), dict) else {}
            want = expect.get("rows")
            if want is not None and len(rows) != int(want):
                return fail(index, action, f"期望 {want} 行,实际 {len(rows)} 行")
            result["outputs"][name] = {"rows": len(rows), "sample": rows[:5]}
        else:
            return fail(index, action, f"未知动作类型 {kind!r}")
    result["ok"] = True
    return result
