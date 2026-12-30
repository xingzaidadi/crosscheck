"""Phase 5 真机 DB 层 soak(方案 v1.6 §3.12 ⑤ 真机口径):3 个测试库 × 20 用例 × 5 次。

每个系统落到对应测试库的专用表 ``autotest_soak_rows``:
  每条用例每轮独立 ``AUTOTEST_<run_id>_r<round>_<case_id>`` marker →
  DbWriteGuard(白名单表 + AUTOTEST_ marker + 行预算)插入 → 回读校验恰好 1 行 →
  按 marker 删除 → 轮末 scan_residue 残留门禁必须 0。
只写专用表,不碰业务表;本轮新建的专用表在 soak 全部通过后 DROP,
有残留则保留现场(不删表)供排查。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

from core.db_guard import DbWriteGuard
from core.soak_template import (
    TPL_CASES_PER_SYSTEM,
    TPL_ROUNDS,
    build_soak_matrix,
    run_template_soak,
)
from core.sqlsafe import ident

SOAK_TABLE = "autotest_soak_rows"
MARKER_COLUMN = "marker"
MODE = "live_test_db"
SCOPE_NOTE = (
    "真机测试库上的 3 系统 × 20 用例 × 5 次 DB 层 soak:每轮每用例独立 AUTOTEST_ marker、"
    "白名单专用表写入/回读/删除、轮末残留门禁 0;不是 UI/API 外部验收的替身"
)


def table_ddl(table: str = SOAK_TABLE) -> str:
    """专用 soak 表的建表语句(sqlite / mysql 通用)。"""
    return (
        f"CREATE TABLE IF NOT EXISTS {ident(table, label='table')} ("
        "marker VARCHAR(255) NOT NULL, "
        "case_id VARCHAR(128) NOT NULL, "
        "round_no INTEGER NOT NULL, "
        "case_role VARCHAR(32) NOT NULL)"
    )


def drop_ddl(table: str = SOAK_TABLE) -> str:
    return f"DROP TABLE IF EXISTS {ident(table, label='table')}"


def marker_count_sql(table: str = SOAK_TABLE) -> str:
    return (f"SELECT COUNT(*) AS c FROM {ident(table, label='table')} "
            f"WHERE {ident(MARKER_COLUMN, label='column')} = :m")


def row_count_sql(table: str = SOAK_TABLE) -> str:
    return f"SELECT COUNT(*) AS c FROM {ident(table, label='table')}"


def _setup_system(name: str, db: Any, table: str) -> dict[str, Any]:
    """建/查专用表:表已存在且有行就拒绝(不覆盖既有数据),否则建表并记账。"""
    existed = table in {str(t) for t in db.tables()}
    if existed:
        rows = db.query(row_count_sql(table))
        count = int(rows[0]["c"]) if rows else 0
        if count:
            raise ValueError(
                f"{name}: 专用表 {table} 非空({count} 行),拒绝运行以免覆盖既有数据")
    else:
        db.execute_write(table_ddl(table))
    return {"existed_before": existed, "created": not existed, "dropped": False}


def summarize_systems(report: dict[str, Any], systems: list[str]) -> dict[str, dict[str, int]]:
    """按系统汇总轮次结果:执行数 / 通过数 / 不重复 marker 数 / 残留数。"""
    markers: dict[str, set[str]] = {name: set() for name in systems}
    summary: dict[str, dict[str, int]] = {
        name: {"executions": 0, "passed": 0, "distinct_markers": 0, "residue": 0}
        for name in systems
    }
    for rnd in report.get("rounds") or []:
        for item in rnd.get("cases") or []:
            name = str(item.get("system") or "")
            bucket = summary.setdefault(
                name, {"executions": 0, "passed": 0, "distinct_markers": 0, "residue": 0})
            bucket["executions"] += 1
            if item.get("passed"):
                bucket["passed"] += 1
            if item.get("marker"):
                markers.setdefault(name, set()).add(str(item["marker"]))
        for item in rnd.get("residue") or []:
            name = str(item.get("system") or "")
            if name in summary:
                summary[name]["residue"] += 1
    for name, bucket in summary.items():
        bucket["distinct_markers"] = len(markers.get(name, set()))
    return summary


def run_live_db_soak(
    run_id: str,
    *,
    clients: Mapping[str, Any],
    systems: list[str] | None = None,
    cases_per_system: int = TPL_CASES_PER_SYSTEM,
    rounds: int = TPL_ROUNDS,
    table: str = SOAK_TABLE,
    environment: str = "test",
) -> dict[str, Any]:
    """在真实测试库上跑满「3 系统 × N 用例 × R 轮」soak,返回可落盘报告。

    ``clients`` 是 系统名 → DbClient(需配好只读 + 写连接)。报告只含系统名与计数,
    不落任何连接参数(host / 账号 / 口令)。
    """
    names = [str(s).strip() for s in (systems if systems is not None else list(clients))]
    names = [s for s in names if s]
    missing = [s for s in names if s not in clients]
    if missing:
        raise ValueError(f"缺少系统的 DbClient: {missing}")
    matrix = build_soak_matrix(names, cases_per_system=cases_per_system, rounds=rounds)

    cleanup_state: dict[str, dict[str, Any]] = {}
    guards: dict[str, DbWriteGuard] = {}
    for name in names:
        cleanup_state[name] = _setup_system(name, clients[name], table)
        guards[name] = DbWriteGuard(
            clients[name],
            allowed_tables=[table],
            marker_columns={table: MARKER_COLUMN},
            max_rows=cases_per_system * rounds + 5,
            environment=environment,
        )

    def prepare(case: dict[str, Any], marker: str, round_index: int) -> None:
        name = str(case["system"])
        guards[name].insert(table, {
            "marker": marker,
            "case_id": str(case["case_id"]),
            "round_no": int(round_index),
            "case_role": str(case.get("role") or ""),
        }, marker=marker)
        rows = clients[name].query(marker_count_sql(table), {"m": marker})
        count = int(rows[0]["c"]) if rows else 0
        if count != 1:
            raise RuntimeError(f"{name}/{case['case_id']}: 回读 {marker} 行数={count},期望 1")

    def cleanup(case: dict[str, Any], marker: str) -> None:
        name = str(case["system"])
        deleted = guards[name].delete(table, marker=marker)
        if int(deleted) != 1:
            raise RuntimeError(
                f"{name}/{case['case_id']}: 清理 {marker} 影响 {deleted} 行,期望 1")

    def residue_check() -> list[dict[str, Any]]:
        leaked: list[dict[str, Any]] = []
        for name in names:
            for item in guards[name].check_no_residue():
                leaked.append({"system": name, **item})
        return leaked

    report = run_template_soak(
        matrix, run_id=run_id,
        prepare_case=prepare, cleanup_case=cleanup, residue_check=residue_check,
    )
    summary = summarize_systems(report, names)

    # 只对「本系统全部用例通过且当前无残留」的库删掉本轮新建的专用表;
    # 有残留/失败的库保留现场(不删表)供排查。
    for name in names:
        state = cleanup_state[name]
        if not state["created"]:
            continue
        system_clean = (summary[name]["passed"] == summary[name]["executions"]
                        and not guards[name].check_no_residue())
        if system_clean:
            clients[name].execute_write(drop_ddl(table))
            state["dropped"] = True

    report["generated_at"] = datetime.now().replace(microsecond=0).isoformat()
    report["mode"] = MODE
    report["scope_note"] = SCOPE_NOTE
    report["systems"] = list(names)
    report["table"] = table
    report["table_cleanup"] = cleanup_state
    report["system_summary"] = summary
    return report
