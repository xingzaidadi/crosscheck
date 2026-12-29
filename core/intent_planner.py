"""Phase 1 一.3 intent_planner:RequirementItem → TestIntent → case v2 草稿 → Oracle 候选。

确定性规划(零 LLM、零业务):
  * plan_intents(model):逐条条目生成 TestIntent{id, requirement_ids, requirement_ref,
    role, preconditions, action, business_result, scenario_type, risk, risk_type,
    module, source_quote, confidence, status="draft"};
  * intent_to_case(intent, item):v2 草稿(通过 validate_v2,带 scenario_type /
    traceability / oracles / business_oracles / origin / cleanup 声明);
  * oracle_candidates(intent, item):business_oracle 候选(object_state /
    eventual_consistency,draft + provenance);
  * plan_cases(model):一次产出 intents + cases + skipped + 覆盖报告 + 门禁结论。
"""
from __future__ import annotations

import copy
import re
from typing import Any

from core.provenance import build_provenance
from core.requirement_model import ITEM_KINDS, coverage_gate, coverage_traceability

SCHEMA_VERSION = 1

_WRITE_HINTS = re.compile(
    r"新增|创建|提交|保存|修改|删除|审批|转办|退回|关闭|撤回|下单|发起|支付|退款|暂存|"
    r"导入|编辑|复制|作废|取消|变更|流转|启用|停用|锁定|解锁|重置")
_ASYNC_HINT = re.compile(r"异步|最终一致|回写|定时|延迟|队列|消息|eventual", re.I)
_BOUNDARY_HINT = re.compile(r"边界|临界|上限|下限|最大值|最小值|空值|空串|超长")

_SCENARIO_BY_RULE = {"must_show": "positive", "must_not": "negative",
                     "only_when": "permission", "conditional": "positive"}
_SCENARIO_BY_KIND = {"state_machine": "positive", "field_constraint": "boundary",
                     "permission": "permission", "action": "positive", "entity": "positive"}
_RISK_TYPE_BY_KIND = {"state_machine": "state_transition", "field_constraint": "data_constraint",
                      "permission": "permission", "action": "action", "entity": "entity"}
_ORACLE_PROOF = {"field_constraint": "api", "state_machine": "db"}
_ORACLE_OPERATOR = {"field_constraint": "equals", "state_machine": "equals"}
_TARGET_ACTION = {"positive": "verify_display", "negative": "verify_forbidden",
                  "permission": "verify_permission", "boundary": "submit_boundary_value"}
_TARGET_REF = {"ui": "${ui.page}", "api": "${api.response}", "db": "${db.row}"}
_CORROBORATE = {"ui": ["api"], "api": ["db"], "db": ["api"]}


def _truncate(text: str, limit: int = 80) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _first_constraint(item: dict[str, Any]) -> dict[str, Any]:
    constraints = item.get("constraints") or []
    return constraints[0] if constraints and isinstance(constraints[0], dict) else {}


def _constraint_expect(constraint: dict[str, Any]) -> str:
    if not isinstance(constraint, dict) or not constraint:
        return ""
    parts: list[str] = []
    if constraint.get("values"):
        parts.append("取值属于 [" + ", ".join(str(v) for v in constraint["values"]) + "]")
    if constraint.get("min") is not None or constraint.get("max") is not None:
        parts.append(f"取值在 [{constraint.get('min', '-inf')}, {constraint.get('max', '+inf')}] 内")
    if constraint.get("min_length") is not None or constraint.get("max_length") is not None:
        parts.append(
            f"长度在 [{constraint.get('min_length', 0)}, {constraint.get('max_length', '+inf')}] 内")
    if constraint.get("required"):
        parts.append("必填,空值被拒绝")
    if constraint.get("unique"):
        parts.append("不可重复")
    if constraint.get("pattern"):
        parts.append(f"匹配 {constraint['pattern']}")
    if constraint.get("default"):
        parts.append(f"默认 {constraint['default']}")
    if constraint.get("restricted"):
        parts.append(f"取值受限:{constraint['restricted']}")
    return "；".join(parts)


def _business_result(item: dict[str, Any]) -> str:
    kind = str(item.get("kind") or "")
    text = str(item.get("text") or "").strip()
    constraint = _first_constraint(item)
    if kind == "state_machine":
        if constraint.get("type") == "transition":
            return f"状态变更为{constraint.get('to')}"
        if constraint.get("values"):
            return "状态取值属于 [" + ", ".join(str(v) for v in constraint["values"]) + "]"
    if kind == "field_constraint":
        field = constraint.get("field") or ""
        expect = _constraint_expect(constraint)
        if not expect:
            return text
        return f"{field} {expect}".strip()
    if kind == "permission":
        roles = "/".join(str(r) for r in constraint.get("roles") or [])
        return f"{roles} {constraint.get('effect', '')}{constraint.get('action', '')}".strip()
    if kind == "action":
        entities = item.get("entities") or []
        return f"点击{entities[0] if entities else '目标控件'}后页面给出预期响应"
    if kind == "entity":
        entities = item.get("entities") or []
        return f"页面/接口中存在实体 {entities[0] if entities else text}"
    return text


def _scenario_type(item: dict[str, Any]) -> str:
    kind = str(item.get("kind") or "")
    if kind == "rule":
        rules = item.get("rules") or []
        scenario = _SCENARIO_BY_RULE.get(str(rules[0]) if rules else "", "positive")
        if scenario == "positive" and _BOUNDARY_HINT.search(str(item.get("text") or "")):
            return "boundary"
        return scenario
    return _SCENARIO_BY_KIND.get(kind, "positive")


def _risk_type(item: dict[str, Any]) -> str:
    kind = str(item.get("kind") or "")
    if kind == "rule":
        rules = item.get("rules") or []
        return str(rules[0]) if rules else "rule"
    return _RISK_TYPE_BY_KIND.get(kind, kind or "rule")


def _risk(item: dict[str, Any], scenario_type: str) -> str:
    kind = str(item.get("kind") or "")
    text = str(item.get("text") or "")
    constraint = _first_constraint(item)
    if kind == "state_machine":
        return "write" if constraint.get("type") == "transition" else "read_only"
    if scenario_type in ("negative", "permission"):
        return "read_only"
    if kind in ("rule", "action") and scenario_type == "positive" and _WRITE_HINTS.search(text):
        return "write"
    return "read_only"


def _target_object(item: dict[str, Any], module: str) -> str:
    kind = str(item.get("kind") or "")
    constraint = _first_constraint(item)
    entities = item.get("entities") or []
    if kind == "field_constraint" and constraint.get("field"):
        return str(constraint["field"])
    if kind == "permission":
        return "权限"
    if entities:
        return str(entities[0])
    page_facts = item.get("page_facts") or []
    if page_facts:
        found = re.search(r"「([^」]+)」", str(page_facts[0]))
        if found:
            return found.group(1)
    return module or "页面"


def _target_action(item: dict[str, Any], scenario_type: str) -> str:
    kind = str(item.get("kind") or "")
    if kind == "state_machine":
        return "transition"
    if kind == "field_constraint":
        return "submit_boundary_value"
    if kind == "permission":
        return "verify_permission"
    if kind == "action":
        return "click"
    if kind == "entity":
        return "verify_exists"
    return _TARGET_ACTION.get(scenario_type, "verify_display")


def _intent_action(item: dict[str, Any], scenario_type: str, module: str) -> dict[str, Any]:
    kind = str(item.get("kind") or "")
    constraint = _first_constraint(item)
    action: dict[str, Any] = {"capability": "ui_run", "target": _target_object(item, module)}
    if kind == "field_constraint":
        action["capability"] = "boundary_probe"
        action["field"] = str(constraint.get("field") or "")
        action["constraint"] = copy.deepcopy(constraint)
    if kind == "permission":
        action["capability"] = "permission_probe"
        action["roles"] = [str(r) for r in constraint.get("roles") or []]
    if kind == "state_machine":
        action["capability"] = "state_probe"
        action["transition"] = copy.deepcopy(constraint)
    return action


def _preconditions(item: dict[str, Any], role: str) -> list[str]:
    out: list[str] = []
    for value in list(item.get("data_preconditions") or []) + list(item.get("page_facts") or []):
        text = str(value)
        if text and text not in out:
            out.append(text)
    if role:
        out.append(f"角色：{role}")
    return out


def _build_intent(index: int, item: dict[str, Any], module: str) -> dict[str, Any]:
    kind = str(item["kind"])
    scenario_type = _scenario_type(item)
    constraint = _first_constraint(item)
    role = str(item.get("role") or "")
    if kind == "permission" and not role:
        roles = [str(r) for r in constraint.get("roles") or []]
        role = roles[0] if len(roles) == 1 else ""
    return {
        "id": f"INT-{index:03d}",
        "requirement_ids": [str(item["id"])],
        "requirement_ref": str(item["id"]),
        "requirement_kind": kind,
        "role": role,
        "preconditions": _preconditions(item, role),
        "action": _intent_action(item, scenario_type, module),
        "business_result": _business_result(item),
        "scenario_type": scenario_type,
        "risk": _risk(item, scenario_type),
        "risk_type": _risk_type(item),
        "module": module,
        "source_quote": str(item.get("source_quote") or ""),
        "confidence": float(item.get("confidence") or 0.0),
        "priority": str(item.get("priority") or "P2"),
        "status": "draft",
    }


def _iter_items(model: Any) -> list[dict[str, Any]]:
    raw = model.get("items") if isinstance(model, dict) else model
    return [item for item in (raw or []) if isinstance(item, dict)]


def plan_intents(model: Any, *, module: str = "") -> list[dict[str, Any]]:
    """RequirementItem → TestIntent(只规划 ready/draft 且 kind 合法的条目)。"""
    intents: list[dict[str, Any]] = []
    for item in _iter_items(model):
        if item.get("kind") not in ITEM_KINDS or not item.get("id"):
            continue
        if str(item.get("status") or "ready") in ("needs_input", "rejected"):
            continue
        resolved_module = module or str(item.get("module") or "")
        intents.append(_build_intent(len(intents) + 1, item, resolved_module))
    return intents


def oracle_candidates(intent: dict[str, Any], item: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """为一条 intent 生成 business_oracle 候选(draft + provenance)。"""
    item = item if isinstance(item, dict) else {}
    kind = str(item.get("kind") or intent.get("requirement_kind") or "")
    text = f"{item.get('text') or ''} {intent.get('business_result') or ''}"
    bo_type = "eventual_consistency" if _ASYNC_HINT.search(text) else "object_state"
    authority = _ORACLE_PROOF.get(kind, "ui")
    return [{
        "id": f"BO-{intent.get('id') or 'INT-000'}",
        "type": bo_type,
        "target": _TARGET_REF.get(authority, "${ui.page}"),
        "expect": str(intent.get("business_result") or item.get("text") or ""),
        "authority": authority,
        "corroborate": list(_CORROBORATE.get(authority, ["api"])),
        "strict": True,
        "status": "draft",
        "source": str(intent.get("source_quote") or item.get("source_quote") or ""),
        "provenance": build_provenance("casegen", source_file=f"intent:{intent.get('id') or ''}"),
    }]


def _cleanup_table(module: str) -> str:
    table = re.sub(r"[^A-Za-z0-9_]", "_", module or "target") or "target"
    return table if re.match(r"[A-Za-z_]", table) else f"t_{table}"


def intent_to_case(intent: dict[str, Any], item: dict[str, Any] | None = None) -> dict[str, Any]:
    """TestIntent → case v2 草稿(validate_v2 通过,status=draft)。"""
    item = item if isinstance(item, dict) else {}
    kind = str(item.get("kind") or intent.get("requirement_kind") or "rule")
    scenario_type = str(intent.get("scenario_type") or "positive")
    module = str(intent.get("module") or "")
    target_object = _target_object(item, module) if item else module or "页面"
    proof = _ORACLE_PROOF.get(kind, "ui")
    operator = _ORACLE_OPERATOR.get(kind, "contains")
    expected = str(intent.get("business_result") or item.get("text") or "")
    risk_type = str(intent.get("risk_type") or "rule")
    role = str(intent.get("role") or "")
    case: dict[str, Any] = {
        "schema_version": 2,
        "case_id": f"{intent.get('id') or 'INT-000'}-CASE",
        "title": _truncate(expected),
        "module": module,
        "scenario_type": scenario_type,
        "traceability": {
            "requirements": list(intent.get("requirement_ids") or [intent.get("requirement_ref")]),
            "rules": [risk_type],
            "risks": [risk_type],
        },
        "intent": {
            "under_test": _truncate(str(item.get("text") or expected)),
            "scenario": scenario_type,
            "target_object": target_object,
            "target_action": _target_action(item, scenario_type) if item else "verify_display",
        },
        "preconditions": list(intent.get("preconditions") or []),
        "action": {"capability": (intent.get("action") or {}).get("capability", "ui_run"),
                   "inputs": copy.deepcopy(intent.get("action") or {})},
        "steps": [],
        "oracles": [{
            "id": "O-001",
            "subject": f"{module or 'page'}.{target_object}",
            "operator": operator,
            "expected": expected,
            "proof": proof,
            "source": str(intent.get("source_quote") or ""),
        }],
        "business_oracles": oracle_candidates(intent, item),
        "issues": [],
        "risk": str(intent.get("risk") or "read_only"),
        "status": "draft",
        "open_questions": [],
        "source": {"steps": "", "expected": str(intent.get("source_quote") or ""),
                   "requirement_ref": str(intent.get("requirement_ref") or "")},
        "requirement_ref": str(intent.get("requirement_ref") or ""),
        "origin": {"planner": "intent_planner", "intent_id": str(intent.get("id") or ""),
                   "requirement_kind": kind, "confidence": float(intent.get("confidence") or 0.0)},
        "generator": {"name": "intent_planner", "version": 1, "status": "draft"},
    }
    if role:
        case["actors"] = [role]
    if case["risk"] == "write":
        table = _cleanup_table(module)
        case["cleanup"] = {
            "allowed_tables": [table],
            "targets": [{"table": table, "column": "remark"}],
            "marker": "AUTOTEST_${run}_${case_id}",
            "status": "draft",
        }
    return case


def plan_cases(model: Any, *, module: str = "") -> dict[str, Any]:
    """一次规划:intents + v2 草稿 + skipped + 覆盖报告 + 门禁结论。"""
    items = _iter_items(model)
    resolved_module = module or (str(model.get("module") or "") if isinstance(model, dict) else "")
    intents = plan_intents(model, module=resolved_module)
    by_id = {str(item.get("id")): item for item in items if item.get("id")}
    cases = [intent_to_case(intent, by_id.get(intent["requirement_ref"])) for intent in intents]
    planned = {intent["requirement_ref"] for intent in intents}
    skipped: list[dict[str, Any]] = []
    for item in items:
        req_id = str(item.get("id") or "")
        if not req_id or req_id in planned:
            continue
        status = str(item.get("status") or "")
        skipped.append({"requirement_id": req_id, "kind": str(item.get("kind") or ""),
                        "reason": status if status in ("needs_input", "rejected") else "unsupported"})
    report = coverage_traceability({"items": items}, cases)
    return {
        "schema_version": SCHEMA_VERSION,
        "module": resolved_module,
        "intents": intents,
        "cases": cases,
        "skipped": skipped,
        "coverage": report,
        "gate": coverage_gate(report),
    }
