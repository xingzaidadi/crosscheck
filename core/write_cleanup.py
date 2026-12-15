"""写用例清理契约与残留核对（阶段 B）。

写用例必须自带可验证的清理声明，否则编译期直接拒绝：

    "risk": "write",
    "cleanup": {
        "allowed_tables": ["order_main"],
        "targets": [{"table": "order_main", "column": "remark"}],
        "marker": "VTA-${run}",
        "db": "ebuy_supplier_test_wn"        # 可选,缺省用只读 profile
    }

运行后用只读连接按 marker 反查每一张目标表的残留行数：全部 0 才 PASSED；
任意一张有残留 → FAILED；没有可用连接或查不出数 → NEEDS_CONFIG（证据不足，
不能当通过）。核对记录写进报告目录的 cleanup.json 与 cleanup_registry.json，
报告直接可查"删了多少、剩了多少"。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core.security import validate_sql_identifier
from core.sqlsafe import ident, like_value

_CLEANUP_PLACEHOLDERS = ("${run}", "${case_id}")
REGISTRY_NAME = "cleanup_registry.json"


def _identifier_error(value: Any, label: str) -> str:
    try:
        validate_sql_identifier(str(value or ""), label=label)
    except ValueError as exc:
        return str(exc)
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
    elif not any(token in marker for token in _CLEANUP_PLACEHOLDERS):
        errors.append("cleanup.marker 必须含 ${run} 或 ${case_id},否则残留无法归因到本次运行")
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
