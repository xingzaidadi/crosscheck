"""SQL 拼接静态守卫:core 里拼进 SQL 的表/列/主键必须经 ident()。

为什么要有这层:表名/列名无法参数化,只能拼字符串;单靠"上游配置校验"漏一处就
是一条注入路径。这里用 AST 扫所有 f-string SQL,要求插值表达式只能是 ident(...)、
数值 int(...)、或审查过的 SQL 片段(where/from_clause),其余必须显式标注
``# sql-ok: <原因>``,否则测试失败——新增报表/查询时自动被这条门禁接住。
"""
import ast
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.query_mapper import QueryMapper  # noqa: E402

SQL_KEYWORDS = ("SELECT ", "DELETE ", "INSERT ", "UPDATE ", " FROM ", " WHERE ")
# 审查过的"片段":整段 WHERE / FROM(含 JOIN/ON)、已渲染好的条件。
SAFE_FRAGMENTS = {"where", "from_clause", "where.sql"}


def _is_ident_call(expr: ast.AST) -> bool:
    return (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
            and expr.func.id == "ident")


def _is_int_call(expr: ast.AST) -> bool:
    return (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
            and expr.func.id == "int")


def _sql_fstrings(tree: ast.AST):
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        text = "".join(v.value for v in node.values
                       if isinstance(v, ast.Constant) and isinstance(v.value, str))
        if any(key in " " + text for key in SQL_KEYWORDS):
            yield node


def _violations(path: Path) -> list[str]:
    src = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(src)
    lines = src.splitlines()
    out = []
    for node in _sql_fstrings(tree):
        start = max(0, node.lineno - 2)
        end = min(len(lines), getattr(node, "end_lineno", node.lineno))
        if any("# sql-ok" in lines[i] for i in range(start, end)):
            continue
        for value in node.values:
            if not isinstance(value, ast.FormattedValue):
                continue
            expr = value.value
            rendered = ast.unparse(expr)
            if _is_ident_call(expr) or _is_int_call(expr) or rendered in SAFE_FRAGMENTS:
                continue
            out.append(f"{path.relative_to(ROOT)}:{node.lineno}: 未收口的插值 {rendered!r}")
    return out


def test_core_sql_interpolations_are_wrapped():
    problems = []
    for path in sorted((ROOT / "core").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        problems.extend(_violations(path))
    assert not problems, "SQL 插值未经过 ident(),或未标注 # sql-ok:\n" + "\n".join(problems)


@pytest.mark.parametrize("mapping,label", [
    ({"table": "t; DROP TABLE users", "pk": "id"}, "mapping table"),
    ({"table": "t", "pk": "id FROM users --"}, "mapping primary key"),
    ({"table": "t", "table_alias": "a b", "pk": "id"}, "mapping table alias"),
    ({"table": "t", "pk": "id", "joins": [{"table": "j; --", "on": "1=1"}]}, "join table"),
])
def test_query_mapper_rejects_unsafe_identifiers(mapping, label):
    with pytest.raises(ValueError, match=label):
        QueryMapper(mapping)


def test_query_mapper_accepts_realistic_mapping():
    mapper = QueryMapper({
        "table": "purchase_order", "table_alias": "po", "pk": "id",
        "joins": [{"table": "supplier", "alias": "s", "on": "po.supplier_id = s.id"}],
    })
    assert mapper.pk_ref == "po.id"
    assert "JOIN supplier s ON" in mapper.from_clause
