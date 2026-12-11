"""
核心:把检索接口的请求参数,按 query_mapping 知识,确定性地翻译成 SQL WHERE 条件。

不让 AI 临场猜。映射规则写在知识库 query_mapping/<feature>.json,人工确认一次。
支持 op: eq / like / in /（可扩展 gt/lt/between），枚举翻译,固定条件。

安全:值一律走 SQLAlchemy 绑定参数(:p0, :p1 …),不做字符串拼接,杜绝注入。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_ALLOWED_OPS = {"eq", "like", "in"}
_ALLOWED_JOIN_TYPES = {"JOIN", "INNER JOIN", "LEFT JOIN", "LEFT OUTER JOIN",
                       "RIGHT JOIN", "RIGHT OUTER JOIN", "FULL JOIN"}
# 语句分隔与注释是拼接型注入最直接的载体;映射里的自由片段(fixed_where / on)
# 必须经人审,这里只拒绝"一眼就是注入"的形态,不做 SQL 全解析。
_FORBIDDEN_FRAGMENT = re.compile(r";|--|/\*|\*/|\bDROP\b|\bDELETE\b|\bUPDATE\b|\bINSERT\b", re.I)


def _fragment(value: Any, *, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    if _FORBIDDEN_FRAGMENT.search(text):
        raise ValueError(f"{label} 含不允许的 SQL 片段: {text[:80]!r}")
    if text.count("(") != text.count(")"):
        raise ValueError(f"{label} 括号不配对: {text[:80]!r}")
    return text


def _column(value: Any, *, label: str) -> None:
    from core.sqlsafe import ident
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    for part in text.split("."):
        ident(part, label=label)


def validate_mapping(mapping: dict[str, Any]) -> None:
    """校验 query_mapping 的结构与可拼接片段;不合法在加载期失败,不把坏映射送进库。

    只校验"能不能安全地拼/绑":结构性字段(table/pk/column/op/join) + 自由片段
    (fixed_where/on)的注入形态。语义是否正确仍由人审负责。
    """
    if not isinstance(mapping, dict):
        raise ValueError(f"query_mapping 必须是 dict,实际 {type(mapping).__name__}")
    from core.sqlsafe import ident
    table = str(mapping.get("table", "") or "").strip()
    if table:
        ident(table, label="mapping table")
    alias = str(mapping.get("table_alias", "") or "").strip()
    if alias:
        ident(alias, label="mapping table alias")
    pk = str(mapping.get("pk", "id") or "id").strip()
    ident(pk, label="mapping primary key")

    fixed_where = str(mapping.get("fixed_where", "") or "").strip()
    if fixed_where:
        _fragment(fixed_where, label="fixed_where")

    param_map = mapping.get("param_map", {})
    if not isinstance(param_map, dict):
        raise ValueError("param_map 必须是 dict")
    for api_key, spec in param_map.items():
        if not isinstance(spec, dict):
            raise ValueError(f"param_map[{api_key!r}] 必须是 dict")
        column = str(spec.get("column", "") or "").strip()
        if not column:
            raise ValueError(f"param_map[{api_key!r}] 缺少 column")
        if column != "_SKIP_":
            _column(column, label=f"param_map[{api_key!r}].column")
        op = str(spec.get("op", "eq") or "eq")
        if op not in _ALLOWED_OPS:
            raise ValueError(f"param_map[{api_key!r}] 不支持的 op: {op}")
        if op == "like":
            wrap = str(spec.get("wrap", "%{v}%") or "")
            if "{v}" not in wrap:
                raise ValueError(f"param_map[{api_key!r}].wrap 必须包含 {{v}}")
        if "enum_translation" in spec and not isinstance(spec["enum_translation"], dict):
            raise ValueError(f"param_map[{api_key!r}].enum_translation 必须是 dict")
        if "skip_values" in spec and not isinstance(spec["skip_values"], (list, tuple)):
            raise ValueError(f"param_map[{api_key!r}].skip_values 必须是 list")

    joins = mapping.get("joins", []) or []
    if not isinstance(joins, list):
        raise ValueError("joins 必须是 list")
    for index, join in enumerate(joins):
        if not isinstance(join, dict):
            raise ValueError(f"joins[{index}] 必须是 dict")
        ident(str(join.get("table", "") or "").strip(), label="join table")
        join_alias = str(join.get("alias", "") or "").strip()
        if join_alias:
            ident(join_alias, label="join alias")
        _fragment(join.get("on"), label=f"joins[{index}].on")
        join_type = str(join.get("type", "JOIN") or "JOIN").upper()
        if join_type not in _ALLOWED_JOIN_TYPES:
            raise ValueError(f"joins[{index}] 不支持的 type: {join_type}")


@dataclass
class WhereClause:
    """一段可直接喂给 SQLAlchemy 的 WHERE:sql 用命名占位符,params 是绑定值。"""
    sql: str
    params: dict[str, Any] = field(default_factory=dict)


# "不筛选"哨兵值:这些值表示前端没选该条件,不能进 WHERE(否则会把数据滤空)。
# 真实接口里 -1 / "-1" / 空串 / 空数组都是"全部"的意思。
DEFAULT_SENTINELS: tuple = (None, "", -1, "-1")


class QueryMapper:
    def __init__(self, mapping: dict[str, Any]):
        validate_mapping(mapping)
        self.mapping = mapping
        self.param_map: dict[str, dict] = mapping.get("param_map", {})
        self.fixed_where: str = mapping.get("fixed_where", "").strip()
        # 主表 + 可选别名 + 可选关联表(接口的某些隐含过滤往往落在关联表,
        # 单表 WHERE 表达不了,必须 join —— 这是实证得到的结论)。
        self.table: str = mapping.get("table", "")
        self.alias: str = mapping.get("table_alias", "").strip()
        self.pk: str = mapping.get("pk", "id")
        self.joins: list[dict] = mapping.get("joins", []) or []
        # 表/别名/主键会拼进 SQL(无法参数化),构造时就校验,
        # 让不合法的 query_mapping 在加载期失败,而不是把 `x; DROP TABLE` 送进库。
        from core.sqlsafe import ident
        if self.table:
            ident(self.table, label="mapping table")
        if self.alias:
            ident(self.alias, label="mapping table alias")
        ident(self.pk, label="mapping primary key")
        for join in self.joins:
            ident(join.get("table", ""), label="join table")
            if str(join.get("alias", "") or "").strip():
                ident(join["alias"], label="join alias")

    @property
    def from_clause(self) -> str:
        """FROM 子句:主表(可带别名)+ 声明的 JOIN。有 join 时数量核对必须 COUNT(DISTINCT pk)。"""
        base = f"{self.table} {self.alias}".strip() if self.alias else self.table
        parts = [base]
        for j in self.joins:
            jtype = (j.get("type") or "JOIN").upper()
            tbl = j["table"]
            al = j.get("alias", "").strip()
            on = j["on"]
            tbl_ref = f"{tbl} {al}".strip() if al else tbl
            parts.append(f"{jtype} {tbl_ref} ON {on}")
        return " ".join(parts)

    @property
    def pk_ref(self) -> str:
        """带别名限定的主键引用(有 join 时避免列名歧义)。"""
        return f"{self.alias}.{self.pk}" if self.alias else self.pk

    @property
    def has_joins(self) -> bool:
        return bool(self.joins)

    def _is_sentinel(self, spec: dict, value: Any) -> bool:
        """判断该值是否"不筛选"。param_map 可用 skip_values 自定义额外哨兵。"""
        if value == [] or value == {}:
            return True
        sentinels = set(DEFAULT_SENTINELS) | set(spec.get("skip_values", []))
        try:
            return value in sentinels
        except TypeError:        # 不可哈希(如 list),上面已处理空容器
            return False

    def build_where(self, api_params: dict[str, Any]) -> WhereClause:
        """接口请求参数 → WHERE。未声明参数、哨兵值均忽略。"""
        conditions: list[str] = []
        params: dict[str, Any] = {}
        i = 0

        if self.fixed_where:
            fixed_where = self.fixed_where
            actor = api_params.get("__current_user_id") or api_params.get("currentUserId")
            if actor and "{{current_user_id}}" in fixed_where:
                fixed_where = fixed_where.replace("{{current_user_id}}", str(actor))
            conditions.append(f"({fixed_where})")

        for api_key, raw_value in api_params.items():
            spec = self.param_map.get(api_key)
            if spec is None or self._is_sentinel(spec, raw_value):
                continue  # 未声明或"不筛选",跳过
            col = spec["column"]
            if col == "_SKIP_":
                continue  # 显式声明不参与主表 WHERE(如关联表字段)
            value = self._translate_enum(spec, raw_value)
            op = spec.get("op", "eq")

            if op == "eq":
                key = f"p{i}"; i += 1
                conditions.append(f"{col} = :{key}")
                params[key] = value
            elif op == "like":
                key = f"p{i}"; i += 1
                wrap = spec.get("wrap", "%{v}%")
                conditions.append(f"{col} LIKE :{key}")
                params[key] = wrap.replace("{v}", str(value))
            elif op == "in":
                values = value if isinstance(value, (list, tuple)) else [value]
                keys = []
                for v in values:
                    key = f"p{i}"; i += 1
                    keys.append(f":{key}")
                    params[key] = v
                conditions.append(f"{col} IN ({', '.join(keys)})")
            else:
                raise ValueError(f"query_mapping 不支持的 op: {op}（参数 {api_key}）")

        sql = " AND ".join(conditions) if conditions else "1=1"
        return WhereClause(sql=sql, params=params)

    @staticmethod
    def _translate_enum(spec: dict, value: Any) -> Any:
        table = spec.get("enum_translation")
        if not table:
            return value
        if isinstance(value, (list, tuple)):
            return [table.get(v, v) for v in value]
        return table.get(value, value)

    def unknown_params(self, api_params: dict[str, Any]) -> list[str]:
        """返回接口传了、但 param_map 没声明的参数名（提示知识库待补）。"""
        return [k for k, v in api_params.items()
                if k not in self.param_map and v not in (None, "")]
