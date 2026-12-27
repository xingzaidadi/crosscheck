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

from core.evidence_model import evidence_required_for
from core.evidence_sufficiency import (assess_evidence, evidence_layers_of,
                                       explicit_objective, infer_objective)
from core.expectation_ledger import build_expectation_ledger

_POLICY_TYPES = {"all", "any", "weighted"}
# required_evidence 允许写统一证据类型,也接受常见别名(api_response → api_call 等)。
_EVIDENCE_ALIASES = {"api_response": "api_call", "api": "api_call",
                     "db_row": "sql", "db_rows": "sql", "db": "sql"}


def normalize_pass_policy(raw) -> dict | None:
    """规范化用例级 `pass_policy`。

    返回 None 表示用例没声明自定义成功规则,走旧默认(all)语义,输出保持逐字段兼容;
    声明了则返回 ``{type, threshold, critical, weights}``(扩展字段
    ``min_strict_ratio`` / ``required_evidence`` / ``block_on_cleanup_fail``
    仅在显式声明时进入输出),非法输入抛 ValueError。
    ``mode`` 是 ``type`` 的别名(spec YAML 习惯写 ``mode: weighted``)。
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("pass_policy 必须是对象")
    mode_raw = raw.get("mode")
    type_raw = raw.get("type")
    mode = str(mode_raw).strip().lower() if mode_raw not in (None, "") else ""
    if mode and mode not in _POLICY_TYPES:
        raise ValueError(f"pass_policy.mode 必须是 all/any/weighted: {mode!r}")
    if mode and type_raw not in (None, "") \
            and str(type_raw).strip().lower() != mode:
        raise ValueError(f"pass_policy.type 与 mode 冲突: {type_raw!r} != {mode!r}")
    ptype = mode or str(type_raw or "all").strip().lower()
    if ptype not in _POLICY_TYPES:
        raise ValueError(f"pass_policy.type 必须是 all/any/weighted: {ptype!r}")
    threshold_raw = raw.get("threshold", 0.8)
    if isinstance(threshold_raw, bool):
        raise ValueError("pass_policy.threshold 必须是数字")
    try:
        threshold = float(threshold_raw)
    except (TypeError, ValueError):
        raise ValueError(f"pass_policy.threshold 必须是数字: {threshold_raw!r}")
    if not (0.0 < threshold <= 1.0):
        raise ValueError("pass_policy.threshold 必须在 (0, 1] 区间内")
    critical_raw = raw.get("critical") or []
    if not isinstance(critical_raw, list):
        raise ValueError("pass_policy.critical 必须是 oracle id 列表")
    critical = [str(item) for item in critical_raw if str(item)]
    weights_raw = raw.get("weights") or {}
    if not isinstance(weights_raw, dict):
        raise ValueError("pass_policy.weights 必须是 oracle id 到权重的对象")
    weights: dict[str, float] = {}
    for oid, value in weights_raw.items():
        if isinstance(value, bool):
            raise ValueError(f"pass_policy.weights[{oid}] 必须是正数")
        try:
            weight = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"pass_policy.weights[{oid}] 必须是正数")
        if weight <= 0:
            raise ValueError(f"pass_policy.weights[{oid}] 必须是正数")
        weights[str(oid)] = weight
    result = {"type": ptype, "threshold": threshold,
              "critical": critical, "weights": weights}
    if raw.get("min_strict_ratio") is not None:
        ratio_raw = raw.get("min_strict_ratio")
        if isinstance(ratio_raw, bool):
            raise ValueError("pass_policy.min_strict_ratio 必须是数字")
        try:
            ratio = float(ratio_raw)
        except (TypeError, ValueError):
            raise ValueError(f"pass_policy.min_strict_ratio 必须是数字: {ratio_raw!r}")
        if not (0.0 <= ratio <= 1.0):
            raise ValueError("pass_policy.min_strict_ratio 必须在 [0, 1] 区间内")
        result["min_strict_ratio"] = ratio
    if raw.get("required_evidence") is not None:
        ev_raw = raw.get("required_evidence")
        if not isinstance(ev_raw, list):
            raise ValueError("pass_policy.required_evidence 必须是证据类型列表")
        required: list[str] = []
        for item in ev_raw:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("pass_policy.required_evidence 只能包含非空字符串")
            name = item.strip()
            if name not in required:
                required.append(name)
        result["required_evidence"] = required
    if raw.get("block_on_cleanup_fail") is not None:
        block_raw = raw.get("block_on_cleanup_fail")
        if not isinstance(block_raw, bool):
            raise ValueError("pass_policy.block_on_cleanup_fail 必须是布尔值")
        result["block_on_cleanup_fail"] = block_raw
    return result


def _evidence_types(result: dict) -> set[str]:
    """从执行报告里收集证据类型(支持 evidence=[{type}] 与 evidence_types=[str])。"""
    present: set[str] = set()
    for item in result.get("evidence") or []:
        if isinstance(item, dict):
            name = str(item.get("type") or "").strip()
        else:
            name = str(item or "").strip()
        if name:
            present.add(name)
    for item in result.get("evidence_types") or []:
        name = str(item or "").strip()
        if name:
            present.add(name)
    return present


def _missing_evidence(required: list[str], present: set[str]) -> list[str]:
    missing: list[str] = []
    for name in required:
        target = _EVIDENCE_ALIASES.get(name, name)
        if name not in present and target not in present:
            missing.append(name)
    return missing


def _declared_evidence(case: dict) -> list[str]:
    """用例显式声明的必需证据:case.evidence.required / case.evidence_required。"""
    required: list[str] = []

    def add(name) -> None:
        text = str(name or "").strip()
        if text and text not in required:
            required.append(text)

    evidence = case.get("evidence")
    if isinstance(evidence, dict):
        for item in evidence.get("required") or []:
            add(item)
    elif isinstance(evidence, list):
        for item in evidence:
            add(item)
    for item in case.get("evidence_required") or []:
        add(item)
    return required


def _oracle_evidence(case: dict, present: set[str]) -> list[str]:
    """oracle 推导的必需证据(proof 证据 + oracle.evidence_required)。

    仅当执行结果实际报告了证据清单时才校验,避免旧结果(无 evidence 字段)被误判。
    """
    if not present:
        return []
    required: list[str] = []
    for oracle in case.get("oracles") or []:
        if not isinstance(oracle, dict):
            continue
        for item in evidence_required_for(oracle):
            if item not in required:
                required.append(item)
    return required


def _cleanup_state(case: dict, result: dict) -> str:
    """自定义成功规则的硬约束:写用例清理必须可核实。

    - FAILED 或残留 > 0 → "failed";
    - PASSED 且残留明确为 0 → "ok";
    - 其余(缺证据、状态异常、缺残留数字)→ "unverified"。
    """
    cleanup = result.get("cleanup")
    if isinstance(cleanup, dict) and ("status" in cleanup or "residue" in cleanup):
        status = str(cleanup.get("status") or "").strip().upper()
        residue = cleanup.get("residue")
        residue_num = None
        if residue is not None and not isinstance(residue, bool):
            try:
                residue_num = float(residue)
            except (TypeError, ValueError):
                residue_num = None
        if status == "FAILED" or (residue_num is not None and residue_num > 0):
            return "failed"
        if status == "PASSED" and residue_num == 0.0:
            return "ok"
        return "unverified"
    is_write = str(case.get("risk") or "") == "write" or bool(case.get("cleanup"))
    return "unverified" if is_write else "ok"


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
    用例声明了 ``pass_policy`` 时按自定义成功规则判定(可能产出 PARTIAL_PASS);
    未声明时输出与旧默认(all)逐字段一致。
    """
    case = case or {}
    result = result or {}
    ledger = build_expectation_ledger(case)
    by_id, by_source = _collect_outcomes(result)
    threshold, policy = _threshold(case, min_judgeable)
    policy_config = normalize_pass_policy(case.get("pass_policy"))
    # B5 证据充分性:只在用例显式声明证据需求或显式测试目标时启用;
    # 未声明时输出与旧默认逐字段兼容(不新增任何键)。
    declared_evidence = _declared_evidence(case)
    result_evidence = _evidence_types(result)
    required_evidence_all = list(declared_evidence)
    for item in _oracle_evidence(case, result_evidence):
        if item not in required_evidence_all:
            required_evidence_all.append(item)
    explicit_scope = explicit_objective(case)
    evidence_gate_active = bool(required_evidence_all or explicit_scope)
    evidence_assessment: dict | None = None

    rows: list[dict] = []
    counts = {"passed": 0, "failed": 0, "pending": 0}
    for row in ledger["rows"]:
        if row.get("status") not in _GATE_STATUSES:
            continue
        outcome = _row_outcome(_row_outcomes(row, by_id, by_source))
        counts[outcome] += 1
        item = {"line": row.get("line"), "status": row.get("status"),
                "outcome": outcome}
        if policy_config is not None:
            oracle_ids = [str(oid) for oid in row.get("oracle_ids") or [] if oid]
            weights = policy_config["weights"]
            item["oracle_ids"] = oracle_ids
            item["weight"] = (sum(weights.get(oid, 1.0) for oid in oracle_ids)
                              if oracle_ids else 1.0)
            item["critical"] = any(oid in policy_config["critical"] for oid in oracle_ids)
        rows.append(item)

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
    if policy_config is not None:
        base["pass_policy"] = policy_config
        base["met_items"] = [item for item in rows if item["outcome"] == "passed"]
        base["unmet_items"] = [item for item in rows if item["outcome"] != "passed"]

    technical = str(result.get("status") or "INCONCLUSIVE").upper()
    required_evidence = list((policy_config or {}).get("required_evidence") or [])
    min_strict_ratio = (policy_config or {}).get("min_strict_ratio")
    block_on_cleanup_fail = bool((policy_config or {}).get("block_on_cleanup_fail", True))
    cleanup_waived = False

    def _finish(verdict: str, reason: str, *, promoted: bool | None = None) -> dict:
        nonlocal evidence_assessment
        # 扩展策略的收口校验:必需证据缺失 / 严格通过率不达标 → 不能判 PASS/PARTIAL_PASS。
        if policy_config is not None and verdict in {"PASS", "PARTIAL_PASS"}:
            if required_evidence:
                missing = _missing_evidence(required_evidence, _evidence_types(result))
                if missing:
                    verdict = "INCONCLUSIVE"
                    reason = f"{reason};缺少必需证据: {'、'.join(missing)}"
                    promoted = False
            if min_strict_ratio is not None and verdict in {"PASS", "PARTIAL_PASS"}:
                strict_ratio = (counts["passed"] / judgeable) if judgeable else 0.0
                if strict_ratio + 1e-9 < min_strict_ratio:
                    max_ratio = ((counts["passed"] + counts["pending"]) / judgeable
                                 if judgeable else 0.0)
                    if counts["pending"] and max_ratio + 1e-9 >= min_strict_ratio:
                        verdict = "INCONCLUSIVE"
                        reason = (f"{reason};严格通过率 {strict_ratio:.2%} 低于要求 "
                                  f"{min_strict_ratio:.0%},仍有 {counts['pending']} 条未执行预期")
                    else:
                        verdict = "FAIL"
                        reason = (f"{reason};严格通过率 {strict_ratio:.2%} 低于要求 "
                                  f"{min_strict_ratio:.0%}")
                    promoted = False
        # B5 证据充分性:缺必需证据 → INCONCLUSIVE,不判 PASS/FAIL。
        if verdict in {"PASS", "PARTIAL_PASS"} and evidence_gate_active:
            missing = _missing_evidence(required_evidence_all, result_evidence)
            assessment = None
            if explicit_scope:
                assessment = assess_evidence(
                    explicit_scope, evidence_layers_of(result), assertions_passed=True,
                    residue_clean=_cleanup_state(case, result) != "failed")
            if missing:
                verdict = "INCONCLUSIVE"
                reason = f"{reason};缺少必需证据: {'、'.join(missing)}"
                promoted = False
            elif assessment is not None and not assessment.get("sufficient"):
                verdict = "INCONCLUSIVE"
                reason = (f"{reason};证据不足以证明测试目标({explicit_scope}): "
                          f"{assessment.get('reason')}")
                promoted = False
            if assessment is not None:
                evidence_assessment = {"objective": explicit_scope,
                                       "required_evidence": required_evidence_all,
                                       "missing": missing, **assessment}
            else:
                evidence_assessment = {"objective": infer_objective(case),
                                       "required_evidence": required_evidence_all,
                                       "missing": missing,
                                       "sufficient": not missing,
                                       "verdict": "PASS" if not missing else "INCONCLUSIVE"}
        if promoted is None:
            promoted = verdict == "PASS" and technical != "PASSED"
        out = {"verdict": verdict, "promoted": promoted, "reason": reason, **base}
        if cleanup_waived:
            out["cleanup_waived"] = True
        if evidence_assessment is not None:
            out["evidence_assessment"] = evidence_assessment
        return out

    technical_verdict = _TECHNICAL_VERDICT.get(technical)
    if technical_verdict and technical_verdict != "PASS":
        return _finish(technical_verdict,
                       f"技术执行结论为 {technical},业务结论不能高于它", promoted=False)

    if policy_config is not None:
        # 硬约束不随自定义规则放宽:清理失败/有残留 → FAIL;清理未核实 → INCONCLUSIVE。
        # 显式声明 block_on_cleanup_fail=false 时,清理失败不阻断但记 cleanup_waived 审计。
        cleanup = _cleanup_state(case, result)
        if cleanup == "failed":
            if block_on_cleanup_fail:
                return _finish("FAIL", "写用例清理失败或仍有残留,不能交付")
            cleanup_waived = True
        elif cleanup == "unverified":
            return _finish("INCONCLUSIVE",
                           "写用例缺少可核实的清理证据(需清理 PASSED 且残留=0)")

    if not total:
        if policy_config is not None:
            # 声明了自定义成功规则却没有任何可对账预期:无法判定,不能沿用技术结论。
            return _finish("INCONCLUSIVE", "用例没有可对账的预期文本,自定义成功规则无法判定")
        verdict = "PASS" if technical == "PASSED" else "INCONCLUSIVE"
        reason = ("用例没有可对账的预期文本,沿用技术结论"
                  if verdict == "PASS" else "用例没有可对账的预期文本,无法判定")
        return _finish(verdict, reason, promoted=False)

    if not judgeable:
        return _finish("INCONCLUSIVE", "没有可判定的严格/跨层断言,弱断言只作辅助证据")

    if policy_config is None:
        # 未声明 pass_policy:保持旧默认(all)语义与输出键完全不变。
        if counts["failed"]:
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
        return _finish(verdict, reason)

    ptype = policy_config["type"]
    if ptype == "all":
        if counts["failed"]:
            return _finish("FAIL", f"{counts['failed']} 条可判定预期断言失败")
        if counts["pending"]:
            return _finish("INCONCLUSIVE",
                           f"{counts['pending']} 条可判定预期未执行或证据不足")
        if (ratio or 0) + 1e-9 < threshold:
            return _finish("INCONCLUSIVE",
                           f"可判定覆盖 {judgeable}/{total}（{ratio:.0%}）"
                           f"低于 {policy} 用例阈值 {threshold:.0%}")
        return _finish("PASS", f"可判定预期 {counts['passed']}/{judgeable} 已通过")

    if ptype == "any":
        if counts["passed"]:
            if not base["unmet_items"]:
                return _finish("PASS", f"按 any 规则,{counts['passed']}/{judgeable} 条预期已通过")
            return _finish(
                "PARTIAL_PASS",
                f"按 any 规则,{counts['passed']}/{judgeable} 条预期通过,"
                f"{len(base['unmet_items'])} 条未达标")
        if counts["pending"]:
            return _finish("INCONCLUSIVE",
                           f"按 any 规则暂无预期通过,{counts['pending']} 条未执行或证据不足")
        return _finish("FAIL", f"按 any 规则,{counts['failed']} 条可判定预期断言失败")

    # weighted:按权重汇总,阈值命中且 critical 全通过才算达到;未达标但仍可能达到 → 证据不足。
    total_weight = sum(item["weight"] for item in rows) or 1.0
    passed_weight = sum(item["weight"] for item in rows if item["outcome"] == "passed")
    pending_weight = sum(item["weight"] for item in rows if item["outcome"] == "pending")
    target = policy_config["threshold"]
    critical_failed: list[str] = []
    critical_pending: list[str] = []
    for cid in policy_config["critical"]:
        outcomes = by_id.get(cid) or ["pending"]
        if "failed" in outcomes:
            critical_failed.append(cid)
        elif not all(item == "passed" for item in outcomes):
            critical_pending.append(cid)
    if critical_failed:
        return _finish("FAIL", f"关键预期未通过（{'、'.join(critical_failed)}）")
    if critical_pending:
        return _finish("INCONCLUSIVE",
                       f"关键预期未执行或证据不足（{'、'.join(critical_pending)}）")
    weight_ratio = passed_weight / total_weight
    if weight_ratio + 1e-9 >= target:
        if not base["unmet_items"]:
            return _finish("PASS", f"按 weighted 规则,加权通过率 {weight_ratio:.2%} 达到阈值 {target:.0%}")
        return _finish(
            "PARTIAL_PASS",
            f"按 weighted 规则,加权通过率 {weight_ratio:.2%} 达到阈值 {target:.0%},"
            f"仍有 {len(base['unmet_items'])} 条未达标")
    max_ratio = (passed_weight + pending_weight) / total_weight
    if max_ratio + 1e-9 < target:
        return _finish("FAIL",
                       f"按 weighted 规则,加权通过率 {weight_ratio:.2%} 低于阈值 {target:.0%}")
    return _finish(
        "INCONCLUSIVE",
        f"按 weighted 规则,加权通过率 {weight_ratio:.2%} 暂低于阈值 {target:.0%},"
        f"但仍有未执行预期")
