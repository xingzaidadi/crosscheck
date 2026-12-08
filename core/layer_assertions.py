"""API/DB oracle 判定(P0-1)。

编译器把跨层预期写成 typed oracle(``kind`` + ``exec``),这里用浏览器网络
事件或只读 DB 连接器给出 PASSED/FAILED/NEEDS_CONFIG/INCONCLUSIVE。

判定原则——不假通过:
- 有明确预期(method/path/status/字段值/表行)才判 PASS 或 FAIL;
- 预期缺失(``api_observed``、无表名、无状态码)→ NEEDS_CONFIG;
- 没有采集到流量 → INCONCLUSIVE,而不是 PASS;
- ``api_absent`` 只有给出接口范围时才可判"没有发起请求"。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from core.ui_agent.capabilities import extract_scalar

_LAYER_STATUS = ("FAILED", "NEEDS_CONFIG", "INCONCLUSIVE", "PASSED")


def _parse_path(url: str) -> str:
    try:
        return urlsplit(str(url or "")).path.rstrip("/") or "/"
    except ValueError:
        return str(url or "")


def _pattern(path: str) -> re.Pattern[str]:
    """``/a/{id}/b`` -> ``^/a/[^/]+/b/?$``; 查询串与域名不参与匹配。"""
    base = str(path or "").split("?")[0].rstrip("/") or "/"
    parts = re.split(r"(\{[^}/]+\})", base)
    body = "".join("[^/]+" if (part.startswith("{") and part.endswith("}"))
                   else re.escape(part) for part in parts)
    return re.compile("^" + body + "/?$")


def _path_matches(url: str, path: str) -> bool:
    if not path:
        return True
    return bool(_pattern(path).match(_parse_path(url)))


def _method_matches(event: dict, method: str) -> bool:
    return not method or str(event.get("method") or "").upper() == str(method).upper()


def _matches(value: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        return isinstance(value, bool) and value is expected
    if isinstance(expected, (int, float)):
        try:
            return float(value) == float(expected)
        except (TypeError, ValueError):
            return str(value) == str(expected)
    return str(value) == str(expected)


def _deep_match(payload: Any, expected: Any) -> bool:
    if isinstance(payload, dict):
        return any(_deep_match(value, expected) for value in payload.values())
    if isinstance(payload, list):
        return any(_deep_match(value, expected) for value in payload)
    return _matches(payload, expected)


def _subset_match(payload: Any, expected: Any) -> bool:
    """递归子集匹配:dict 只要求列出的键存在且值匹配,list 逐项在载荷中找。"""
    if isinstance(expected, dict):
        if not isinstance(payload, dict):
            return False
        return all(key in payload and _subset_match(payload[key], value)
                   for key, value in expected.items())
    if isinstance(expected, list):
        if not isinstance(payload, list):
            return False
        return all(any(_subset_match(item, candidate) for item in payload)
                   for candidate in expected)
    return _matches(payload, expected)


def _request_bodies(events: list[dict]) -> list[tuple[dict, str]]:
    """收集请求体文本;表单 URL 编码先解码,便于直接搜业务值。"""
    out: list[tuple[dict, str]] = []
    for event in events:
        raw = event.get("request_body")
        if isinstance(raw, (dict, list)):
            raw = json.dumps(raw, ensure_ascii=False)
        payload = event.get("request_body_json")
        if payload is not None:
            raw = f"{raw or ''} {json.dumps(payload, ensure_ascii=False)}"
        if raw:
            out.append((event, unquote(str(raw))))
    return out


def _bodies(events: list[dict]) -> list[tuple[dict, Any]]:
    return [(event, event.get("body")) for event in events
            if isinstance(event.get("body"), (dict, list))]


def _event_id(event: dict) -> str:
    return str(event.get("id") or "")


def _base_row(oracle: dict, kind: str, proof: str) -> dict[str, Any]:
    return {
        "id": str(oracle.get("v2_id") or oracle.get("id") or ""),
        "kind": kind,
        "proof": proof,
        "source": str(oracle.get("source") or ""),
        "expected": oracle.get("expected"),
        "evidence": [],
        "actual": None,
        "message": "",
    }


def _filtered(events: list[dict], *, method: str = "", path: str = "") -> list[dict]:
    return [event for event in events
            if _method_matches(event, method) and _path_matches(event.get("url", ""), path)]


def evaluate_api_oracle(oracle: dict, events: list[dict] | None) -> dict[str, Any]:
    """单条 typed API oracle → 判定行。

    Oracle 取值兼容两种形状:执行计划里的扁平字段(``method``/``path``/``value``)
    和编译器原始 ``{"kind": ..., "exec": {...}}``。
    """
    events = list(events or [])
    shape = dict(oracle.get("exec") or {})
    for key in ("kind", "method", "path", "value", "expect_success", "path_template"):
        if oracle.get(key) is not None and not shape.get(key):
            shape[key] = oracle.get(key)
    kind = str(shape.get("kind") or "api_observed")
    row = _base_row(oracle, kind, "api")
    method = str(shape.get("method") or "")
    path = str(shape.get("path") or shape.get("path_template") or "")
    value = shape.get("value", oracle.get("expected"))

    if kind == "api_request":
        if not method and not path:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": "api_request missing method/path"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        matched = _filtered(events, method=method, path=path)
        row["evidence"] = [_event_id(item) for item in matched]
        if not matched:
            row["actual"] = [item.get("url") for item in events[:20]]
            return {**row, "status": "FAILED",
                    "message": f"no {method or '*'} {path or '*'} request observed"}
        if shape.get("expect_success"):
            ok = [item for item in matched if 200 <= int(item.get("status") or 0) < 300]
            row["actual"] = [item.get("status") for item in matched]
            if not ok:
                return {**row, "status": "FAILED", "message": "request observed but status not 2xx"}
        row["actual"] = [item.get("status") for item in matched]
        return {**row, "status": "PASSED", "message": f"observed {len(matched)} matching request(s)"}

    if kind == "api_status":
        expected_status = value
        if expected_status in (None, ""):
            return {**row, "status": "NEEDS_CONFIG", "message": "api_status missing expected code"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        matched = _filtered(events, method=method, path=path)
        row["evidence"] = [_event_id(item) for item in matched]
        actual = [item.get("status") for item in matched]
        row["actual"] = actual
        if any(str(item) == str(expected_status) for item in actual):
            return {**row, "status": "PASSED", "message": "expected status observed"}
        return {**row, "status": "FAILED", "message": "expected status not observed"}

    if kind == "api_field":
        field_path = str(shape.get("path") or shape.get("field_path") or "")
        if not field_path:
            return {**row, "status": "NEEDS_CONFIG", "message": "api_field missing JSON path"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        candidates = _filtered(events, method=method, path=path)
        found = []
        for event, body in _bodies(candidates):
            actual = extract_scalar(body, field_path)
            if actual is not None:
                found.append((event, actual))
        row["evidence"] = [_event_id(item[0]) for item in found]
        row["actual"] = [item[1] for item in found]
        if not found:
            return {**row, "status": "INCONCLUSIVE",
                    "message": f"field {field_path} not present in captured JSON"}
        if shape.get("present_only") or value in ("*", "", None):
            # 契约类预期只要求字段出现,不给预期值;出现即通过。
            return {**row, "status": "PASSED",
                    "message": f"field {field_path} present ({len(found)} response(s))"}
        if any(_matches(actual, value) for _, actual in found):
            return {**row, "status": "PASSED", "message": "expected field value observed"}
        return {**row, "status": "FAILED", "message": "field value mismatch"}

    if kind in {"api_state", "api_value"}:
        if value is None or value == "":
            return {**row, "status": "NEEDS_CONFIG", "message": f"{kind} missing expected value"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        candidates = _filtered(events, method=method, path=path)
        matched = [(event, body) for event, body in _bodies(candidates) if _deep_match(body, value)]
        row["evidence"] = [_event_id(item[0]) for item in matched]
        parsed = _bodies(candidates)
        if matched:
            return {**row, "status": "PASSED", "message": "expected value observed in JSON body"}
        if parsed:
            row["actual"] = "value not found"
            return {**row, "status": "FAILED", "message": "expected value not found in JSON body"}
        return {**row, "status": "INCONCLUSIVE", "message": "no JSON response body to inspect"}

    if kind == "api_params":
        expected_params = shape.get("expected_params") or shape.get("params") or {}
        if not isinstance(expected_params, dict) or not expected_params:
            return {**row, "status": "NEEDS_CONFIG", "message": "api_params missing expected params"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        candidates = _filtered(events, method=method, path=path) or events
        seen: dict[str, Any] = {}
        for event in candidates:
            seen.update(dict(parse_qsl(urlsplit(str(event.get("url") or "")).query)))
            payload = event.get("request_body_json")
            if isinstance(payload, dict):
                seen.update({str(key): item for key, item in payload.items()})
        row["evidence"] = [_event_id(item) for item in candidates]
        row["actual"] = {key: seen.get(key) for key in expected_params}
        wrong = {key: seen.get(key) for key, expected in expected_params.items()
                 if not _matches(seen.get(key), expected)}
        if wrong:
            return {**row, "status": "FAILED", "message": f"request params mismatch: {wrong}"}
        return {**row, "status": "PASSED", "message": "request params matched"}

    if kind == "api_request_field":
        needle = shape.get("value") if shape.get("value") is not None else oracle.get("expected")
        needle = str(needle or "").strip()
        if not needle:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": "api_request_field missing expected value"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        candidates = _filtered(events, method=method, path=path) if (method or path) else events
        bodies = _request_bodies(candidates)
        row["evidence"] = [_event_id(item[0]) for item in bodies]
        if not bodies:
            return {**row, "status": "INCONCLUSIVE",
                    "message": "no request body captured for the scoped endpoints"}
        hits = [event for event, body in bodies if needle in body]
        if hits:
            return {**row, "status": "PASSED",
                    "message": f"request body contains expected value ({len(hits)} request(s))"}
        row["actual"] = [body[:200] for _, body in bodies[:5]]
        return {**row, "status": "FAILED", "message": "expected value not found in request body"}

    if kind == "api_json":
        expected_json = shape.get("json")
        if expected_json is None:
            expected_json = oracle.get("json") or oracle.get("expected")
        if not isinstance(expected_json, dict) or not expected_json:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": "api_json missing expected JSON subset"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        candidates = _filtered(events, method=method, path=path) if (method or path) else events
        if not candidates:
            row["actual"] = [item.get("url") for item in events[:20]]
            return {**row, "status": "INCONCLUSIVE",
                    "message": f"no {method or '*'} {path or '*'} response captured"}
        bodies = _bodies(candidates)
        if not bodies:
            return {**row, "status": "INCONCLUSIVE",
                    "message": "no JSON response body to inspect"}
        matched = [(event, body) for event, body in bodies
                   if _subset_match(body, expected_json)]
        row["evidence"] = [_event_id(item[0]) for item in matched]
        if matched:
            return {**row, "status": "PASSED",
                    "message": f"expected JSON subset observed ({len(matched)} response(s))"}
        row["actual"] = [body for _, body in bodies[:3]]
        return {**row, "status": "FAILED", "message": "expected JSON subset not found"}

    if kind == "api_absent":
        if not path and not method:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": "api_absent needs an explicit endpoint scope"}
        matched = _filtered(events, method=method, path=path)
        row["evidence"] = [_event_id(item) for item in matched]
        if matched:
            row["actual"] = [item.get("url") for item in matched]
            return {**row, "status": "FAILED", "message": "forbidden request was observed"}
        return {**row, "status": "PASSED", "message": "no matching request observed"}

    return {**row, "status": "NEEDS_CONFIG",
            "message": f"oracle kind {kind!r} has no executable contract"}


def _blocks(row: dict) -> bool:
    """这条跨层结果是否应阻止整体判 PASS。

    - FAILED:明确预期没达成 → 阻止;
    - INCONCLUSIVE:有具体预期但没拿到证据 → 阻止(不能算通过);
    - NEEDS_CONFIG:只有"缺连接器/缺接口范围"类环境缺口才阻止;编译器没给出
      预期值(如 api_observed、缺表名)属于配置项本身不完整,如实报告但不改判 UI。
    """
    status = str(row.get("status") or "")
    if status == "PASSED":
        return False
    if str(row.get("kind") or "") in {"api_observed", "db_observed"}:
        return False
    if status == "NEEDS_CONFIG":
        message = str(row.get("message") or "").lower()
        return "connector" in message or "no xhr" in message
    return status in {"FAILED", "INCONCLUSIVE"}


def _aggregate(layer: str, results: list[dict], **extra: Any) -> dict[str, Any]:
    counts = {"passed": 0, "failed": 0, "needs_config": 0, "inconclusive": 0}
    keys = {"PASSED": "passed", "FAILED": "failed",
            "NEEDS_CONFIG": "needs_config", "INCONCLUSIVE": "inconclusive"}
    for row in results:
        key = keys.get(str(row.get("status")))
        if key:
            counts[key] += 1
    if counts["failed"]:
        status = "FAILED"
    elif counts["needs_config"]:
        status = "NEEDS_CONFIG"
    elif counts["inconclusive"]:
        status = "INCONCLUSIVE"
    elif results:
        status = "PASSED"
    else:
        status = "NEEDS_CONFIG"
    counts["blocking"] = sum(1 for row in results if _blocks(row))
    message = (f"{len(results)} 条 {layer.upper()} 断言：通过 {counts['passed']}，"
               f"失败 {counts['failed']}，配置缺口 {counts['needs_config']}，"
               f"证据不足 {counts['inconclusive']}") if results else "没有可执行的跨层断言"
    return {"layer": layer, "status": status, "counts": counts,
            "blocks": counts["blocking"] > 0,
            "results": results, "message": message, **extra}


def evaluate_api_layer(oracles: list[dict] | None, events: list[dict] | None) -> dict[str, Any]:
    rows = [evaluate_api_oracle(oracle, events)
            for oracle in oracles or [] if isinstance(oracle, dict)]
    return _aggregate("api", rows, events=len(events or []))


def _where_string(where: Any) -> str:
    if isinstance(where, str):
        return where
    if not isinstance(where, dict):
        return ""
    parts = []
    for column, value in where.items():
        if isinstance(value, bool):
            literal = "1" if value else "0"
        elif isinstance(value, (int, float)):
            literal = str(value)
        else:
            literal = "'" + str(value).replace("'", "''") + "'"
        parts.append(f"{column} = {literal}")
    return " AND ".join(parts)


def evaluate_db_oracle(oracle: dict, workspace: str | Path) -> dict[str, Any]:
    from core.ui_agent import connectors

    shape = dict(oracle.get("exec") or {})
    for key in ("kind", "table", "column", "value", "where"):
        if oracle.get(key) is not None and not shape.get(key):
            shape[key] = oracle.get(key)
    kind = str(shape.get("kind") or "db_observed")
    row = _base_row(oracle, kind, "db")
    table = str(shape.get("table") or "")
    if kind == "db_scalar":
        column = str(shape.get("column") or "")
        expected = shape.get("value", oracle.get("expected"))
        if not table or not column or expected in (None, ""):
            return {**row, "status": "NEEDS_CONFIG",
                    "message": "db_scalar missing table/column/value"}
        result = connectors.db_scalar_check(
            workspace, table=table, column=column, expected=expected,
            where=_where_string(shape.get("where")))
        return {**row, **result, "kind": kind, "proof": "db", "id": row["id"],
                "source": row["source"], "expected": expected}
    if kind == "db_row_exists":
        where = shape.get("where") if isinstance(shape.get("where"), dict) else {}
        if not table:
            return {**row, "status": "NEEDS_CONFIG", "message": "db_row_exists missing table"}
        result = connectors.db_row_exists(workspace, table=table, where=where)
        return {**row, **result, "kind": kind, "proof": "db", "id": row["id"],
                "source": row["source"], "expected": "row exists"}
    return {**row, "status": "NEEDS_CONFIG",
            "message": f"oracle kind {kind!r} has no executable contract"}


def evaluate_db_layer(oracles: list[dict] | None, workspace: str | Path) -> dict[str, Any]:
    rows = [evaluate_db_oracle(oracle, workspace)
            for oracle in oracles or [] if isinstance(oracle, dict)]
    return _aggregate("db", rows)
