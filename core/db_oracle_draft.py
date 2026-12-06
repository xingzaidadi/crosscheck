"""db 判定草稿(通用、零业务):库表结构 + 该用例录制到的响应字段 → 行存在性断言候选。

输入素材(进输入指纹,不落盘):
  schema   {表: [列]}                       knowledge_base/schema_map 自省结果
  observed {用例键: {fields: {列: 观测值}, sources: [录制来源]}}
           该用例成功响应(含列表首元素/一层嵌套)里,驼峰转下划线后能与某张表列名对齐的标量;
           敏感键(password/token/...)丢弃。

草稿只处理 ORACLE_REVIEW_REQUIRED + db 层、且用例正文点名了某张表的缺口:
  {"key": "db_row_draft:<表>", "strategy": "db_row", "table": 表, "operator": "row_exists",
   "where": "<标识列> = <观测值>", "fields": {...}, "observed_from": [...], "needs_review": [...]}
where 用的是录制时的静态值,审核人要参数化;fields 是响应里可对到列的观测,拿来起草断言。
产物永远只是候选:进模板 value.drafted_candidates,status 仍 pending,不闭合任何判定状态。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_CAMEL = re.compile(r"(?<=[a-z0-9])([A-Z])")
_SENSITIVE = ("password", "passwd", "secret", "token", "authorization", "cookie", "credential")
_ID_SUFFIX = ("_id", "_code", "_no", "_key")


def snake(name: str) -> str:
    return _CAMEL.sub(r"_\1", str(name)).lower()


def _data(resp: Any) -> dict:
    if not isinstance(resp, dict) or resp.get("success") is False:
        return {}
    data = resp.get("data")
    return data if isinstance(data, dict) else {}


def _scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool)) and value not in ("", None)


def _flatten(data: dict) -> dict:
    """响应 data 的标量字段:顶层 + 一层嵌套 dict + 列表首元素(表格行)。"""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if _scalar(value):
            out[key] = value
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            for k, v in value[0].items():
                if _scalar(v):
                    out.setdefault(k, v)
        elif isinstance(value, dict):
            for k, v in value.items():
                if _scalar(v):
                    out.setdefault(k, v)
    return out


def build_inputs(workspace) -> dict:
    """读 schema_map + runs 录制,产出与 schema 对得上的观测字段;没有可用素材返回 {}。"""
    from core.fixture_draft import load_observations
    from core.readiness import schema_tables
    base = Path(workspace)
    schema = schema_tables(base / "knowledge_base" / "schema_map")
    if not schema:
        return {}
    owners = {col for cols in schema.values() for col in cols}
    observed: dict[str, dict] = {}
    for obs in load_observations(base / "runs"):
        fields = {}
        for key, value in _flatten(_data(obs["response"])).items():
            col = snake(key)
            if any(s in str(key).lower() for s in _SENSITIVE) or col not in owners:
                continue
            fields.setdefault(col, value)
        if not fields:
            continue
        entry = observed.setdefault(obs["source"].rsplit("/", 1)[-1], {"fields": {}, "sources": []})
        for col, value in fields.items():
            entry["fields"].setdefault(col, value)
        if obs["source"] not in entry["sources"]:
            entry["sources"].append(obs["source"])
    if not observed:
        return {}
    for entry in observed.values():
        entry["sources"].sort()
    return {"schema": schema, "observed": observed}


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def draft_db_oracles(gaps: list[dict], cases: list, material: dict | None) -> dict[str, list[dict]]:
    """{gap_id: [db_row 候选]}。只起草,不改任何判定状态。"""
    from core.readiness import prose_tables
    schema = (material or {}).get("schema") or {}
    observed = (material or {}).get("observed") or {}
    by_id = {case.case_id: case for case in cases}
    out: dict[str, list[dict]] = {}
    for gap in gaps:
        if gap.get("type") != "ORACLE_REVIEW_REQUIRED" or gap.get("layer") != "db":
            continue
        case = by_id.get(gap.get("case_id"))
        if case is None:
            continue
        prose = " ".join([case.title, case.preconditions, case.steps, case.expected])
        tables = prose_tables(prose, schema)
        if not tables:
            continue
        table = tables[0]
        entry = observed.get(case.source_key) or {}
        fields = {col: value for col, value in sorted((entry.get("fields") or {}).items())
                  if col in schema[table]}
        id_cols = [col for col in fields if col == "id" or col.endswith(_ID_SUFFIX)]
        needs_review = []
        if not fields:
            needs_review.append("录制响应里没有与该表列名对齐的字段,先补证据或人工给出断言")
        if not id_cols:
            needs_review.append("没有可做行标识的列(where 需人工给出)")
        out.setdefault(gap["gap_id"], []).append({
            "key": f"db_row_draft:{table}", "strategy": "db_row", "table": table,
            "operator": "row_exists",
            "where": " AND ".join(f"{col} = {_literal(fields[col])}" for col in id_cols[:2]),
            "fields": fields, "observed_from": list(entry.get("sources") or []),
            "needs_review": needs_review})
    return out
