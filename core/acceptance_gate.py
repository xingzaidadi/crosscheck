"""验收入口:按预期台账逐条对账,而不是"至少一条断言过了就算过"。

旧门禁只认 UI 严格断言,跨层 typed 断言最多能把 PASSED 降级,永远不能支撑
结论。这里把 UI 严格断言和已执行的 API/DB typed 断言放在同一张台账上判定:

- ``strict`` / ``cross_layer`` 行参与门禁,其它行(weak/observed/manual/unmatched)
  只作证据,不能顶替;
- 可判定行必须"执行过且通过",任何一条失败判 FAIL,任何一条未执行/证据不足判
  INCONCLUSIVE;
- 风险分档:只读用例要求至少一半预期可判定,写用例要求全部可判定,阈值可覆盖。

本模块与业务无关,只处理台账状态和执行结果的对应关系。
"""
from __future__ import annotations

import re

from core.expectation_ledger import build_expectation_ledger

_PASSED_STATUSES = {"PASSED", "PASS"}

# 技术状态里已经给出确定结论的,不再交给门禁重算。
_TECHNICAL_VERDICT = {
    "PASSED": "PASS",
    "FAILED": "FAIL",
    "BLOCKED": "BLOCKED",
    "AUTH_REQUIRED": "BLOCKED",
    "AUTH_UNCERTAIN": "BLOCKED",
    "ENV_ERROR": "ENV_ERROR",
    "NEEDS_INPUT": "DEFERRED",
}

# 风险分档:只读允许部分预期不可判定;写用例必须每条预期都有可判定断言。
RISK_MIN_JUDGEABLE = {"read_only": 0.5, "write": 1.0}
DEFAULT_MIN_JUDGEABLE = 0.5

_GATE_STATUSES = {"strict", "cross_layer"}
_WS = re.compile(r"\s+")


def _norm(value) -> str:
    return _WS.sub(" ", str(value or "")).strip()


def _ui_outcome(row: dict) -> str:
    passed = row.get("passed")
    if passed is True:
        return "passed"
    if passed is False:
        return "failed"
    return "pending"


def _layer_outcome(row: dict) -> str:
    status = str(row.get("status") or "").upper()
    if status in _PASSED_STATUSES:
        return "passed"
    if status == "FAILED":
        return "failed"
    return "pending"


def _index(
    by_id: dict[str, list[str]],
    by_source: dict[str, list[str]],
    row: dict,
    outcome: str,
) -> None:
    row_id = str(row.get("v2_id") or row.get("id") or "")
    if row_id:
        by_id.setdefault(row_id, []).append(outcome)
    source = _norm(row.get("source"))
    if source:
        by_source.setdefault(source, []).append(outcome)


def _collect_outcomes(result: dict) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """把 UI 断言结果和 API/DB 层结果按 id 与来源原文建索引。"""
    by_id: dict[str, list[str]] = {}
    by_source: dict[str, list[str]] = {}
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else {}
    for row in execution.get("assertions") or []:
        if isinstance(row, dict):
            _index(by_id, by_source, row, _ui_outcome(row))
    for layer in (result.get("layers") or {}).values():
        if not isinstance(layer, dict):
            continue
        for row in layer.get("results") or []:
            if isinstance(row, dict):
                _index(by_id, by_source, row, _layer_outcome(row))
    return by_id, by_source


def _row_outcomes(row: dict, by_id: dict[str, list[str]],
                  by_source: dict[str, list[str]]) -> list[str]:
    oracle_ids = [str(item) for item in row.get("oracle_ids") or [] if item]
    if oracle_ids:
        return [outcome for oid in oracle_ids for outcome in by_id.get(oid, ["pending"])]
    return by_source.get(_norm(row.get("line")), [])


def _row_outcome(outcomes: list[str]) -> str:
    if not outcomes:
        return "pending"
    if "failed" in outcomes:
        return "failed"
    if all(item == "passed" for item in outcomes):
        return "passed"
    return "pending"


def _threshold(case: dict, min_judgeable: float | None) -> tuple[float, str]:
    if min_judgeable is not None:
        return max(0.0, min(1.0, float(min_judgeable))), "自定义"
    risk = str(case.get("risk") or "").strip()
    return RISK_MIN_JUDGEABLE.get(risk, DEFAULT_MIN_JUDGEABLE), risk or "默认"


def evaluate_acceptance(case: dict, result: dict, *,
                        min_judgeable: float | None = None) -> dict:
    """对一份已执行用例给出业务验收结论与逐类计数。

    ``result`` 是 agent 执行报告(含 ``execution.assertions`` 与 ``layers``)。
    """
    case = case or {}
    result = result or {}
    ledger = build_expectation_ledger(case)
    by_id, by_source = _collect_outcomes(result)
    threshold, policy = _threshold(case, min_judgeable)

    rows: list[dict] = []
    counts = {"passed": 0, "failed": 0, "pending": 0}
    for row in ledger["rows"]:
        if row.get("status") not in _GATE_STATUSES:
            continue
        outcome = _row_outcome(_row_outcomes(row, by_id, by_source))
        counts[outcome] += 1
        rows.append({"line": row.get("line"), "status": row.get("status"),
                     "outcome": outcome})

    total = int(ledger["total"])
    judgeable = sum(counts.values())
    ratio = round(judgeable / total, 3) if total else None
    base = {
        "risk": str(case.get("risk") or ""),
        "policy": policy,
        "min_judgeable": threshold,
        "expectations": total,
        "judgeable": judgeable,
        "judgeable_ratio": ratio,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "pending": counts["pending"],
        "ignored": total - judgeable,
        "rows": rows,
    }

    technical = str(result.get("status") or "INCONCLUSIVE").upper()
    technical_verdict = _TECHNICAL_VERDICT.get(technical)
    if technical_verdict and technical_verdict != "PASS":
        return {"verdict": technical_verdict, "promoted": False,
                "reason": f"技术执行结论为 {technical},业务结论不能高于它", **base}

    if not total:
        verdict = "PASS" if technical == "PASSED" else "INCONCLUSIVE"
        reason = ("用例没有可对账的预期文本,沿用技术结论"
                  if verdict == "PASS" else "用例没有可对账的预期文本,无法判定")
        return {"verdict": verdict, "promoted": False, "reason": reason, **base}

    if not judgeable:
        verdict, reason = "INCONCLUSIVE", "没有可判定的严格/跨层断言,弱断言只作辅助证据"
    elif counts["failed"]:
        verdict, reason = "FAIL", f"{counts['failed']} 条可判定预期断言失败"
    elif counts["pending"]:
        verdict, reason = ("INCONCLUSIVE",
                           f"{counts['pending']} 条可判定预期未执行或证据不足")
    elif (ratio or 0) + 1e-9 < threshold:
        verdict = "INCONCLUSIVE"
        reason = (f"可判定覆盖 {judgeable}/{total}（{ratio:.0%}）"
                  f"低于 {policy} 用例阈值 {threshold:.0%}")
    else:
        verdict = "PASS"
        reason = f"可判定预期 {counts['passed']}/{judgeable} 已通过"

    return {"verdict": verdict,
            "promoted": verdict == "PASS" and technical != "PASSED",
            "reason": reason, **base}
