"""
对抗/边界用例生成(optimization 3):从库约束(db_intel.table_constraints)与
contract_ingest 契约(必填/枚举/类型/状态机)自动派生"非法输入",预期被拒。
负向/边界用例不用人写;顺带能抓出"后端没按约束校验"的 bug(如约束在库却不拦)。

从约束派生的非法值(business-agnostic):
  required(NOT NULL 无默认非自增)→ 留空
  enum                          → 给一个不在枚举里的值
  数字类型(int/decimal/…)      → 给非数字
从契约(Contract.to_dict())派生:
  必填(required) → 留空;枚举(field.enum 或规则 Enum/In)→ 非法枚举;数字类型 → 非数字
从状态机(可选 state_machine={field, states, transitions})派生:
  非法流转(src→dst 不在 transitions[src])、未知状态值
每条带 why(为什么非法),供报告/判读。列名是库列(snake),运行器据此映射回提交体字段。
"""
from __future__ import annotations

import re

_NUMERIC = ("int", "decimal", "numeric", "float", "double", "bigint", "tinyint", "smallint",
            "long", "integer", "bigdecimal", "short", "byte", "number")
_ENUM_ANNS = ("Enum", "In", "Enumerated")


def gen_invalid(constraints: dict) -> list[dict]:
    """约束字典 → 非法输入列表 [{column, value, why, kind}]。"""
    out = []
    for col, c in (constraints or {}).items():
        if c.get("auto"):
            continue
        if c.get("required"):
            out.append({"column": col, "value": "", "why": "必填字段留空应被拒", "kind": "required"})
        enum = c.get("enum") or []
        if enum:
            out.append({"column": col, "value": "__NOT_IN_ENUM__",
                        "why": f"非法枚举值应被拒(合法:{enum[:4]})", "kind": "enum"})
        t = (c.get("type") or "").lower()
        if any(x in t for x in _NUMERIC):
            out.append({"column": col, "value": "abc",
                        "why": "数字字段给非数字应被拒", "kind": "type"})
    return out


def _enum_from_rules(rules) -> list[str]:
    for rule in rules or []:
        ann = str((rule or {}).get("ann") or "")
        if ann in _ENUM_ANNS:
            arg = str((rule or {}).get("arg") or "")
            values = [item.strip().strip('"') for item in re.split(r"[,|]", arg) if item.strip()]
            if values:
                return values
    return []


def gen_contract_invalid(contract: dict) -> list[dict]:
    """契约(Contract.to_dict()) → 端点级非法输入清单(必填/枚举/类型)。"""
    out: list[dict] = []
    for ep in (contract or {}).get("endpoints") or []:
        method = str(ep.get("http") or "").upper()
        path = str(ep.get("path") or "")
        endpoint = f"{method} {path}".strip()
        for field in ep.get("fields") or []:
            name = str((field or {}).get("name") or "")
            if not name:
                continue
            enum = list(field.get("enum") or []) or _enum_from_rules(field.get("rules"))
            constraints = {
                name: {
                    "required": bool(field.get("required")),
                    "type": str(field.get("type") or ""),
                    "enum": enum,
                }
            }
            for item in gen_invalid(constraints):
                out.append({
                    "endpoint": endpoint,
                    "method": method,
                    "path": path,
                    "field": name,
                    "invalid_value": item["value"],
                    "kind": item["kind"],
                    "why": item["why"],
                })
    return out


def gen_state_invalid(state_machine: dict) -> list[dict]:
    """状态机约束 → 非法流转 / 未知状态值清单。

    state_machine 形如 {"field": "status", "states": ["NEW","PAID"],
    "transitions": {"NEW": ["PAID"], "PAID": []}};未给 states 时从 transitions 推导。
    未给 transitions 时只报告未知状态值(不臆造非法流转)。
    """
    machine = state_machine or {}
    field = str(machine.get("field") or "status")
    transitions = {str(k): [str(v) for v in (vals or [])]
                   for k, vals in (machine.get("transitions") or {}).items()}
    states = [str(s) for s in (machine.get("states") or [])]
    if not states:
        seen: list[str] = []
        for src, targets in transitions.items():
            for state in [src, *targets]:
                if state not in seen:
                    seen.append(state)
        states = seen
    out: list[dict] = []
    if transitions and states:
        for src in states:
            allowed = set(transitions.get(src, []))
            illegal = next((t for t in states if t != src and t not in allowed), None)
            if illegal is not None:
                out.append({
                    "field": field, "invalid_value": f"{src}->{illegal}",
                    "kind": "state_transition",
                    "why": f"状态 {src} 不允许流转到 {illegal}",
                })
    if states:
        out.append({
            "field": field, "invalid_value": "__UNKNOWN_STATE__", "kind": "state",
            "why": f"状态值不在合法状态集 {states[:4]} 内应被拒",
        })
    return out


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").upper()[:48] or "X"


def gen_from_contract(contract: dict, state_machine: dict | None = None) -> list[dict]:
    """契约(+可选状态机)→ 对抗用例清单,每项带确定性 case_id。"""
    out: list[dict] = list(gen_contract_invalid(contract))
    machine = state_machine if state_machine is not None else (contract or {}).get("state_machine")
    if machine:
        for item in gen_state_invalid(machine):
            out.append({
                "endpoint": "state_machine", "method": "", "path": "",
                **item,
            })
    for index, item in enumerate(out, 1):
        seed = "-".join(str(item.get(key) or "") for key in
                        ("method", "path", "field", "kind", "invalid_value"))
        item["case_id"] = f"ADV-{index:03d}-{_slug(seed)}"
    return out


def to_v2_case(item: dict, *, source_file: str = "", commit: str = "") -> dict:
    """对抗项 → 可被 validate_v2 通过、可直接审计的 v2 负向用例(api_status gte 400)。"""
    from core.provenance import build_provenance

    method = str(item.get("method") or "POST").upper()
    path = str(item.get("path") or "")
    endpoint = str(item.get("endpoint") or f"{method} {path}".strip() or "state_machine")
    field = str(item.get("field") or "")
    kind = str(item.get("kind") or "")
    why = str(item.get("why") or "")
    invalid = item.get("invalid_value")
    case_id = str(item.get("case_id") or "ADV-001")
    body = {field: invalid} if field else {}
    subject = endpoint if endpoint != "state_machine" else "state_machine"
    return {
        "schema_version": 2,
        "case_id": case_id,
        "title": f"[对抗] {endpoint} {field} {kind}: {why}".strip(),
        "traceability": {"requirements": [], "rules": [f"adversarial:{kind}"], "risks": []},
        "intent": {"target_object": subject, "target_action": "submit_invalid_input",
                   "scenario": "read_only", "under_test": why},
        "preconditions": [],
        "actors": ["api_client"],
        "action": {"capability": "api_run",
                   "inputs": {"method": method, "path": path, "body": body}},
        "steps": [],
        "oracles": [{
            "id": "A-001",
            "subject": subject,
            "operator": "gte",
            "expected": 400,
            "proof": "api",
            "strength": "L2",
            "kind": "api_status",
            "source": why,
            "exec": {"id": "A-001", "kind": "api_status", "value": path,
                     "expected": 400, "method": method, "path": path,
                     "source": why, "fields": []},
        }],
        "wait": {},
        "open_questions": [],
        "issues": [],
        "risk": "read_only",
        "adversarial": {"kind": kind, "field": field, "invalid_value": invalid,
                        "why": why, "source": "contract"},
        "generator": {"name": "adversarial", "version": 1, "status": "draft"},
        "provenance": build_provenance("casegen", source_file=source_file, commit=commit),
    }
