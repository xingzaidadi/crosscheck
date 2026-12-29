"""
哨兵快照 + DB Diff 安全网。

执行安全网(每次):对整库表拍前后行数快照,
  - 发生行数变化的表 ⊆ allowed_tables ?  否则 FAIL(动了未声明的表,潜在缺陷/副作用)。
  - allowed_tables 内的变化视为本次造数(marker 隔离 + 事后清理兜底)。

行级快照(用例声明了 ``expected.declared_row_changes`` 时启用):
  对 allowed ∪ expected ∪ 声明表里的每张有主键的表,拍"主键集合 + 行内容 hash"前后快照;
  inserted / updated / deleted 逐行比对,任何行变化都必须被某条声明覆盖
  (声明可限定 change 类型、marker 子串、max_rows 预算),否则 FAIL 并给出表名+主键。
  无主键的表退化为表级行数比对。

前提:测试库在本次用例期间安静 → 初期强制串行执行。
大库可只盯 allowed_tables ∪ expected 表(watch 模式),避免全库扫描过慢。
"""
from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from core.observability import observe_swallowed
from core.sqlsafe import ident
from core.interfaces import Expected, Verdict
if TYPE_CHECKING:
    from db.client import DbClient

_ROW_KINDS = {"inserted": "insert", "updated": "update", "deleted": "delete"}


def row_hash(row: dict[str, Any]) -> str:
    """行内容 hash:列顺序无关,值统一转字符串(时间/Decimal 也能稳定出 hash)。"""
    payload = json.dumps(row, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def row_key(row: dict[str, Any], pk_columns: list[str]) -> tuple[str, ...]:
    return tuple("" if row.get(c) is None else str(row.get(c)) for c in pk_columns)


def diff_rows(before: dict[tuple[str, ...], str],
              after: dict[tuple[str, ...], str]) -> dict[str, list[tuple[str, ...]]]:
    """按主键集合 + 内容 hash 分类:新增 / 删除 / 更新。"""
    return {
        "inserted": sorted(k for k in after if k not in before),
        "deleted": sorted(k for k in before if k not in after),
        "updated": sorted(k for k in before if k in after and before[k] != after[k]),
    }


def _row_contains(before_row: dict | None, after_row: dict | None, needle: str) -> bool:
    needle = str(needle)
    for row in (before_row, after_row):
        if not row:
            continue
        text = json.dumps(row, sort_keys=True, default=str, ensure_ascii=False)
        if needle in text:
            return True
    return False


def _fmt_key(key: tuple[str, ...]) -> str:
    return "(" + ",".join(key) + ")"


class SnapshotGuard:
    def __init__(self, db: DbClient, full_scan: bool = True):
        self.db = db
        self.full_scan = full_scan      # True=整库;False=只盯 allowed ∪ expected 表
        self._before: dict[str, int] = {}
        self._before_rows: dict[str, dict[tuple[str, ...], dict]] = {}

    def _watch_tables(self, expected: Expected) -> list[str]:
        if self.full_scan:
            return self.db.tables()
        tabs = set(expected.allowed_tables) | {a.table for a in expected.db}
        return sorted(tabs)

    def _row_watch_tables(self, expected: Expected) -> list[str]:
        tabs = set(expected.allowed_tables) | {a.table for a in expected.db}
        for decl in expected.declared_row_changes or []:
            if isinstance(decl, dict) and decl.get("table"):
                tabs.add(str(decl["table"]))
        return sorted(tabs)

    def _counts(self, tables: list[str]) -> dict[str, int]:
        out = {}
        for t in tables:
            try:
                out[t] = self.db.row_count(t)
            except Exception as exc:  # noqa: BLE001  某些系统表/视图取不到行数,跳过
                observe_swallowed("snapshot._counts", exc)
        return out

    def _read_rows(self, table: str) -> dict[tuple[str, ...], dict] | None:
        """整表读(只读连接)。无主键或读不到 → None(退化为表级行数)。"""
        pk = self.db.primary_key(table)
        if not pk:
            return None
        try:
            rows = self.db.query(f"SELECT * FROM {ident(table)}")
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("snapshot._read_rows", exc)
            return None
        return {row_key(row, pk): row for row in rows}

    def snapshot_before(self, expected: Expected) -> None:
        self._before = self._counts(self._watch_tables(expected))
        self._before_rows = {}
        if expected.declared_row_changes:
            for table in self._row_watch_tables(expected):
                rows = self._read_rows(table)
                if rows is not None:
                    self._before_rows[table] = rows

    def _row_level_details(self, expected: Expected, marker: str) -> list[str]:
        declarations = [d for d in expected.declared_row_changes or [] if isinstance(d, dict)]
        consumed: dict[int, int] = {}
        undeclared: list[tuple[str, str, tuple[str, ...], int | None]] = []
        for table, before_rows in self._before_rows.items():
            after_rows = self._read_rows(table)
            if after_rows is None:
                continue
            diff = diff_rows(
                {k: row_hash(v) for k, v in before_rows.items()},
                {k: row_hash(v) for k, v in after_rows.items()},
            )
            for bucket, kind in _ROW_KINDS.items():
                for key in diff[bucket]:
                    before_row = before_rows.get(key)
                    after_row = after_rows.get(key)
                    matched = False
                    budget_limit: int | None = None
                    for index, decl in enumerate(declarations):
                        if str(decl.get("table") or "") != table:
                            continue
                        want = str(decl.get("change") or "any")
                        if want not in ("any", kind):
                            continue
                        contains = decl.get("contains")
                        if contains is None:
                            contains = marker
                        if contains and not _row_contains(before_row, after_row, str(contains)):
                            continue
                        limit = decl.get("max_rows")
                        if limit is not None and consumed.get(index, 0) >= int(limit):
                            budget_limit = int(limit)
                            continue
                        consumed[index] = consumed.get(index, 0) + 1
                        matched = True
                        break
                    if not matched:
                        undeclared.append((table, kind, key, budget_limit))
        if not undeclared:
            return []
        parts = []
        for table, kind, key, budget_limit in undeclared:
            part = f"{table}:{kind} pk={_fmt_key(key)}"
            if budget_limit is not None:
                part += f" 超出声明预算 max_rows={budget_limit}"
            parts.append(part)
        declared = ", ".join(
            f"{d.get('table')}:{d.get('change') or 'any'}" for d in declarations) or "无"
        return [f"行级 diff 安全网:未声明的行变化 [{'; '.join(parts)}](declared=[{declared}])"]

    def snapshot_after(self, expected: Expected, marker: str) -> tuple[Verdict, list[str]]:
        after = self._counts(self._watch_tables(expected))
        allowed = set(expected.allowed_tables)

        changed = [t for t in after
                   if after.get(t) != self._before.get(t, after.get(t))]
        # 新出现/消失的表也算变化
        changed += [t for t in after if t not in self._before]
        changed += [t for t in self._before if t not in after]

        unexpected = [t for t in changed if t not in allowed]
        if unexpected:
            deltas = ", ".join(
                f"{t}:{self._before.get(t,'∅')}→{after.get(t,'∅')}" for t in unexpected)
            return Verdict.FAIL, [f"diff 安全网:动了未声明的表 [{deltas}](allowed={sorted(allowed)})"]

        if expected.declared_row_changes:
            row_details = self._row_level_details(expected, marker)
            if row_details:
                return Verdict.FAIL, row_details
        return Verdict.PASS, []

    def model_discovery_diff(self) -> dict:
        """建模阶段:整库表清单前后对比,产出'功能→表'草稿。"""
        after = self._counts(self.db.tables())
        return {t: {"before": self._before.get(t), "after": after.get(t)}
                for t in after if after.get(t) != self._before.get(t)}
