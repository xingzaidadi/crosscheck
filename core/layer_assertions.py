"""API/DB oracle 判定(P0-1)。

编译器把跨层预期写成 typed oracle(``kind`` + ``exec``),这里用浏览器网络
事件或只读 DB 连接器给出 PASSED/FAILED/NEEDS_CONFIG/INCONCLUSIVE。

判定原则——不假通过:
- 有明确预期(method/path/status/字段值/表行)才判 PASS 或 FAIL;
- 预期缺失(``api_observed``、无表名、无状态码)→ NEEDS_CONFIG;
- 没有采集到流量 → INCONCLUSIVE,而不是 PASS;
- ``api_absent`` 只有给出接口范围时才可判"没有发起请求"。
- ``api_params`` 默认 ``combine=single``:必须有一个请求同时带齐全部预期参数,
  跨请求拼凑不算通过;``scope`` 限定只查 query(url) 或请求体(body),
  ``event`` 可固定 first/last/single。指定接口范围但没抓到请求直接 FAILED。
- ``api_field`` 默认 ``match=any``;``match=all`` 要求所有携带该字段的响应都等于
  预期值,``min_count`` 要求携带该字段的响应至少有 N 份。
"""
from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from core.ui_agent.capabilities import extract_scalar

_LAYER_STATUS = ("FAILED", "NEEDS_CONFIG", "INCONCLUSIVE", "PASSED")


def _path_params(url: str, template: str) -> dict[str, str]:
    """按路径模板 ``/a/{id}/b`` 从请求 URL 路径里取出占位符实参(用于 request_match)。"""
    template = str(template or "")
    if "{" not in template:
        return {}
    base = template.split("?")[0].rstrip("/")
    if not base.startswith("/"):
        base = "/" + base.lstrip("/")
    body = ""
    for part in re.split(r"(\{[^}/]+\})", base):
        if part.startswith("{") and part.endswith("}"):
            name = part[1:-1].strip()
            body += (f"(?P<{name}>[^/]+)" if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                     else "[^/]+")
        else:
            body += re.escape(part)
    try:
        match = re.match("^" + body + "/?$", _parse_path(url))
    except re.error:
        return {}
    return match.groupdict() if match else {}


def _request_matches(event: dict, spec: Any, path_template: str = "") -> bool:
    """请求参数过滤:query / JSON 请求体 / 路径占位符里同名字段命中预期(数字串按数值比)。"""
    if not isinstance(spec, dict) or not spec:
        return True
    query: dict[str, Any] = {}
    with contextlib.suppress(ValueError):
        query = dict(parse_qsl(urlsplit(str(event.get("url") or "")).query, keep_blank_values=True))
    body = event.get("request_body_json")
    body = body if isinstance(body, dict) else {}
    path_params = _path_params(str(event.get("url") or ""), path_template)
    for key, expected in spec.items():
        if key in body and _matches(body[key], expected):
            continue
        if key in query and _matches(query[key], expected):
            continue
        if key in path_params and _matches(path_params[key], expected):
            continue
        return False
    return True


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
    actual = _parse_path(url)
    if str(path).startswith("/"):
        return bool(_pattern(path).match(actual))
    # 用例常只写端点尾段(如 POST orders/{id}/submit):按后缀匹配,
    # 仍要求整段对齐(前有 / 或串首),不能用裸子串。
    body = _pattern("/" + str(path).lstrip("/")).pattern
    return bool(re.match("^(?:.*/)?" + body[1:], actual))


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
    # 执行计划里的 oracle 是扁平形状(编译期 exec 已展开),这里把判定所需键全部回填;
    # 漏掉 field_path/expected_params 会让 api_field/api_params 在执行期判成 NEEDS_CONFIG。
    for key in ("kind", "method", "path", "path_template", "field_path", "value",
                "expect_success", "expected_params", "params", "present_only",
                "scope", "event", "combine", "match", "min_count", "request_match"):
        if oracle.get(key) is not None and not shape.get(key):
            shape[key] = oracle.get(key)
    kind = str(shape.get("kind") or "api_observed")
    row = _base_row(oracle, kind, "api")
    method = str(shape.get("method") or "")
    path = str(shape.get("path") or shape.get("path_template") or "")
    value = shape.get("value", oracle.get("expected"))
    request_match = shape.get("request_match")
    match_all = str(shape.get("match") or "").lower() == "all"

    if kind == "api_request":
        if not method and not path:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": "api_request missing method/path"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        matched = _filtered(events, method=method, path=path)
        if request_match:
            matched = [item for item in matched
                       if _request_matches(item, request_match, path)]
        row["evidence"] = [_event_id(item) for item in matched]
        if not matched:
            row["actual"] = [item.get("url") for item in events[:20]]
            return {**row, "status": "FAILED",
                    "message": f"no {method or '*'} {path or '*'} request observed"}
        if shape.get("expect_success"):
            row["actual"] = [item.get("status") for item in matched]
            if match_all:
                bad = [item.get("status") for item in matched
                       if not 200 <= int(item.get("status") or 0) < 300]
                if bad:
                    row["actual"] = bad
                    return {**row, "status": "FAILED",
                            "message": f"request observed but status not 2xx on {len(bad)} "
                                       f"of {len(matched)} matching request(s)"}
            else:
                ok = [item for item in matched if 200 <= int(item.get("status") or 0) < 300]
                if not ok:
                    return {**row, "status": "FAILED",
                            "message": "request observed but status not 2xx"}
        row["actual"] = [item.get("status") for item in matched]
        return {**row, "status": "PASSED", "message": f"observed {len(matched)} matching request(s)"}

    if kind == "api_status":
        expected_status = value
        if expected_status in (None, ""):
            return {**row, "status": "NEEDS_CONFIG", "message": "api_status missing expected code"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        matched = _filtered(events, method=method, path=path)
        if request_match:
            matched = [item for item in matched
                       if _request_matches(item, request_match, path)]
        row["evidence"] = [_event_id(item) for item in matched]
        actual = [item.get("status") for item in matched]
        row["actual"] = actual
        if match_all:
            if matched and all(str(item) == str(expected_status) for item in actual):
                return {**row, "status": "PASSED",
                        "message": "expected status observed on all matching requests"}
            return {**row, "status": "FAILED",
                    "message": "expected status not observed on all matching requests"
                    if matched else "no matching request observed"}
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
        match_mode = str(shape.get("match") or "any").lower()
        if match_mode not in {"any", "all"}:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": f"api_field match must be any/all, got {match_mode!r}"}
        try:
            min_count = int(shape.get("min_count") or 0)
        except (TypeError, ValueError):
            return {**row, "status": "NEEDS_CONFIG",
                    "message": f"api_field min_count not an integer: {shape.get('min_count')!r}"}
        if min_count and len(found) < min_count:
            # 预期"多份响应都带该字段"却没见够:这是业务预期未达成,不是证据不足。
            return {**row, "status": "FAILED",
                    "message": f"field {field_path} found in {len(found)} response(s), "
                               f"expected at least {min_count}"}
        if shape.get("present_only") or value in ("*", "", None):
            # 契约类预期只要求字段出现,不给预期值;出现即通过。
            return {**row, "status": "PASSED",
                    "message": f"field {field_path} present ({len(found)} response(s))"}
        if match_mode == "all":
            bad = [actual for _, actual in found if not _matches(actual, value)]
            if bad:
                row["actual"] = bad
                return {**row, "status": "FAILED",
                        "message": f"field value mismatch in {len(bad)} of {len(found)} response(s)"}
            return {**row, "status": "PASSED",
                    "message": f"field value matched in all {len(found)} response(s)"}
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
        scope = str(shape.get("scope") or "any").lower()
        if scope not in {"url", "body", "any"}:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": f"api_params scope must be url/body/any, got {scope!r}"}
        combine = str(shape.get("combine") or "single").lower()
        if combine not in {"single", "all"}:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": f"api_params combine must be single/all, got {combine!r}"}
        event_pick = str(shape.get("event") or "").lower()
        if event_pick not in {"", "first", "last", "single"}:
            return {**row, "status": "NEEDS_CONFIG",
                    "message": f"api_params event must be first/last/single, got {event_pick!r}"}
        if not events:
            return {**row, "status": "INCONCLUSIVE", "message": "no XHR/fetch traffic captured"}
        # 指定了接口范围就必须在该范围里找到请求;不能再退到"全部流量"里凑参数。
        if method or path:
            candidates = _filtered(events, method=method, path=path)
        else:
            candidates = list(events)
        row["actual"] = None
        if not candidates:
            row["actual"] = [item.get("url") for item in events[:20]]
            return {**row, "status": "FAILED",
                    "message": f"no {method or '*'} {path or '*'} request observed"}
        if event_pick == "first":
            candidates = candidates[:1]
        elif event_pick == "last":
            candidates = candidates[-1:]
        elif event_pick == "single" and len(candidates) != 1:
            return {**row, "status": "INCONCLUSIVE",
                    "message": f"expected exactly one matching request, got {len(candidates)}"}
        row["evidence"] = [_event_id(item) for item in candidates]

        def seen_of(event: dict) -> dict[str, Any]:
            seen: dict[str, Any] = {}
            if scope in {"any", "url"}:
                seen.update(dict(parse_qsl(urlsplit(str(event.get("url") or "")).query)))
            payload = event.get("request_body_json")
            if scope in {"any", "body"} and isinstance(payload, dict):
                seen.update({str(key): item for key, item in payload.items()})
            return seen

        def wrong_of(seen: dict[str, Any]) -> dict[str, Any]:
            return {key: seen.get(key) for key, expected in expected_params.items()
                    if not _matches(seen.get(key), expected)}

        if combine == "all":
            # 所有匹配请求都必须带齐预期参数(多请求一致性),任一缺参即 FAILED。
            per_event = {(_event_id(item) or str(item.get("url") or "")): wrong_of(seen_of(item))
                         for item in candidates}
            row["actual"] = {key: [seen_of(item).get(key) for item in candidates]
                             for key in expected_params}
            problems = {key: value for key, value in per_event.items() if value}
            if problems:
                return {**row, "status": "FAILED",
                        "message": f"request params mismatch in {len(problems)} request(s): {problems}"}
            return {**row, "status": "PASSED",
                    "message": f"all {len(candidates)} matching request(s) carried expected params"}
        # single(默认):至少有一个请求同时带齐全部预期参数;跨请求拼凑不算通过。
        for item in candidates:
            seen = seen_of(item)
            if not wrong_of(seen):
                row["actual"] = {key: seen.get(key) for key in expected_params}
                return {**row, "status": "PASSED",
                        "message": "request params matched on one request"}
        merged: dict[str, Any] = {}
        for item in candidates:
            merged.update(seen_of(item))
        row["actual"] = {key: merged.get(key) for key in expected_params}
        return {**row, "status": "FAILED",
                "message": f"no single request carried all expected params: {wrong_of(merged)}"}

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


def evaluate_db_oracle(oracle: dict, workspace: str | Path, db_name: str = "") -> dict[str, Any]:
    from core.ui_agent import connectors

    shape = dict(oracle.get("exec") or {})
    for key in ("kind", "table", "column", "value", "where", "db"):
        if oracle.get(key) is not None and not shape.get(key):
            shape[key] = oracle.get(key)
    kind = str(shape.get("kind") or "db_observed")
    row = _base_row(oracle, kind, "db")
    table = str(shape.get("table") or "")
    # 单条 oracle 可指定库名;未指定时沿用 profile 的只读库。
    chosen_db = str(shape.get("db") or db_name or "")
    if kind == "db_scalar":
        column = str(shape.get("column") or "")
        expected = shape.get("value", oracle.get("expected"))
        if not table or not column or expected in (None, ""):
            return {**row, "status": "NEEDS_CONFIG",
                    "message": "db_scalar missing table/column/value"}
        result = connectors.db_scalar_check(
            workspace, table=table, column=column, expected=expected,
            where=_where_string(shape.get("where")), db_name=chosen_db)
        return {**row, **result, "kind": kind, "proof": "db", "id": row["id"],
                "source": row["source"], "expected": expected}
    if kind == "db_row_exists":
        where = shape.get("where") if isinstance(shape.get("where"), dict) else {}
        if not table:
            return {**row, "status": "NEEDS_CONFIG", "message": "db_row_exists missing table"}
        result = connectors.db_row_exists(workspace, table=table, where=where,
                                          db_name=chosen_db)
        return {**row, **result, "kind": kind, "proof": "db", "id": row["id"],
                "source": row["source"], "expected": "row exists"}
    return {**row, "status": "NEEDS_CONFIG",
            "message": f"oracle kind {kind!r} has no executable contract"}


def evaluate_db_layer(oracles: list[dict] | None, workspace: str | Path,
                      db_name: str = "") -> dict[str, Any]:
    rows = [evaluate_db_oracle(oracle, workspace, db_name=db_name)
            for oracle in oracles or [] if isinstance(oracle, dict)]
    return _aggregate("db", rows)
