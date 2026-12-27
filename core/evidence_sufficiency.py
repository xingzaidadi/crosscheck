"""Decide whether available evidence proves the stated test objective.

Technology names in a case do not automatically require direct access to that
technology.  A business-behaviour case may be conclusively proved through the
public UI and persisted application state.  Direct producer/provider evidence
is required only when the objective explicitly tests the integration itself.
"""
from __future__ import annotations

from typing import Any


OBJECTIVE_POLICIES = {
    "business_behavior": {
        "accepted_sets": [
            {"ui", "db"},
            {"ui", "api"},
            {"api", "db"},
            {"ui", "api", "db"},
        ],
        "requires_provider": False,
    },
    "integration_result": {
        "accepted_sets": [
            {"ui", "db"},
            {"api", "db"},
            {"ui", "api", "db"},
        ],
        "requires_provider": False,
    },
    "integration_transport": {
        "accepted_sets": [{"provider", "consumer"}, {"provider", "api", "db"}],
        "requires_provider": True,
    },
}


def assess_evidence(
    objective: str,
    evidence_layers: set[str] | list[str],
    *,
    assertions_passed: bool,
    residue_clean: bool = True,
) -> dict[str, Any]:
    policy = OBJECTIVE_POLICIES.get(objective)
    if policy is None:
        return {"sufficient": False, "verdict": "INCONCLUSIVE", "reason": "unknown objective"}
    available = set(evidence_layers)
    matched = next((required for required in policy["accepted_sets"] if required <= available), None)
    if not assertions_passed:
        return {"sufficient": True, "verdict": "FAIL", "reason": "objective assertions failed"}
    if not residue_clean:
        return {"sufficient": False, "verdict": "CLEANUP_FAILED", "reason": "test residue remains"}
    if matched is None:
        return {"sufficient": False, "verdict": "INCONCLUSIVE",
                "reason": "available evidence does not prove the objective"}
    return {"sufficient": True, "verdict": "PASS", "reason": "objective proved",
            "proof_layers": sorted(matched), "provider_required": policy["requires_provider"]}


def explicit_objective(case: dict[str, Any]) -> str:
    """用例显式声明的测试目标(intent.verification_scope / verification_scope);未声明返回 ""。"""
    case = case if isinstance(case, dict) else {}
    intent = case.get("intent") if isinstance(case.get("intent"), dict) else {}
    explicit = str(intent.get("verification_scope") or case.get("verification_scope") or "")
    return explicit if explicit in OBJECTIVE_POLICIES else ""


# 证据类型 → 测试目标判定用的层名(与 OBJECTIVE_POLICIES 的层词表对齐)。
_EVIDENCE_TYPE_TO_LAYER = {
    "screenshot": "ui", "dom": "ui", "video": "ui", "trace": "ui",
    "api_call": "api", "har": "api", "sql": "db",
    "log": "log", "event": "event", "provider": "provider", "consumer": "consumer",
}


def evidence_layers_of(result: dict[str, Any]) -> set[str]:
    """从一份执行结果里提取「哪些层有证据」:显式 evidence_layers、通过的执行层、
    UI 断言通过记录与 evidence 清单里的证据类型。"""
    result = result if isinstance(result, dict) else {}
    layers: set[str] = set()
    explicit = result.get("evidence_layers")
    if isinstance(explicit, (list, tuple, set)):
        for item in explicit:
            name = str(item or "").strip().lower()
            if name:
                layers.add(name)
    raw_layers = result.get("layers") if isinstance(result.get("layers"), dict) else {}
    for name, value in raw_layers.items():
        status = value.get("status") if isinstance(value, dict) else value
        if str(status or "").strip().upper() in {"PASSED", "PASS", "OK"}:
            key = str(name or "").strip().lower()
            layers.add("db" if key in {"db", "data"} else key)
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else {}
    if any(isinstance(row, dict) and row.get("passed") is True
           for row in execution.get("assertions") or []):
        layers.add("ui")
    for item in result.get("evidence") or []:
        name = item.get("type") if isinstance(item, dict) else item
        layer = _EVIDENCE_TYPE_TO_LAYER.get(str(name or "").strip().lower())
        if layer:
            layers.add(layer)
    for item in result.get("evidence_types") or []:
        layer = _EVIDENCE_TYPE_TO_LAYER.get(str(item or "").strip().lower())
        if layer:
            layers.add(layer)
    return layers


def infer_objective(case: dict[str, Any]) -> str:
    """Use an explicit objective first; conservatively infer transport tests."""
    explicit = explicit_objective(case)
    if explicit:
        return explicit
    actions = case.get("actions") or {}
    assertions = case.get("assertions") or {}
    text = " ".join(str(value or "") for value in (
        case.get("title"), case.get("steps"), case.get("expected"), case.get("notes"),
        actions.get("source_text") if isinstance(actions, dict) else actions,
        assertions.get("source_text") if isinstance(assertions, dict) else assertions,
    )).lower()
    transport_phrases = ("消息投递", "消息消费", "mq producer", "回调签名", "第三方接口调用", "传输链路")
    return "integration_transport" if any(phrase in text for phrase in transport_phrases) \
        else "business_behavior"
