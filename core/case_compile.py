"""Compile prose cases into the v2 contract with typed unresolved reasons.

Deterministic only: no model calls, no browser. Unparsed expectations are
reported, never guessed into a passing assertion.
"""
from __future__ import annotations

import re

from core.ui_test_intake import _normalize_quotes, build_ui_intent

HTTP = re.compile(r"\b(GET|POST|PUT|DELETE|PATCH)\s+(/[^\s，。；]+)", re.I)
API_HINT = re.compile(r"接口(?:调用|请求|返回)|请求参数|返回数据|响应(?:结构|数据)|状态变为|状态更新为|status\s*=|返回\s*(?:true|false)", re.I)
DB_HINT = re.compile(r"数据库|落库|price_library|price_complete_data|approved_value|row_count|表中")
MANUAL_HINT = re.compile(r"localStorage|浏览器存储|下载|文件名|列宽|滚动|顺序|maxLength|属性|SDK")
LIST_HINT = re.compile(r"^(.{0,30}?)(?:展示|显示)[：:]\s*(.+)$")
INPUT_HINT = re.compile(r"输入|填写|填入|设置|选择")
HAS_VALUE = re.compile(r"为|成\s|：|:")
NAV_HINT = re.compile(r"(进入|访问|打开)\s*([^\s，。；/]+)")
_STEP_NUMBER = re.compile(r"^\s*(?:\d+[.、)]|[-*])\s*")
COMPOUND = re.compile(r"并|然后|以及|并且")

_KIND_MAP = {
    "visibility": ("exists", "ui", "L1"),
    "field_value_equals": ("equals", "ui", "L2"),
    "count": ("equals", "ui", "L1"),
    "page_size": ("equals", "ui", "L1"),
    "pagination_page": ("equals", "ui", "L1"),
    "selected_row_count": ("equals", "ui", "L1"),
    "text_contains": ("contains", "ui", "L2"),
    "text_matches": ("matches", "ui", "L2"),
    "url_contains": ("contains", "ui", "L2"),
    "readonly": ("equals", "ui", "L2"),
    "enabled": ("equals", "ui", "L2"),
    "status_groups": ("exists", "ui", "L1"),
    "filter_controls": ("exists", "ui", "L1"),
}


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
    expected = item.expected
    if item.kind in {"count", "page_size", "pagination_page", "selected_row_count"}:
        try:
            expected = int(str(item.value))
        except ValueError:
            expected = item.expected
    return {"subject": str(subject or "page"), "operator": operator,
            "expected": expected, "proof": proof, "strength": strength,
            "kind": item.kind, "exec": item.to_dict(), "source": source}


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
            oracles.append({"subject": http_match.group(2), "operator": "exists",
                            "expected": True, "proof": "api", "strength": "L3", "source": line})
            issues.append(_issue("ROUTED_API", "该预期属于接口层，已路由到 API", line))
            continue
        if DB_HINT.search(line):
            routed.add(line)
            oracles.append({"subject": line, "operator": "exists", "expected": True,
                            "proof": "db", "strength": "L3", "source": line})
            issues.append(_issue("ROUTED_DB", "该预期属于数据库层，已路由到 DB", line))
            continue
        if API_HINT.search(line):
            routed.add(line)
            oracles.append({"subject": line, "operator": "exists", "expected": True,
                            "proof": "api", "strength": "L3", "source": line})
            issues.append(_issue("ROUTED_API", "该预期属于接口/状态层，已路由到 API", line))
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
        elif line not in routed:
            issues.append(_issue("NOT_OBSERVABLE", "无法转成可判定的页面断言", line))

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
