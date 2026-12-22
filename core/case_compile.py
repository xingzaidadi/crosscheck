"""Compile prose cases into the v2 contract with typed unresolved reasons.

Deterministic only: no model calls, no browser. Unparsed expectations are
reported, never guessed into a passing assertion.
"""
from __future__ import annotations

import re

from core.file_expectations import file_oracles, unparsed_file_expectations
from core.oracle_kinds import HTTP_RE as HTTP, KIND_MAP as _KIND_MAP
from core.ui_test_intake import _normalize_quotes, build_ui_intent

API_HINT = re.compile(
    r"接口(?:调用|请求|返回)|请求参数|返回数据|响应(?:结构|数据)|状态变为|状态更新为|status\s*="
    r"|返回\s*(?:true|false|\{|[A-Za-z][A-Za-z0-9_]*\s*结构|字段)|必含字段", re.I)
DB_HINT = re.compile(r"数据库|落库|price_library|price_complete_data|approved_value|row_count|表中")
MANUAL_HINT = re.compile(r"localStorage|浏览器存储|下载|文件名|列宽|滚动|顺序|maxLength|属性|SDK")
LIST_HINT = re.compile(r"^(.{0,30}?)(?:展示|显示)[：:]\s*(.+)$")
INPUT_HINT = re.compile(r"输入|填写|填入|设置|选择")
HAS_VALUE = re.compile(r"为|成\s|：|:")
NAV_HINT = re.compile(r"(进入|访问|打开)\s*([^\s，。；/]+)")
_STEP_NUMBER = re.compile(r"^\s*(?:\d+[.、)]|[-*])\s*")
COMPOUND = re.compile(r"并|然后|以及|并且")
# 字面量保真:步骤原文里的业务标识(订单号/需求单号)与引号值必须出现在编译产物里。
# 旧正则先按动词切词,会把「点击订单 ORD-1003」编成「点击：订单」,标识静默丢失,
# 执行时点到别处却仍然报了结论。丢失即阻断,不能靠猜。
LITERAL_ID = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]{2,}[-_]?\d{3,}(?![A-Za-z0-9_])")
LITERAL_QUOTED = re.compile(r"[“「\"《]([^”」\"》\n]{2,40})[”」\"》]")
DISPLAY_HINT = re.compile(r"显示|展示|可见|出现|存在")

# ── 跨层 typed 提取(P0-1) ────────────────────────────────────────────
STATUS_CODE = re.compile(r"(?:状态码|响应码|返回码|status)\s*(?:为|是|等于|=)?\s*(\d{3})", re.I)
STATE_CHANGE = re.compile(r"状态(?:变为|更新为|切换为|改为)\s*[‘’“\"]?([A-Za-z0-9_-]+)")
BOOL_RETURN = re.compile(r"返回\s*(true|false)", re.I)
NO_CALL = re.compile(r"(?:不发起|无|没有).{0,8}(?:接口|API).{0,4}(?:请求|调用)"
                     r"|(?:接口|API).{0,6}(?:不应|不需要|不得).{0,4}(?:调用|请求)", re.I)
PARAM_CORRECT = re.compile(r"请求参数(?:正确|一致|符合|校验)|参数正确", re.I)
SUCCESS_HINT = re.compile(r"调用成功|请求成功|接口成功|成功返回|返回成功")
TABLE_NAMED = re.compile(r"([a-z][a-z0-9_]*)\s*表|表\s*([a-z][a-z0-9_]*)")
DB_SCALAR = re.compile(
    r"(?:数据库|数据表|表)\s*([a-z][a-z0-9_]*)\s*(?:的|中)?\s*(?:字段|列)?\s*"
    r"([a-z][a-z0-9_]*)\s*(?:为|是|等于|=)\s*[‘’“\"]?([^，。；;‘’”\"\s]+)")
ASSIGN = re.compile(r"\b([a-z][a-z0-9_]*)\s*=\s*([A-Za-z0-9_.\-]+)")
SNAKE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
# 「必含字段：a/b/c」「返回 {a, b}」这类契约只声明字段存在,不含预期值。
FIELD_LIST = re.compile(r"(?:必含字段|返回字段|响应字段)\s*[：:]\s*(.+)")
BRACE_FIELDS = re.compile(r"返回\s*[（(]?\s*\{([^{}]+)\}")
FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")

# kind→(operator, proof, strength) 表统一放在 core.oracle_kinds;这里保留 _KIND_MAP
# 别名兼容旧调用方(llm_compile / oracle_drafting 等)。
def normalize_quotes(text: str) -> str:
    return _normalize_quotes(text)


def _lines(value: str) -> list[str]:
    return [_STEP_NUMBER.sub("", line).strip()
            for line in str(value or "").splitlines() if _STEP_NUMBER.sub("", line).strip()]


def _issue(code: str, message: str, line: str = "") -> dict:
    return {"code": code, "message": message, "line": line}


def _step_from_action(action: dict) -> dict | None:
    kind = action.get("action")
    if kind == "click":
        return {"action": "click", "target": action.get("text", "")}
    if kind == "text":
        # 计划里显式标注 query/filter 的输入(搜索框、筛选条件)编译成 filter 步骤,
        # 只读执行时不会被误判成"改表单"的写动作。
        if str(action.get("purpose") or "").lower() in {"query", "filter"}:
            return {"action": "filter", "target": action.get("label", ""),
                    "value": action.get("value", "")}
        return {"action": "fill", "target": action.get("label", ""), "value": action.get("value", "")}
    if kind in {"select", "date"}:
        return {"action": kind, "target": action.get("label", ""), "value": action.get("value", "")}
    if kind == "press":
        return {"action": "press", "value": action.get("key", "")}
    if kind in {"check", "uncheck", "hover"}:
        return {"action": kind, "target": action.get("label") or action.get("text", "")}
    if kind == "switch_tabs":
        return {"action": "switch_tabs", "targets": action.get("labels") or []}
    if kind == "go_to_page":
        return {"action": "go_to_page", "value": action.get("page")}
    if kind == "select_first_row":
        return {"action": "select_first_row"}
    if kind == "open_first_record":
        return {"action": "open_first_record", "target": action.get("column", "")}
    if kind == "prepare_filter":
        return {"action": "prepare_filter"}
    if kind == "frame_click":
        return {"action": "frame_click", "target": action.get("frame", "")}
    return None


def _oracle_from(item, source: str) -> dict | None:
    operator, proof, strength = _KIND_MAP.get(item.kind, (None, None, None))
    if operator is None:
        return None
    subject = "page" if item.kind in {"readonly", "pagination_page", "page_size",
                                      "selected_row_count", "status_groups", "filter_controls"} else item.value
    if item.kind == "list_total":
        subject = "分页总数"
    expected = item.expected
    if item.kind in {"count", "list_total", "page_size", "pagination_page", "selected_row_count"}:
        try:
            expected = int(str(item.value))
        except ValueError:
            expected = item.expected
    return {"subject": str(subject or "page"), "operator": operator,
            "expected": expected, "proof": proof, "strength": strength,
            "kind": item.kind, "exec": item.to_dict(), "source": source}


def _layer_oracle(*, kind: str, exec_shape: dict, source: str, subject: str,
                  expected=True, operator: str = "exists", strength: str = "L3") -> dict:
    """一条 typed 跨层 oracle。``exec`` 是执行侧唯一事实来源。"""
    return {"subject": str(subject), "operator": operator, "expected": expected,
            "proof": "api" if kind.startswith("api_") else "db",
            "strength": strength, "kind": kind, "exec": dict(exec_shape), "source": source}


def _contract_fields(line: str) -> list[str]:
    """「必含字段：a/b/c」「返回 {a, b}」→ 字段名列表(去重、保持顺序)。"""
    chunks = [match.group(1) for match in FIELD_LIST.finditer(line)]
    chunks.extend(match.group(1) for match in BRACE_FIELDS.finditer(line))
    fields: list[str] = []
    for chunk in chunks:
        for part in re.split(r"[/、,，\s]+", chunk):
            part = part.strip().strip("{}（）()[]")
            if FIELD_NAME.match(part):
                fields.append(part)
    return list(dict.fromkeys(fields))


def _literals(text: str) -> list[str]:
    """抽取原文里不能丢的具体值:业务标识 + 引号包裹的值。"""
    tokens = [match.group(0) for match in LITERAL_ID.finditer(str(text or ""))]
    tokens.extend(match.group(1).strip() for match in LITERAL_QUOTED.finditer(str(text or "")))
    return list(dict.fromkeys(token for token in tokens if token))


def _executable_text(payload, *, drop: tuple[str, ...] = ("source", "line", "id")) -> str:
    """只收集**会被执行**的字段:target/value/expected/subject/exec 等。

    原文 ``source``/``line`` 只是溯源文本,把标识留在溯源里不算"编译进断言"——
    否则「点击订单 ORD-1003」编成 ``click: 订单`` 却因为 source 里带着 ORD-1003
    而被漏报。
    """
    if isinstance(payload, dict):
        return " ".join(_executable_text(value)
                        for key, value in payload.items() if key not in drop)
    if isinstance(payload, list):
        return " ".join(_executable_text(item) for item in payload)
    return str(payload if payload is not None else "")


def _lost_literal_issues(steps_text: str, expected_text: str,
                         steps: list[dict], oracles: list[dict]) -> list[dict]:
    """步骤/预期里写死的标识必须进入某条可执行步骤或断言,否则报 LOST_LITERAL。

    典型反例:步骤「点击订单 ORD-1003」被切成 ``click target=订单``,标识消失且
    旧编译不报任何 issue,执行时点到别处也可能给出结论。
    """
    harvested = _executable_text({"steps": steps, "oracles": oracles}).lower()
    issues: list[dict] = []
    for origin, text in (("步骤", steps_text), ("预期", expected_text)):
        for line in _lines(text):
            for token in _literals(line):
                if token.lower() not in harvested:
                    issues.append(_issue(
                        "LOST_LITERAL",
                        f"{origin}里的具体标识「{token}」没有进入可执行步骤或断言", line))
    return issues


def _display_oracle_for_line(line: str) -> list[dict]:
    """「列表显示 ORD-1002」→ 针对该标识的可见性断言(弱证据,不单独判绿)。

    旧编译对这类行直接报 NOT_OBSERVABLE 并丢掉标识,等于把一条真实预期清零;
    现在保留断言,由门禁口径决定它只能作辅助证据。
    """
    if not DISPLAY_HINT.search(line):
        return []
    oracles: list[dict] = []
    for token in _literals(line)[:5]:
        oracles.append({
            "subject": token, "operator": "contains", "expected": True,
            "proof": "ui", "strength": "L1", "kind": "visibility",
            "exec": {"kind": "visibility", "value": token, "expected": True,
                     "source": line, "fields": []},
            "source": line,
        })
    return oracles


def _api_oracles_for_line(line: str, http_match) -> list[dict]:
    """把一行接口预期拆成可判定的 typed oracle。

    一行里可能同时有「调用这个接口」「状态变为 X」「返回 true」,拆开各自判定;
    一个具体预期都提不出来时保留 ``api_observed`` 并显式标 NEEDS_CONFIG。
    """
    method = str(http_match.group(1)).upper() if http_match else ""
    path = str(http_match.group(2)) if http_match else ""
    oracles: list[dict] = []
    if method and path:
        shape: dict = {"kind": "api_request", "method": method, "path": path}
        if SUCCESS_HINT.search(line):
            shape["expect_success"] = True
        if PARAM_CORRECT.search(line):
            # 路径/方法可判;"参数正确"没有给出预期值,不能假装校验过。
            shape["unverified"] = ["request_params"]
        oracles.append(_layer_oracle(kind="api_request", exec_shape=shape,
                                     source=line, subject=path))
    status = STATUS_CODE.search(line)
    if status:
        oracles.append(_layer_oracle(kind="api_status",
                                     exec_shape={"kind": "api_status", "value": status.group(1)},
                                     source=line, subject="状态码", expected=status.group(1)))
    state = STATE_CHANGE.search(line)
    if state:
        value = state.group(1).strip("，。；,;")
        oracles.append(_layer_oracle(kind="api_state",
                                     exec_shape={"kind": "api_state", "value": value},
                                     source=line, subject="状态", expected=value))
    bool_match = BOOL_RETURN.search(line)
    if bool_match:
        value = bool_match.group(1).lower() == "true"
        oracles.append(_layer_oracle(kind="api_value",
                                     exec_shape={"kind": "api_value", "value": value},
                                     source=line, subject="返回值", expected=value))
    for name in _contract_fields(line)[:12]:
        # 契约只声明字段存在;present_only 判定"出现即可",不猜值。
        oracles.append(_layer_oracle(
            kind="api_field",
            exec_shape={"kind": "api_field", "field_path": name, "present_only": True},
            source=line, subject=name, expected="*", strength="L2"))
    if not oracles:
        if NO_CALL.search(line):
            oracles.append(_layer_oracle(kind="api_absent",
                                         exec_shape={"kind": "api_absent", "path": ""},
                                         source=line, subject="接口请求", expected="absent"))
        else:
            oracles.append(_layer_oracle(kind="api_observed",
                                         exec_shape={"kind": "api_observed", "value": "response"},
                                         source=line, subject="接口响应", expected=True))
    for oracle in oracles:
        oracle["exec"].setdefault("method", method)
        if str(oracle["exec"].get("kind") or "") == "api_field":
            # api_field 的 path 是 JSON 字段路径,接口范围只能声明为 path_template。
            oracle["exec"].setdefault("path_template", path)
        else:
            oracle["exec"].setdefault("path", path)
    return oracles


def _db_oracles_for_line(line: str) -> list[dict]:
    """提取「表 + 等值条件」;没提取到表名时保留 db_observed 并标 NEEDS_CONFIG。"""
    scalar = DB_SCALAR.search(line)
    if scalar:
        table, column, value = (item.strip() for item in scalar.groups())
        return [_layer_oracle(kind="db_scalar",
                              exec_shape={"kind": "db_scalar", "table": table,
                                          "column": column, "value": value},
                              source=line, subject=table, expected=value)]
    conditions: dict[str, str] = {}
    for column, value in ASSIGN.findall(line):
        conditions[column] = value.strip().strip("'\"“”")
    named = [first or second for first, second in TABLE_NAMED.findall(line)]
    tables = list(dict.fromkeys([item for item in named if item]))
    if not tables:
        tables = [name for name in dict.fromkeys(SNAKE.findall(line))
                  if name not in conditions]
    if not tables:
        return [_layer_oracle(kind="db_observed", exec_shape={"kind": "db_observed"},
                              source=line, subject="数据库", expected=True)]
    rows: list[dict] = []
    for index, table in enumerate(tables[:3]):
        # 一行写多张表时,等值条件只归属最先出现的表。
        where = dict(conditions) if index == 0 else {}
        rows.append(_layer_oracle(kind="db_row_exists",
                                  exec_shape={"kind": "db_row_exists", "table": table,
                                              "where": where},
                                  source=line, subject=table, expected="row exists"))
    return rows


def _needs_config_issues(oracles: list[dict]) -> list[dict]:
    """把「能执行但预期不完整」的部分显式报出来,而不是静默按通过处理。"""
    issues: list[dict] = []
    for oracle in oracles:
        shape = oracle.get("exec") or {}
        kind = shape.get("kind")
        if kind == "api_observed":
            issues.append(_issue("NEEDS_CONFIG",
                                 "接口预期没有给出状态码/字段/接口路径,暂按观测记录", oracle["source"]))
        elif kind == "api_absent" and not shape.get("path") and not shape.get("method"):
            issues.append(_issue("NEEDS_CONFIG",
                                 "声明了不应发起接口请求,但未给出接口范围", oracle["source"]))
        elif kind == "api_request" and shape.get("unverified"):
            issues.append(_issue("NEEDS_CONFIG",
                                 "接口路径/方法可判定,但请求参数缺少预期值", oracle["source"]))
        elif kind == "db_observed":
            issues.append(_issue("NEEDS_CONFIG",
                                 "数据库预期没有提取到表名,暂按观测记录", oracle["source"]))
    return issues


def typed_layer_oracles(source: str, proof: str) -> list[dict]:
    """按来源原文重新提取 typed oracle(供旧编译产物回填)。

    已存在的编译 YAML 没有 ``exec``;执行前用同一套提取器补齐,避免重编译,
    也避免再次静默丢弃。
    """
    text = str(source or "")
    if proof == "api":
        return _api_oracles_for_line(text, HTTP.search(text))
    if proof == "db":
        return _db_oracles_for_line(text)
    return []


def _v2_file_oracle(row: dict, source: str) -> dict:
    """文件断言(plan 形状)→ v2 oracle;``exec`` 是执行侧唯一事实来源。"""
    exec_shape = {"kind": "download_file", "check": str(row.get("check") or ""),
                  "expected": row.get("expected")}
    if row.get("row"):
        exec_shape["row"] = row["row"]
    return {"subject": str(row.get("value") or "导出文件"),
            "operator": str(row.get("check") or ""), "expected": row.get("expected"),
            "proof": "ui", "strength": "L1", "kind": "download_file",
            "exec": exec_shape, "source": source}


def compile_case(raw, base_url: str) -> tuple[dict, list[dict]]:
    steps_text = normalize_quotes(getattr(raw, "steps_text", "") or "")
    expected_text = normalize_quotes(getattr(raw, "expected_text", "") or "")
    intent = build_ui_intent(raw, base_url)
    issues: list[dict] = []

    steps: list[dict] = [{"action": "page", "target": intent.page_url}]
    for action in intent.actions:
        step = _step_from_action(action)
        if step:
            steps.append(step)

    filled = set(getattr(intent, "filled_inputs", []) or [])
    for line in _lines(steps_text):
        if INPUT_HINT.search(line) and not HAS_VALUE.search(line) and line not in filled:
            issues.append(_issue("NEEDS_VALUE", "输入/选择没有给具体值", line))
        if len(COMPOUND.findall(line)) >= 1 and len(line) > 24:
            issues.append(_issue("COMPOUND_STEP", "一行里有多个动作，建议拆行", line))
    if NAV_HINT.search(steps_text) and "http" not in intent.page_url and "/" not in steps_text:
        issues.append(_issue("NAVIGATION_UNRESOLVED", "进入/访问没有给出页面地址", steps_text))

    ui_by_source: dict[str, list] = {}
    for item in intent.oracles:
        ui_by_source.setdefault(str(item.source or ""), []).append(item)

    routed: set[str] = set()
    oracles: list[dict] = []
    for line in _lines(expected_text):
        http_match = HTTP.search(line)
        if http_match:
            routed.add(line)
            typed = _api_oracles_for_line(line, http_match)
            oracles.extend(typed)
            issues.append(_issue("ROUTED_API", "该预期属于接口层，已路由到 API", line))
            issues.extend(_needs_config_issues(typed))
            continue
        if DB_HINT.search(line):
            routed.add(line)
            typed = _db_oracles_for_line(line)
            oracles.extend(typed)
            issues.append(_issue("ROUTED_DB", "该预期属于数据库层，已路由到 DB", line))
            issues.extend(_needs_config_issues(typed))
            continue
        if API_HINT.search(line):
            routed.add(line)
            typed = _api_oracles_for_line(line, None)
            oracles.extend(typed)
            issues.append(_issue("ROUTED_API", "该预期属于接口/状态层，已路由到 API", line))
            issues.extend(_needs_config_issues(typed))
            continue
        file_rows = file_oracles(line)
        if file_rows:
            routed.add(line)
            oracles.extend(_v2_file_oracle(row, line) for row in file_rows)
            for missing in unparsed_file_expectations(line, file_rows):
                issues.append(_issue(
                    "NEEDS_CONFIG", f"导出文件{missing}缺少具体预期值，暂不作门禁", line))
            continue
        if MANUAL_HINT.search(line):
            routed.add(line)
            oracles.append({"subject": line, "operator": "exists", "expected": True,
                            "proof": "manual", "strength": "L1", "source": line})
            issues.append(_issue("NEEDS_CAPABILITY", "当前没有对应的观察能力，先转人工", line))
            continue
        list_match = LIST_HINT.match(line)
        if list_match and ("/" in list_match.group(2) or "、" in list_match.group(2)):
            parts = [part.strip() for part in re.split(r"[/、]", list_match.group(2)) if part.strip()]
            if parts:
                oracles.extend({"subject": part, "operator": "contains", "expected": True,
                                "proof": "ui", "strength": "L1",
                                "kind": "text_contains",
                                "exec": {"kind": "text_contains", "value": part,
                                         "expected": True, "source": line, "fields": []},
                                "source": line}
                               for part in parts)
                issues.append(_issue("WEAK_SCOPE", "清单式预期按页面文字包含判断，未限定行/列", line))
                continue
        mapped = [_oracle_from(item, line) for item in ui_by_source.get(line, [])]
        mapped = [item for item in mapped if item]
        if mapped:
            oracles.extend(mapped)
            continue
        observed = _display_oracle_for_line(line)
        if observed:
            oracles.extend(observed)
            issues.append(_issue("WEAK_SCOPE", "只按页面文字可见判断，未限定行/列", line))
            continue
        if line not in routed:
            issues.append(_issue("NOT_OBSERVABLE", "无法转成可判定的页面断言", line))

    # 做完断言再核对字面量:标识可能落在断言里(如 visibility),步骤里丢了才算真丢失。
    issues.extend(_lost_literal_issues(steps_text, expected_text, steps, oracles))

    for index, oracle in enumerate(oracles, 1):
        oracle["id"] = f"A-{index:03d}"

    if intent.write_risk:
        issues.append(_issue("WRITE_CASE", "步骤含写操作，需显式授权与清理范围", steps_text))

    risk = "write" if intent.write_risk else "read_only"
    case = {
        "schema_version": 2,
        "case_id": str(raw.case_id),
        "title": str(raw.name),
        "priority": str(getattr(raw, "level", "") or ""),
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {
            "target_object": str(getattr(raw, "module", "") or raw.name),
            "target_action": next((s["action"] for s in steps if s["action"] != "page"), "verify"),
            "scenario": risk,
            "under_test": str(raw.case_id),
        },
        "preconditions": _lines(getattr(raw, "preconditions", "") or ""),
        "action": {"capability": "ui_run", "inputs": {"url": intent.page_url}},
        "steps": steps,
        "oracles": oracles,
        "wait": {},
        "open_questions": [issue["message"] for issue in issues],
        "issues": issues,
        "risk": risk,
        "write_risk": bool(intent.write_risk),
        "source": {"steps": steps_text, "expected": expected_text,
                   "module": str(getattr(raw, "module", "") or "")},
    }
    return case, issues
