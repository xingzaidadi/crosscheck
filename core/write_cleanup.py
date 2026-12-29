"""写用例清理契约与残留核对（阶段 B）。

写用例必须自带可验证的清理声明，否则编译期直接拒绝：

    "risk": "write",
    "cleanup": {
        "allowed_tables": ["order_main"],
        "targets": [{"table": "order_main", "column": "remark"}],
        "marker": "AUTOTEST_${run}",
        "db": "ebuy_supplier_test_wn"        # 可选,缺省用只读 profile
    }

运行后用只读连接按 marker 反查每一张目标表的残留行数：全部 0 才 PASSED；
任意一张有残留 → FAILED；没有可用连接或查不出数 → NEEDS_CONFIG（证据不足，
不能当通过）。核对记录写进报告目录的 cleanup.json 与 cleanup_registry.json，
报告直接可查"删了多少、剩了多少"。
"""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from core.db_guard import is_marker
from core.security import validate_sql_identifier
from core.sqlsafe import ident, like_value

_CLEANUP_PLACEHOLDERS = ("${run}", "${case_id}")
REGISTRY_NAME = "cleanup_registry.json"
CLEANUP_SCOPE = "cleanup: marker-scoped test data"
DEFAULT_MAX_ROWS = 50
_COMMIT_TERMS = ("保存", "提交", "确定", "确认", "save", "submit")
_WRITE_INPUT_ACTIONS = {"text", "number", "textarea", "select", "date", "search_select"}


def _identifier_error(value: Any, label: str) -> str:
    try:
        validate_sql_identifier(str(value or ""), label=label)
    except ValueError as exc:
        return str(exc)
    return ""


def _marker_namespace_error(marker: str) -> str:
    """marker 模板必须在 AUTOTEST_ 命名空间内,替换占位后能过 DbWriteGuard 的规则。

    DB 护栏(core.db_guard.DbWriteGuard)与 fixture db_seed 只接受 AUTOTEST_ 前缀,
    旧契约里的 AUTOTEST-${run}-${case_id} / VTA-${run} 到执行期才会被拒,这里前移到
    编译期(CONTRACT_INVALID),避免生成带病用例。
    """
    if not marker.startswith("AUTOTEST_"):
        return ("cleanup.marker 必须以 AUTOTEST_ 开头(DbWriteGuard / fixture db_seed "
                "只认 AUTOTEST_ 命名空间)")
    probe = marker.replace("${run}", "run").replace("${case_id}", "case")
    if not is_marker(probe):
        return ("cleanup.marker 模板替换占位后必须满足 DbWriteGuard 的 AUTOTEST_ "
                "命名空间规则(仅允许字母/数字/._:-)")
    return ""


def cleanup_contract_errors(case: dict[str, Any]) -> list[str]:
    """写用例的清理声明校验;返回人类可读错误,空列表表示合规。"""
    if str(case.get("risk") or "") != "write":
        return []
    cleanup = case.get("cleanup")
    if not isinstance(cleanup, dict) or not cleanup:
        return ["写用例必须声明 cleanup(allowed_tables/targets/marker)"]
    errors: list[str] = []
    allowed = cleanup.get("allowed_tables")
    if not isinstance(allowed, list) or not allowed:
        errors.append("cleanup.allowed_tables 必须是非空表名列表")
        allowed = []
    for table in allowed:
        error = _identifier_error(table, "allowed table")
        if error:
            errors.append(error)
    targets = cleanup.get("targets")
    if not isinstance(targets, list) or not targets:
        errors.append("cleanup.targets 必须是非空 [{table,column}] 列表")
        targets = []
    for index, target in enumerate(targets):
        if not isinstance(target, dict):
            errors.append(f"cleanup.targets[{index}] 必须是对象")
            continue
        table = str(target.get("table") or "")
        if not table:
            errors.append(f"cleanup.targets[{index}] 缺少 table")
        elif table not in allowed:
            errors.append(f"cleanup.targets[{index}].table={table} 不在 allowed_tables 内")
        error = _identifier_error(table, "cleanup table") if table else ""
        if error:
            errors.append(error)
        column = str(target.get("column") or "")
        if not column:
            errors.append(f"cleanup.targets[{index}] 缺少 column(按 marker 反查的列)")
        else:
            error = _identifier_error(column, "cleanup column")
            if error:
                errors.append(error)
    marker = str(cleanup.get("marker") or "")
    if not marker:
        errors.append("cleanup.marker 不能为空")
    else:
        if not any(token in marker for token in _CLEANUP_PLACEHOLDERS):
            errors.append("cleanup.marker 必须含 ${run} 或 ${case_id},否则残留无法归因到本次运行")
        namespace_error = _marker_namespace_error(marker)
        if namespace_error:
            errors.append(namespace_error)
    residue_via = cleanup.get("residue_via")
    if residue_via is not None and str(residue_via).strip().lower() not in {"db", "api"}:
        errors.append("cleanup.residue_via 只能是 db 或 api")
    if str(residue_via or "").strip().lower() == "api":
        api = cleanup.get("api") if isinstance(cleanup.get("api"), dict) else {}
        query = api.get("query") if isinstance(api.get("query"), dict) else {}
        if not str(query.get("path") or "").strip():
            errors.append("cleanup.residue_via=api 需要 cleanup.api.query.path 用于清理后只读复核残留")
    return errors


def marker_for(case: dict[str, Any], run_id: str) -> str:
    cleanup = case.get("cleanup") if isinstance(case.get("cleanup"), dict) else {}
    marker = str(cleanup.get("marker") or "")
    return (marker.replace("${run}", str(run_id))
            .replace("${case_id}", str(case.get("case_id") or "")))


def _count_sql(table: str, column: str) -> str:
    """按 marker 计数;标识符经 ident() 收口,marker 走绑定参数。"""
    return (f"SELECT COUNT(*) AS value FROM {ident(table)} "
            f"WHERE {ident(column)} LIKE :marker ESCAPE '!'")


def count_targets(client, targets: list[dict], marker: str) -> list[dict[str, Any]]:
    """对每个 target 执行一次只读计数;查询失败记 count=None 并留原因。"""
    rows: list[dict[str, Any]] = []
    pattern = f"%{like_value(marker)}%"
    for target in targets:
        table = str(target.get("table") or "")
        column = str(target.get("column") or "")
        entry: dict[str, Any] = {"table": table, "column": column, "count": None}
        try:
            result = client.query(_count_sql(table, column), {"marker": pattern})
            value = result[0].get("value") if result else 0
            entry["count"] = int(value or 0)
        except Exception as exc:  # noqa: BLE001  查询失败是证据缺口,必须显式记录
            entry["error"] = str(exc)[:200]
        rows.append(entry)
    return rows


def evaluate_residue(targets: list[dict[str, Any]]) -> dict[str, Any]:
    """按目标表计数给出残留结论。

    - 任一目标查不出数 → NEEDS_CONFIG(证据不足)
    - 合计残留 > 0     → FAILED
    - 全部 0           → PASSED
    """
    unknown = [row for row in targets if row.get("count") is None]
    total = sum(int(row.get("count") or 0) for row in targets if row.get("count") is not None)
    if unknown:
        return {"status": "NEEDS_CONFIG", "residue": total,
                "message": "有目标表查不出残留计数，清理无法核实: "
                           + "；".join(f"{row.get('table')}({row.get('error')})" for row in unknown)}
    if total:
        return {"status": "FAILED", "residue": total,
                "message": f"清理后仍有 {total} 行残留"}
    return {"status": "PASSED", "residue": 0, "message": "残留 0 行"}


def check_residue(workspace: str | Path, case: dict[str, Any], run_id: str,
                  db_name: str = "") -> dict[str, Any]:
    """连接只读库按 marker 反查残留;连接不可用时返回 NEEDS_CONFIG。"""
    from core.ui_agent.connectors import db_connector

    cleanup = case.get("cleanup") if isinstance(case.get("cleanup"), dict) else {}
    targets = [item for item in cleanup.get("targets") or [] if isinstance(item, dict)]
    marker = marker_for(case, run_id)
    base = {"case_id": str(case.get("case_id") or ""), "run_id": str(run_id),
            "marker": marker, "targets": [], "residue": None}
    if not targets or not marker:
        return {**base, "status": "NEEDS_CONFIG", "message": "缺少 cleanup.targets 或 marker"}
    client = db_connector(workspace, db_name=str(cleanup.get("db") or db_name or ""))
    if client is None:
        return {**base, "status": "NEEDS_CONFIG", "message": "只读数据库连接不可用,清理无法核实"}
    try:
        counts = count_targets(client, targets, marker)
    finally:
        client.close()
    verdict = evaluate_residue(counts)
    return {**base, **verdict, "targets": counts,
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}


def append_registry(report_dir: str | Path, entry: dict[str, Any]) -> str:
    """把本次清理核对追加进 cleanup_registry.json,返回相对报告路径。"""
    root = Path(report_dir)
    path = root / REGISTRY_NAME
    records: list[dict[str, Any]] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            loaded = []
        records = loaded if isinstance(loaded, list) else []
    records.append(entry)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return REGISTRY_NAME


# ── 清理执行器(W3):API 清理优先,DB 直删按契约显式开启 ──────────────


def _substitute(node: Any, marker: str) -> Any:
    """深拷贝并递归替换字符串里的 ``${marker}``;不碰 ``${last_download}`` 等其他占位。"""
    if isinstance(node, dict):
        return {key: _substitute(value, marker) for key, value in node.items()}
    if isinstance(node, list):
        return [_substitute(item, marker) for item in node]
    if isinstance(node, str) and marker and "${marker}" in node:
        return node.replace("${marker}", marker)
    return copy.deepcopy(node)


def substitute_marker_in_actions(actions: list[dict] | None, marker: str) -> list[dict]:
    """把动作序列里的 ``${marker}`` 换成运行时 marker;返回新 list,不改调用方传入的对象。"""
    return _substitute(list(actions or []), marker)


def edited_labels(actions: list[dict] | None) -> list[str]:
    """动作序列里会改到已有数据的字段 label(排除 purpose=query 的筛选输入与空值)。"""
    labels: list[str] = []
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        if str(action.get("action") or "") not in _WRITE_INPUT_ACTIONS:
            continue
        if str(action.get("purpose") or "") == "query":
            continue
        label = str(action.get("label") or "").strip()
        if not label or action.get("value") in (None, ""):
            continue
        if label not in labels:
            labels.append(label)
    return labels


def snapshot_guard(snapshot: dict[str, Any], *, required: bool = True) -> dict[str, Any]:
    """原值快照可逆性守卫:复用 assess_reversible_edit,空值且必填 → 拒绝写。"""
    from core.ui_agent.risk_policy import assess_reversible_edit

    fields: list[dict[str, Any]] = []
    reasons: list[str] = []
    for label, value in (snapshot or {}).items():
        decision = assess_reversible_edit(value, required=required)
        fields.append({"label": label, "value": value,
                       "reversible": bool(decision.reversible), "reason": decision.reason})
        if not decision.reversible:
            reasons.append(f"{label}:{decision.reason}")
    return {"reversible": not reasons, "fields": fields, "reason": "；".join(reasons)}


def restore_actions(actions: list[dict] | None, snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """生成"回填原值 + 复用原序列最后一次保存/提交点击"的还原动作。"""
    sequence = [item for item in (actions or []) if isinstance(item, dict)]
    commit_index = -1
    for index, action in enumerate(sequence):
        if str(action.get("action") or "") != "click":
            continue
        text = f"{action.get('text') or ''} {action.get('name') or ''}".lower()
        if any(term in text for term in _COMMIT_TERMS):
            commit_index = index
    if commit_index < 0:
        return {"ok": False, "actions": [],
                "reason": "动作序列里没有保存/提交点击,还原无法触发保存"}
    if not isinstance(snapshot, dict) or not snapshot:
        return {"ok": False, "actions": [], "reason": "缺少原值快照,无法还原"}
    kinds: dict[str, str] = {}
    for action in sequence[:commit_index]:
        if str(action.get("action") or "") in _WRITE_INPUT_ACTIONS:
            label = str(action.get("label") or "").strip()
            if label:
                kinds.setdefault(label, str(action.get("action")))
    restore: list[dict[str, Any]] = []
    for label, original in snapshot.items():
        if original is None:
            return {"ok": False, "actions": [],
                    "reason": f"字段 {label} 原值缺失,无法还原"}
        restore.append({"action": kinds.get(label, "text"), "label": label,
                        "value": str(original)})
    restore.append(dict(sequence[commit_index]))
    return {"ok": True, "actions": restore, "reason": ""}


def run_with_snapshot_restore(actions: list[dict] | None, cleanup: dict[str, Any], *,
                              run, read_field, apply_restore) -> dict[str, Any]:
    """UI 写用例的"原值快照→可逆守卫→执行→还原"骨架。

    cleanup.restore.strategy == "snapshot" 时:先读 edited_labels 的原值并做
    assess_reversible_edit 守卫(不过 → BLOCKED,一次写都不执行),执行后回填原值并
    复用保存点击;还原失败 → 执行结果改 FAILED(夹具没还原,不能算过)。
    """
    restore_spec = cleanup.get("restore") if isinstance(cleanup, dict) else None
    if not isinstance(restore_spec, dict) or str(restore_spec.get("strategy") or "") != "snapshot":
        return run()
    labels = edited_labels(actions)
    snapshot = {label: read_field(label) for label in labels}
    guard = snapshot_guard(snapshot, required=bool(restore_spec.get("required", True)))
    if not guard["reversible"]:
        return {"status": "BLOCKED", "actions": [], "assertions": [], "evidence": [],
                "duration_s": 0, "error": f"可逆写守卫拒绝执行:{guard['reason']}",
                "restore": {"status": "SKIPPED", "snapshot": snapshot, "guard": guard}}
    execution = run()
    plan = restore_actions(actions, snapshot)
    if not plan["ok"]:
        execution["restore"] = {"status": "FAILED", "snapshot": snapshot,
                                "message": plan["reason"]}
        execution["status"] = "FAILED"
        execution["error"] = f"夹具原值还原失败:{plan['reason']}"
        return execution
    replayed = apply_restore(plan["actions"]) or []
    ok = bool(replayed) and all(bool(item.get("ok")) for item in replayed
                                if isinstance(item, dict))
    execution["restore"] = {"status": "PASSED" if ok else "FAILED",
                            "snapshot": snapshot, "actions": replayed}
    if not ok:
        execution["status"] = "FAILED"
        execution["error"] = "夹具原值还原失败:原值未能保存回去"
    return execution


def apply_cleanup_verdict(result: dict[str, Any], cleanup: dict[str, Any] | None) -> dict[str, Any]:
    """把清理结论落到用例结果上:残留 → FAILED;清理未核实/未授权 → PASSED 降为 INCONCLUSIVE。"""
    status = str((cleanup or {}).get("status") or "")
    message = str((cleanup or {}).get("message") or "")
    if status == "FAILED":
        result["status"] = "FAILED"
        result["error"] = message or "清理失败"
    elif status != "PASSED" and str(result.get("status") or "") == "PASSED":
        result["status"] = "INCONCLUSIVE"
        result["error"] = f"清理未通过({status or 'UNKNOWN'}): {message}"
    return result


def _dig(node: Any, path: str) -> Any:
    """按 ``a.b.0.c`` 取嵌套值;取不到返回 None。"""
    current = node
    for part in [item for item in str(path or "").split(".") if item]:
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _cleanup_via_api(spec: dict[str, Any], *, marker: str, base_url: str,
                     session_file: Any, transport: Any, max_rows: int,
                     timeout: float, body_limit: int) -> dict[str, Any]:
    """按 marker 只读查 id → 逐条 DELETE;失败如实报 FAILED。"""
    from core.api_execution import execute_api_calls

    query_spec = spec.get("query") if isinstance(spec.get("query"), dict) else {}
    delete_spec = spec.get("delete") if isinstance(spec.get("delete"), dict) else {}
    query_path = str(query_spec.get("path") or "")
    delete_path = str(delete_spec.get("path") or "")
    if not query_path or not delete_path:
        return {"method": "api", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                "message": "cleanup.api 需要 query.path 与 delete.path"}
    query_method = str(query_spec.get("method") or "GET").upper()
    raw_query = (query_spec.get("body") if query_spec.get("body") is not None
                 else query_spec.get("params") or {})
    query_call = {"method": query_method, "path": query_path,
                  "params": _substitute(raw_query, marker)}
    try:
        outcome = execute_api_calls(
            [query_call], base_url=base_url, session_file=session_file, transport=transport,
            timeout=timeout, body_limit=body_limit, policy="authorized_write",
            allow_write=True, write_scope=CLEANUP_SCOPE)
    except Exception as exc:  # noqa: BLE001  清理失败必须显式记录,不能静默
        return {"method": "api", "deleted": 0,
                "steps": [{"action": "query", "method": query_method, "path": query_path,
                           "ok": False, "error": str(exc)[:200]}],
                "status": "FAILED", "message": f"清理查询失败: {str(exc)[:200]}"}
    event = outcome["events"][0]
    steps: list[dict[str, Any]] = [{"action": "query", "method": query_method,
                                    "path": query_path, "status": event["status"],
                                    "ok": 200 <= int(event["status"]) < 300}]
    if not steps[0]["ok"]:
        return {"method": "api", "deleted": 0, "steps": steps, "status": "FAILED",
                "message": f"清理查询失败: HTTP {event['status']}"}
    items = _dig(event.get("body"), str(query_spec.get("items_path") or ""))
    if not isinstance(items, list):
        return {"method": "api", "deleted": 0, "steps": steps, "status": "NEEDS_CONFIG",
                "message": f"清理查询响应不是列表(items_path={query_spec.get('items_path') or ''}),无法取待清理 id"}
    id_field = str(query_spec.get("id_field") or "id")
    ids: list[Any] = []
    for item in items:
        if not isinstance(item, dict) or item.get(id_field) in (None, ""):
            return {"method": "api", "deleted": 0, "steps": steps, "status": "NEEDS_CONFIG",
                    "message": f"清理查询响应缺 id 字段({id_field}),拒绝猜测删除对象"}
        ids.append(item[id_field])
    if not ids:
        return {"method": "api", "deleted": 0, "steps": steps, "status": "OK",
                "message": "按 marker 未查到待清理记录"}
    if len(ids) > max_rows:
        return {"method": "api", "deleted": 0, "steps": steps, "status": "NEEDS_CONFIG",
                "message": f"待清理 {len(ids)} 条超过上限 {max_rows},拒绝批量删除"}
    delete_method = str(delete_spec.get("method") or "DELETE").upper()
    delete_params = _substitute(delete_spec.get("params") or {}, marker)
    calls: list[dict[str, Any]] = []
    paths: list[str] = []
    for value in ids:
        path = delete_path.replace("{id}", quote(str(value), safe=""))
        call: dict[str, Any] = {"method": delete_method, "path": path, "params": delete_params}
        if delete_spec.get("body") is not None:
            call["body"] = _substitute(delete_spec["body"], marker)
        calls.append(call)
        paths.append(path)
    try:
        deleted_outcome = execute_api_calls(
            calls, base_url=base_url, session_file=session_file, transport=transport,
            timeout=timeout, body_limit=body_limit, policy="authorized_write",
            allow_write=True, write_scope=CLEANUP_SCOPE, allow_destructive=True)
    except Exception as exc:  # noqa: BLE001  清理失败必须显式记录,不能静默
        steps.append({"action": "delete", "method": delete_method, "ok": False,
                      "error": str(exc)[:200]})
        return {"method": "api", "deleted": 0, "steps": steps, "status": "FAILED",
                "message": f"清理删除失败: {str(exc)[:200]}"}
    deleted = 0
    failed_status: list[int] = []
    for path, call_summary in zip(paths, deleted_outcome["calls"]):
        ok = bool(call_summary.get("ok"))
        steps.append({"action": "delete", "method": delete_method, "path": path,
                      "status": call_summary.get("status"), "ok": ok})
        if ok:
            deleted += 1
        else:
            failed_status.append(int(call_summary.get("status") or 0))
    if failed_status:
        return {"method": "api", "deleted": deleted, "steps": steps, "status": "FAILED",
                "message": f"清理删除失败: HTTP {failed_status[0]} (成功 {deleted} 条/失败 {len(failed_status)} 条)"}
    return {"method": "api", "deleted": deleted, "steps": steps, "status": "OK",
            "message": f"API 清理完成:删除 {deleted} 条"}


def _api_residue_verify(query_spec: dict[str, Any], *, marker: str, base_url: str,
                        session_file: Any, transport: Any, timeout: float,
                        body_limit: int) -> dict[str, Any]:
    """清理后用同一只读查询按 marker 复核残留条数(不信清理接口自报)。"""
    from core.api_execution import execute_api_calls

    query_path = str(query_spec.get("path") or "")
    if not query_path:
        return {"status": "NEEDS_CONFIG", "count": None, "steps": [],
                "message": "cleanup.api.query.path 缺失,无法按 API 复核残留"}
    query_method = str(query_spec.get("method") or "GET").upper()
    raw_query = (query_spec.get("body") if query_spec.get("body") is not None
                 else query_spec.get("params") or {})
    query_call = {"method": query_method, "path": query_path,
                  "params": _substitute(raw_query, marker)}
    try:
        outcome = execute_api_calls(
            [query_call], base_url=base_url, session_file=session_file, transport=transport,
            timeout=timeout, body_limit=body_limit, policy="authorized_write",
            allow_write=True, write_scope=CLEANUP_SCOPE)
    except Exception as exc:  # noqa: BLE001  复核失败是证据缺口,必须显式记录
        return {"status": "NEEDS_CONFIG", "count": None,
                "steps": [{"action": "verify", "method": query_method, "path": query_path,
                           "ok": False, "error": str(exc)[:200]}],
                "message": f"API 残留复核失败: {str(exc)[:200]}"}
    event = outcome["events"][0]
    step = {"action": "verify", "method": query_method, "path": query_path,
            "status": event["status"], "ok": 200 <= int(event["status"]) < 300}
    if not step["ok"]:
        return {"status": "NEEDS_CONFIG", "count": None, "steps": [step],
                "message": f"API 残留复核失败: HTTP {event['status']}"}
    items = _dig(event.get("body"), str(query_spec.get("items_path") or ""))
    if not isinstance(items, list):
        return {"status": "NEEDS_CONFIG", "count": None, "steps": [step],
                "message": "API 残留复核响应不是列表"
                           f"(items_path={query_spec.get('items_path') or ''}),无法核实残留"}
    count = len(items)
    return {"status": "FAILED" if count else "PASSED", "count": count, "steps": [step],
            "message": (f"清理后 API 仍能按 marker 查到 {count} 条残留" if count
                        else "API 复核残留 0 条")}


def _db_write_client(db_name: str):
    """构造带写连接的 DbClient;没有可写配置返回 None(拒绝 DB 直删)。"""
    from core.config import db_config, db_params, readonly_dsn
    from db.client import DbClient

    cfg = db_config()
    chosen = str(db_name or cfg.get("default_write") or "").strip()
    params = db_params(chosen) if chosen else None
    write_cfg = cfg.get("write") if isinstance(cfg.get("write"), dict) else {}
    dsn_write = str(write_cfg.get("dsn") or "")
    dsn_readonly = readonly_dsn()
    if params:
        return DbClient(readonly_params=params, write_params=params)
    if dsn_write and dsn_readonly:
        return DbClient(dsn_readonly=dsn_readonly, dsn_write=dsn_write)
    return None


def _cleanup_via_db(cleanup: dict[str, Any], *, marker: str, db_name: str,
                    max_rows: int) -> dict[str, Any]:
    """契约显式 db_delete 才启用的 DB 直删:仅 allowed_tables 内 targets、参数化 DELETE、行数上限 + 事务回滚。"""
    from db.client import WriteBudgetExceeded

    allowed = [str(item) for item in (cleanup.get("allowed_tables") or []) if isinstance(item, str)]
    targets = [item for item in (cleanup.get("targets") or []) if isinstance(item, dict)]
    if not allowed or not targets:
        return {"method": "db", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                "message": "DB 清理缺少 allowed_tables/targets"}
    for target in targets:
        table = str(target.get("table") or "")
        column = str(target.get("column") or "")
        error = _identifier_error(table, "cleanup table") or _identifier_error(column, "cleanup column")
        if error:
            return {"method": "db", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                    "message": error}
        if table not in allowed:
            return {"method": "db", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                    "message": f"target 表 {table} 不在 allowed_tables 内,拒绝 DB 直删"}
    client = _db_write_client(str(cleanup.get("db") or db_name or ""))
    if client is None:
        return {"method": "db", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                "message": "未配置可写数据库连接(db.yaml 缺 write/default_write),拒绝 DB 直删"}
    try:
        counts = count_targets(client, targets, marker)
        unknown = [row for row in counts if row.get("count") is None]
        if unknown:
            return {"method": "db", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                    "message": "清理前计数失败: " + "；".join(
                        f"{row.get('table')}({row.get('error')})" for row in unknown)}
        total = sum(int(row.get("count") or 0) for row in counts)
        if total == 0:
            return {"method": "db", "deleted": 0, "steps": [], "status": "OK",
                    "message": "按 marker 未查到待清理记录"}
        if total > max_rows:
            return {"method": "db", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                    "message": f"待清理 {total} 行超过上限 {max_rows},拒绝批量删除"}
        pattern = f"%{like_value(marker)}%"
        statements = [
            (f"DELETE FROM {ident(str(item['table']))} "
             f"WHERE {ident(str(item['column']))} LIKE :marker ESCAPE '!'",
             {"marker": pattern})
            for item in targets
        ]
        try:
            affected = client.execute_write_batch(statements, max_total_rows=max_rows)
        except WriteBudgetExceeded:
            return {"method": "db", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                    "message": f"待清理行数在事务中超过上限 {max_rows},已回滚"}
        except Exception as exc:  # noqa: BLE001  清理失败必须显式记录,不能静默
            return {"method": "db", "deleted": 0, "steps": [], "status": "FAILED",
                    "message": f"DB 清理失败(已回滚): {str(exc)[:200]}"}
        steps = [{"action": "delete", "table": str(item["table"]),
                  "column": str(item["column"]), "count": count}
                 for item, count in zip(targets, affected)]
        return {"method": "db", "deleted": sum(int(count) for count in affected), "steps": steps,
                "status": "OK", "message": f"DB 清理完成:删除 {sum(int(count) for count in affected)} 行"}
    finally:
        client.close()


def execute_cleanup(workspace: str | Path, case: dict[str, Any], run_id: str, *,
                    db_name: str = "", transport: Any = None, base_url: str = "",
                    session_file: Any = None, policy: str = "read_only",
                    allow_write: bool = False, write_scope: str = "",
                    max_rows: int = 0, timeout: float = 20.0,
                    body_limit: int = 5 * 1024 * 1024) -> dict[str, Any]:
    """执行写用例的清理并只读复核残留。

    清理方式按契约声明选择:``cleanup.api``(API 清理优先:按 marker 查 id 再 DELETE)
    → ``cleanup.db_delete``(DB 直删,契约显式开启才走);两者都没有 → NEEDS_CONFIG。
    清理是写操作:必须 authorized_write + allow_write + 非空 write_scope,否则拒绝。
    执行完总是用只读连接 check_residue 复核:残留 0 → PASSED;有残留 → FAILED;
    查不出数 → NEEDS_CONFIG(证据不足,不能当通过)。
    """
    cleanup = case.get("cleanup") if isinstance(case.get("cleanup"), dict) else {}
    marker = marker_for(case, run_id)
    base: dict[str, Any] = {"case_id": str(case.get("case_id") or ""), "run_id": str(run_id),
                            "marker": marker, "method": "none", "deleted": 0, "steps": [],
                            "targets": [], "residue": None}
    if not cleanup or not marker:
        return {**base, "status": "NEEDS_CONFIG", "message": "用例缺少 cleanup 契约或 marker,无法清理"}
    if (str(policy or "") != "authorized_write" or not allow_write
            or not str(write_scope or "").strip()):
        return {**base, "status": "NEEDS_CONFIG",
                "message": "清理属于写操作,需要写授权(authorized_write + allow_write + 非空 write_scope)"}
    api_spec = cleanup.get("api") if isinstance(cleanup.get("api"), dict) else None
    limit = int(max_rows or (api_spec or {}).get("max_rows") or cleanup.get("max_rows")
                or DEFAULT_MAX_ROWS)
    if api_spec and api_spec.get("query") and api_spec.get("delete"):
        outcome = _cleanup_via_api(api_spec, marker=marker, base_url=base_url,
                                   session_file=session_file, transport=transport,
                                   max_rows=limit, timeout=timeout, body_limit=body_limit)
    elif cleanup.get("db_delete"):
        outcome = _cleanup_via_db(cleanup, marker=marker, db_name=db_name, max_rows=limit)
    else:
        outcome = {"method": "none", "deleted": 0, "steps": [], "status": "NEEDS_CONFIG",
                   "message": "清理契约未声明可执行的清理方式(cleanup.api 或 db_delete)"}
    residue_via = str(cleanup.get("residue_via") or "db").strip().lower()
    if residue_via not in {"db", "api"}:
        residue_via = "db"
    api_verify: dict[str, Any] | None = None
    if (api_spec and str(outcome.get("method") or "") == "api"
            and outcome.get("status") == "OK"):
        query_spec = api_spec.get("query") if isinstance(api_spec.get("query"), dict) else {}
        api_verify = _api_residue_verify(query_spec, marker=marker, base_url=base_url,
                                         session_file=session_file, transport=transport,
                                         timeout=timeout, body_limit=body_limit)
    if outcome.get("status") == "OK" and cleanup.get("require_marker_hit") \
            and int(outcome.get("deleted") or 0) == 0:
        outcome = {**outcome, "status": "NEEDS_CONFIG",
                   "message": "按 marker 未命中任何待清理记录(deleted=0),"
                              "无法证明本次写入确实发生"}
    residue = check_residue(workspace, case, run_id, db_name=db_name)
    result: dict[str, Any] = {
        **base, **outcome, "verify": residue, "api_verify": api_verify,
        "residue_via": residue_via,
        "targets": residue.get("targets") or [],
        "residue": residue.get("residue"),
        "checked_at": residue.get("checked_at", "")}
    if residue_via == "api" and api_verify is not None:
        query_spec = api_spec.get("query") if isinstance(api_spec, dict) else {}
        query_path = str((query_spec or {}).get("path") or "")
        query_method = str((query_spec or {}).get("method") or "GET").upper()
        count = api_verify.get("count")
        target = {"table": f"api:{query_method} {query_path}",
                  "column": str((query_spec or {}).get("id_field") or "id"),
                  "count": count}
        if count is None:
            target["error"] = str(api_verify.get("message") or "")[:200]
        result["targets"] = [target]
        result["residue"] = count
        result["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if outcome.get("status") != "OK":
        return result
    if residue_via == "api":
        status = str((api_verify or {}).get("status") or "NEEDS_CONFIG")
        detail = str((api_verify or {}).get("message") or "")
        if status == "PASSED":
            return {**result, "status": "PASSED",
                    "message": f"{outcome.get('message')}；{detail}"}
        if status == "FAILED":
            return {**result, "status": "FAILED",
                    "message": detail or "清理后 API 仍有残留"}
        return {**result, "status": "NEEDS_CONFIG",
                "message": f"清理已执行,但残留无法核实: {detail}"}
    residue_status = str(residue.get("status") or "")
    if residue_status == "PASSED":
        if api_verify is not None and api_verify.get("status") == "FAILED":
            return {**result, "status": "FAILED",
                    "message": str(api_verify.get("message") or "清理后 API 仍有残留")}
        return {**result, "status": "PASSED",
                "message": f"{outcome.get('message')}；残留 0 行"}
    if residue_status == "FAILED":
        return {**result, "status": "FAILED",
                "message": str(residue.get("message") or "清理后仍有残留")}
    return {**result, "status": "NEEDS_CONFIG",
            "message": f"清理已执行,但残留无法核实: {residue.get('message')}"}
