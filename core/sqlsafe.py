"""SQL 标识符收口:表名/列名拼进 SQL 前统一从这里过。

背景:框架大量用 f-string 把表名、列名拼进 SQL(表/列无法参数化),过去只在上游
配置处校验。本模块把校验前移到**每个拼接点**,任何调用方漏校验也拼不出危险片段。

用法:
    sql = f"SELECT {ident(column)} FROM {ident(table)} WHERE id = :id"
    sql = f"... WHERE {ident(col)} LIKE :p"      # 值仍走绑定参数,不要拼进 SQL
"""
from __future__ import annotations

from core.security import validate_sql_identifier


def ident(value: str, *, label: str = "SQL identifier") -> str:
    """校验并原样返回一个 SQL 标识符(可带 schema 前缀)。非法即抛 ValueError。"""
    return validate_sql_identifier(value, label=label)


def idents(values, *, label: str = "SQL identifier") -> list[str]:
    return [ident(value, label=label) for value in values]


def like_value(value: str, *, escape: str = "!") -> str:
    """把 LIKE 的值转义后再交给绑定参数(不是拼 SQL):% _ 与转义符本身。"""
    text = str(value)
    for token in (escape, "%", "_"):
        text = text.replace(token, escape + token)
    return text
