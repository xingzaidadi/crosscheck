"""
DB 访问。只读优先:查询/校验用只读连接;写操作(造数/清理)走独立测试账号连接。

规模化建议:写操作用独立测试账号或接密钥系统 —— 未配妥不开写入类用例,遇到时告警不卡死。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from core.security import validate_sql_identifier


def _engine_from_params(p: dict) -> Engine:
    """
    用显式参数建 MySQL 引擎。密码走 quote_plus 转义后拼 URL,
    避免密码里的特殊字符(- / 等)被 URL 解析吃掉导致 Access denied
    —— 这是真实库上踩过的坑:直接拼明文密码会偶发鉴权失败。
    """
    user = quote_plus(str(p["user"]))
    pwd = quote_plus(str(p["password"]))
    host = p["host"]
    port = p.get("port", 3306)
    db = p["database"]
    driver = p.get("driver", "mysql+pymysql")
    url = f"{driver}://{user}:{pwd}@{host}:{port}/{db}?charset=utf8mb4"
    return create_engine(url, pool_pre_ping=True, pool_recycle=1800)


class WriteBudgetExceeded(RuntimeError):
    """写事务累计影响行数超过上限:整批回滚,不提交任何删除。"""


class DbClient:
    def __init__(
        self,
        dsn_readonly: str | None = None,
        dsn_write: str | None = None,
        *,
        readonly_params: dict | None = None,
        write_params: dict | None = None,
    ):
        """
        两种建连方式:
          - dsn_readonly / dsn_write:直接给 SQLAlchemy URL(sqlite 测试用)。
          - readonly_params / write_params:显式 {host,port,user,password,database}。
            真实 MySQL 用这个,密码特殊字符才不会把鉴权拼坏。
        """
        if readonly_params:
            self._ro: Engine = _engine_from_params(readonly_params)
        elif dsn_readonly:
            self._ro = create_engine(dsn_readonly, pool_pre_ping=True)
        else:
            raise ValueError("必须提供 dsn_readonly 或 readonly_params")

        if write_params:
            self._rw: Engine | None = _engine_from_params(write_params)
        elif dsn_write:
            self._rw = create_engine(dsn_write, pool_pre_ping=True)
        else:
            self._rw = None

    def query(self, sql: str, params: dict | None = None) -> list[dict[str, Any]]:
        """只读查询。校验/快照都走这里。"""
        with self._ro.connect() as conn:
            rows = conn.execute(text(sql), params or {})
            return [dict(r._mapping) for r in rows]

    def count_distinct(self, table: str, pk: str, where: str) -> int:
        """核对用:COUNT(DISTINCT 主键)。"""
        validate_sql_identifier(table, label="table")
        validate_sql_identifier(pk, label="primary key")
        sql = f"SELECT COUNT(DISTINCT {pk}) AS c FROM {table} WHERE {where}"
        return int(self.query(sql)[0]["c"])

    def execute_write(self, sql: str, params: dict | None = None) -> int:
        """写操作(清理造数)。必须走 self._rw(独立测试账号)。"""
        if self._rw is None:
            raise RuntimeError("未配置写连接,拒绝写操作(只读优先)")
        with self._rw.begin() as conn:
            result = conn.execute(text(sql), params or {})
            return result.rowcount

    def execute_write_batch(
        self,
        statements: list[tuple[str, dict | None]],
        *,
        max_total_rows: int | None = None,
    ) -> list[int]:
        """单事务执行多条写语句(清理用);累计影响行数超预算 → 抛异常整批回滚。"""
        if self._rw is None:
            raise RuntimeError("未配置写连接,拒绝写操作(只读优先)")
        counts: list[int] = []
        with self._rw.begin() as conn:
            for sql, params in statements:
                count = int(conn.execute(text(sql), params or {}).rowcount)
                counts.append(count)
                if max_total_rows is not None and sum(counts) > int(max_total_rows):
                    raise WriteBudgetExceeded(
                        f"累计影响 {sum(counts)} 行超过上限 {max_total_rows},已回滚")
        return counts

    @property
    def dialect(self) -> str:
        """只读连接的方言名(sqlite / mysql …)。"""
        return self._ro.dialect.name

    def _metadata_query(self, kind: str, table: str | None = None):
        """Return dialect-specific metadata SQL, without pretending all DBs are MySQL."""
        dialect = self.dialect
        if dialect == "sqlite":
            if kind == "tables":
                return "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'", {}
            return f"PRAGMA table_info({table})", {}
        if dialect == "mysql":
            if kind == "tables":
                return ("SELECT TABLE_NAME AS name FROM INFORMATION_SCHEMA.TABLES "
                        "WHERE TABLE_SCHEMA = DATABASE()"), {}
            return ("SELECT COLUMN_NAME AS name FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t ORDER BY ORDINAL_POSITION"), {"t": table}
        if dialect == "postgresql":
            if kind == "tables":
                return ("SELECT table_name AS name FROM information_schema.tables "
                        "WHERE table_schema = current_schema()"), {}
            return ("SELECT column_name AS name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = :t "
                    "ORDER BY ordinal_position"), {"t": table}
        raise RuntimeError(f"database dialect {dialect!r} requires a reviewed database plugin")

    def tables(self) -> list[str]:
        """列出库里所有表名。diff 安全网用它做整库前后对比。"""
        sql, params = self._metadata_query("tables")
        rows = self.query(sql, params)
        return [r["name"] for r in rows]

    def row_count(self, table: str) -> int:
        """表行数(count(*))。快照用。"""
        validate_sql_identifier(table, label="table")
        return int(self.query(f"SELECT COUNT(*) AS c FROM {table}")[0]["c"])

    def primary_key(self, table: str) -> list[str]:
        """列出主键列(按主键内顺序)。无主键/表不存在返回 [](行级快照据此决定是否退化)。"""
        from core.observability import observe_swallowed

        validate_sql_identifier(table, label="table")
        try:
            dialect = self.dialect
            if dialect == "sqlite":
                rows = self.query(f"PRAGMA table_info({table})")
                keys = [(int(r.get("pk") or 0), str(r["name"])) for r in rows]
                return [name for pk, name in sorted(keys) if pk > 0]
            if dialect == "mysql":
                rows = self.query(
                    "SELECT COLUMN_NAME AS name FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
                    "AND CONSTRAINT_NAME = 'PRIMARY' ORDER BY ORDINAL_POSITION", {"t": table})
                return [str(r["name"]) for r in rows]
            if dialect == "postgresql":
                rows = self.query(
                    "SELECT kcu.column_name AS name FROM information_schema.table_constraints tc "
                    "JOIN information_schema.key_column_usage kcu "
                    "ON tc.constraint_name = kcu.constraint_name "
                    "AND tc.table_schema = kcu.table_schema AND tc.table_name = kcu.table_name "
                    "WHERE tc.constraint_type = 'PRIMARY KEY' "
                    "AND tc.table_schema = current_schema() AND tc.table_name = :t "
                    "ORDER BY kcu.ordinal_position", {"t": table})
                return [str(r["name"]) for r in rows]
        except Exception as exc:  # noqa: BLE001  取不到主键就退化到表级行数
            observe_swallowed("db.primary_key", exc)
        return []

    def columns(self, table: str) -> list[str]:
        """列出表的字段名。自动建模把接口参数往这些列上匹配。"""
        validate_sql_identifier(table, label="table")
        if self.dialect == "sqlite":
            rows = self.query(f"PRAGMA table_info({table})")
            return [r["name"] for r in rows]
        sql, params = self._metadata_query("columns", table)
        rows = self.query(sql, params)
        return [r["name"] for r in rows]

    def close(self) -> None:
        """释放连接池(测试/关停时调用,避免占用文件句柄)。"""
        self._ro.dispose()
        if self._rw is not None:
            self._rw.dispose()
