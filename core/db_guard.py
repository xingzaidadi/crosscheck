"""DB 读写护栏:写操作只允许落在测试库 + AUTOTEST_ 命名空间 + 白名单表 + 行预算内。

设计目标(方案 v1.6 §3.12 ⑥):
  * 仅测试库:构造时 environment 含 prod/生产/线上 直接拒绝;
  * 仅 AUTOTEST_ 命名空间:marker 必须形如 ``AUTOTEST_<run>_<case>``,且必须出现在该表
    配置的标记列里;update/delete 一律按 marker 收窄,不接受任意 WHERE;
  * 白名单表:表不在 allowed_tables 里直接拒绝;
  * 行预算:造数行数累计不超过 max_rows,单事务超预算整批回滚;
  * 事务回滚 / 残留门禁:``rollback_round()`` 按写历史删除本轮造数,
    ``check_no_residue()`` / ``require_no_residue()`` 复用残留哨兵做跑后门禁。
"""
from __future__ import annotations

import re
from typing import Any

from core.residue import scan_residue
from core.sqlsafe import ident

MARKER_RE = re.compile(r"^AUTOTEST_[A-Za-z0-9_.:-]{1,120}$")
_PROD_TOKENS = ("prod", "生产", "线上")


class DbWriteRejected(PermissionError):
    """写操作被护栏拒绝(生产库 / 非白名单表 / 非 AUTOTEST_ 命名空间 / 缺 marker 列)。"""


class ResidueFound(RuntimeError):
    """跑后残留门禁:标记列仍有本轮 AUTOTEST_ 数据。"""


def is_marker(value: str) -> bool:
    return bool(MARKER_RE.match(str(value or "")))


class DbWriteGuard:
    def __init__(
        self,
        db: Any,
        *,
        allowed_tables: list[str],
        marker_columns: dict[str, str] | None = None,
        max_rows: int = 50,
        environment: str = "test",
    ):
        lowered = str(environment or "").lower()
        if any(token in lowered for token in _PROD_TOKENS):
            raise DbWriteRejected(f"禁止在生产库写入(environment={environment!r})")
        allowed = [ident(t, label="table") for t in allowed_tables]
        if not allowed:
            raise DbWriteRejected("allowed_tables 不能为空(默认拒绝一切写入)")
        self.db = db
        self.environment = environment
        self.allowed_tables = set(allowed)
        self.marker_columns = {
            ident(k, label="table"): ident(v, label="marker column")
            for k, v in (marker_columns or {}).items()
        }
        self.max_rows = int(max_rows)
        self.committed = 0
        self.history: list[dict[str, Any]] = []

    # ── 校验 ────────────────────────────────────────────────
    def _require_table(self, table: str) -> str:
        name = ident(table, label="table")
        if name not in self.allowed_tables:
            raise DbWriteRejected(f"表 {name!r} 不在白名单 {sorted(self.allowed_tables)} 内")
        return name

    def _marker_column(self, table: str) -> str:
        column = self.marker_columns.get(table)
        if not column:
            raise DbWriteRejected(f"表 {table!r} 未配置 marker 列,拒绝写入")
        return column

    def _require_marker(self, marker: str) -> str:
        value = str(marker or "")
        if not is_marker(value):
            raise DbWriteRejected(f"marker {value!r} 不在 AUTOTEST_ 命名空间内")
        return value

    def _reserve(self, rows: int) -> int:
        """行预算预检,返回本批可用的 max_total_rows。"""
        if rows < 1:
            raise DbWriteRejected("写入行数必须 ≥1")
        if self.committed + rows > self.max_rows:
            from db.client import WriteBudgetExceeded

            raise WriteBudgetExceeded(
                f"造数累计 {self.committed + rows} 行超过预算 {self.max_rows},拒绝写入")
        return rows

    def _record(self, op: str, table: str, marker: str, rows: int) -> None:
        self.history.append({"op": op, "table": table, "marker": marker, "rows": int(rows)})

    # ── 写操作 ──────────────────────────────────────────────
    def insert(self, table: str, row: dict[str, Any], *, marker: str) -> int:
        return self.insert_many(table, [row], marker=marker)

    def insert_many(self, table: str, rows: list[dict[str, Any]], *, marker: str) -> int:
        name = self._require_table(table)
        marker = self._require_marker(marker)
        column = self._marker_column(name)
        if not rows:
            raise DbWriteRejected("rows 不能为空")
        columns: list[str] = []
        for row in rows:
            if not isinstance(row, dict) or not row:
                raise DbWriteRejected("每行必须是非空 dict")
            if marker not in str(row.get(column, "")):
                raise DbWriteRejected(f"每行必须在 {column!r} 里带本次 marker {marker!r}")
            for key in row:
                col = ident(key, label="column")
                if col not in columns:
                    columns.append(col)
        remaining = self._reserve(len(rows))
        statements = []
        columns_sql = ", ".join(ident(col) for col in columns)
        for row in rows:
            params = {f"v{i}": row.get(col) for i, col in enumerate(columns)}
            placeholders = ", ".join(f":v{i}" for i in range(len(columns)))
            sql = (f"INSERT INTO {ident(name)} ({columns_sql}) "
                   f"VALUES ({placeholders})")  # sql-ok: columns_sql 经 ident() 收口,placeholders 为固定 :v{i} 绑定参数
            statements.append((sql, params))
        counts = self.db.execute_write_batch(statements, max_total_rows=remaining)
        self.committed += len(rows)
        self._record("insert", name, marker, sum(counts))
        return sum(counts)

    def update(self, table: str, values: dict[str, Any], *, marker: str) -> int:
        name = self._require_table(table)
        marker = self._require_marker(marker)
        column = self._marker_column(name)
        if not values:
            raise DbWriteRejected("values 不能为空")
        assignments = []
        params: dict[str, Any] = {"m": marker}
        for index, (key, value) in enumerate(values.items()):
            col = ident(key, label="column")
            if col == column:
                raise DbWriteRejected("不允许改写 marker 列(破坏命名空间隔离)")
            assignments.append(f"{ident(col)} = :u{index}")
            params[f"u{index}"] = value
        sql = (f"UPDATE {ident(name)} SET {', '.join(assignments)} "
               f"WHERE {ident(column)} = :m")  # sql-ok: assignments 由 ident(列名) 与固定 :u{i} 绑定参数拼接
        counts = self.db.execute_write_batch([(sql, params)], max_total_rows=self.max_rows)
        self._record("update", name, marker, sum(counts))
        return sum(counts)

    def delete(self, table: str, *, marker: str) -> int:
        name = self._require_table(table)
        marker = self._require_marker(marker)
        column = self._marker_column(name)
        sql = f"DELETE FROM {ident(name)} WHERE {ident(column)} = :m"
        counts = self.db.execute_write_batch([(sql, {"m": marker})],
                                             max_total_rows=self.max_rows)
        self._record("delete", name, marker, sum(counts))
        return sum(counts)

    # ── 逐轮回滚 / 残留门禁 ────────────────────────────────
    def rollback_round(self) -> dict[str, Any]:
        """按写历史把本轮造数行整批删除(单事务,超预算整批回滚)。"""
        targets: list[tuple[str, str]] = []
        for record in self.history:
            if record["op"] != "insert":
                continue
            pair = (record["table"], record["marker"])
            if pair not in targets:
                targets.append(pair)
        statements = []
        for table, marker in targets:
            column = self.marker_columns.get(table)
            if not column:
                continue
            statements.append((f"DELETE FROM {ident(table)} WHERE {ident(column)} = :m",
                               {"m": marker}))
        deleted = 0
        if statements:
            counts = self.db.execute_write_batch(statements, max_total_rows=self.max_rows)
            deleted = sum(counts)
        self.committed = 0
        self._record("rollback", ",".join(sorted({t for t, _ in targets})), "", deleted)
        return {"deleted": deleted,
                "tables": {table: marker for table, marker in targets}}

    def residue_tables(self) -> list[tuple[str, str]]:
        return sorted(self.marker_columns.items())

    def check_no_residue(self) -> list[dict[str, Any]]:
        """扫配置的标记列,返回仍在库里的 AUTOTEST_ 残留(只读)。"""
        return scan_residue(self.db, self.residue_tables(), prefix="AUTOTEST")

    def require_no_residue(self) -> None:
        left = self.check_no_residue()
        if left:
            values = ", ".join(f"{item['table']}.{item['column']}={item['value']}" for item in left)
            raise ResidueFound(f"发现残留造数 [{values}]")
