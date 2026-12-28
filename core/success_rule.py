"""二.6 成功规则(success_rule)统一解析与解释。

把"一条用例怎么算过"从散落在 pass_policy / risk / cleanup / 断言严格性里的
隐式规则收拢成一份可解释的结构:

- ``normalize_success_rule(raw)``  统一规则视图(含默认值);
- ``explain_rule(case)``          哪些必须过、权重、临界项、部分通过条件、硬约束;
- ``explain_assertions(case)``    每条断言的来源 / 算子 / 严格性 / 证据要求 /
                                  谁定的 / 为什么 / 判定语义;
- ``explain_case(case)``          汇总(含审批哈希、台账覆盖、业务 Oracle 编译结果);
- ``format_explain_text(report)`` 终端可读文本。

本模块零业务,只做规则解释;判定本身仍由 core.acceptance_gate 负责。
"""
from __future__ import annotations

from typing import Any

from core.acceptance_gate import normalize_pass_policy
from core.business_oracle import compile_business_oracles
from core.case_v2 import content_hash, content_hash_matches
from core.evidence_model import LAYER_AUTHORITY, normalize_assertion, normalize_provenance
from core.expectation_ledger import build_expectation_ledger

STRICT_JUDGMENT = ("严格断言:通过且证据齐 → PROVEN;失败 → UNPROVEN;"
                   "未执行或证据不足 → INCONCLUSIVE")
WEAK_JUDGMENT = "弱断言(contains/exists/observed):不单独判 PASS,只作辅助证据,始终 INCONCLUSIVE"
LAYER_JUDGMENT = ("权威层(db)通过且佐证层(api)一致 → PROVEN;权威层失败或层间不一致 → UNPROVEN;"
                  "缺证据 → INCONCLUSIVE")


def normalize_success_rule(raw: Any) -> dict[str, Any]:
    """返回统一成功规则视图(未声明时给默认 all 语义)。"""
    policy = normalize_pass_policy(raw)
    if policy is None:
        return {
            "declared": False,
            "type": "all",
            "threshold": None,
            "critical": [],
            "weights": {},
            "min_strict_ratio": None,
            "required_evidence": [],
            "block_on_cleanup_fail": True,
        }
    return {
        "declared": True,
        "type": policy["type"],
        "threshold": policy["threshold"],
        "critical": list(policy["critical"]),
        "weights": dict(policy["weights"]),
        "min_strict_ratio": policy.get("min_strict_ratio"),
        "required_evidence": list(policy.get("required_evidence") or []),
        "block_on_cleanup_fail": bool(policy.get("block_on_cleanup_fail", True)),
    }


def _known_assertion_ids(case: dict) -> set[str]:
    ids = {str(item.get("id")) for item in case.get("oracles") or []
           if isinstance(item, dict) and item.get("id")}
    for item in case.get("business_oracles") or []:
        if isinstance(item, dict) and item.get("id"):
            ids.add(str(item["id"]))
    return ids


def explain_rule(case: dict) -> dict[str, Any]:
    """解释用例的成功规则:必须过项、权重、临界项、部分通过条件、硬约束。"""
    case = case or {}
    rule = normalize_success_rule(case.get("pass_policy"))
    ptype = rule["type"]
    threshold = rule["threshold"]
    known = _known_assertion_ids(case)
    oracle_ids = [str(item.get("id")) for item in case.get("oracles") or []
                  if isinstance(item, dict) and item.get("id")]
    critical = list(rule["critical"])
    weights = dict(rule["weights"])

    weighted_items: list[dict] = []
    seen: set[str] = set()
    for oid in oracle_ids + [cid for cid in critical if cid not in oracle_ids]:
        seen.add(oid)
        weighted_items.append({
            "id": oid,
            "weight": float(weights.get(oid, 1.0)),
            "critical": oid in critical,
            "source": "oracle" if oid in oracle_ids else "other",
        })
    weight_sum = sum(item["weight"] for item in weighted_items)

    warnings: list[str] = []
    if not rule["declared"]:
        warnings.append("未声明 pass_policy,走默认 all 规则:全部可判定断言必须通过")
    for cid in critical:
        if cid not in known:
            warnings.append(f"pass_policy.critical 引用了未知断言 id: {cid}")
    for wid in weights:
        if wid not in known:
            warnings.append(f"pass_policy.weights 引用了未知断言 id: {wid}")
    if ptype == "any":
        warnings.append("any 规则在发布门禁被禁止,需显式声明理由(waive)才允许")
    if ptype == "weighted" and weights and abs(weight_sum - 1.0) > 1e-9:
        warnings.append(f"权重和为 {weight_sum:g}(≠1),门禁按归一化比例计算")

    if ptype == "all":
        partial = ["all 规则不产生 PARTIAL_PASS:任一可判定断言失败 → FAIL,"
                   "任一未执行或证据不足 → INCONCLUSIVE,全部通过且可判定覆盖达标 → PASS"]
    elif ptype == "any":
        partial = ["any 规则:至少 1 条可判定断言通过且仍有未达标项 → PARTIAL_PASS"
                   "(发布门禁默认拒收)"]
    else:
        partial = [f"weighted 规则:加权通过率 ≥ {threshold:.0%} 且 critical 全通过,"
                   f"但仍有未达标项 → PARTIAL_PASS"]
    if rule["min_strict_ratio"] is not None:
        partial.append(f"严格通过率(通过/可判定)必须 ≥ {rule['min_strict_ratio']:.0%},"
                       f"否则 PASS/PARTIAL_PASS 降为 FAIL 或 INCONCLUSIVE")
    if rule["required_evidence"]:
        partial.append("缺少必需证据 "
                       f"{'、'.join(rule['required_evidence'])} → INCONCLUSIVE")

    if rule["block_on_cleanup_fail"]:
        cleanup_text = "写用例清理必须 PASSED 且残留=0,否则 FAIL"
    else:
        cleanup_text = ("写用例清理失败/有残留:已显式 block_on_cleanup_fail=false,"
                        "不阻断判定但记 cleanup_waived 审计")
    hard_constraints = [
        cleanup_text,
        "清理证据未核实(缺清理状态或残留数)→ INCONCLUSIVE",
        "弱断言(contains/exists/observed)永不单独判 PASS",
        "零可判定断言或全部未执行 → INCONCLUSIVE",
        "技术结论(ENV_ERROR/BLOCKED/FAILED)是上限,业务结论不能高于它",
    ]

    if ptype == "all":
        summary = "全部可判定断言必须通过(all)" + (
            f",阈值 {threshold:.0%}" if threshold is not None else "")
    elif ptype == "any":
        summary = "任意 1 条可判定断言通过即可(any,发布门禁禁止)"
    else:
        summary = f"加权通过率 ≥ {threshold:.0%} 且 critical 全通过(weighted)"
        if critical:
            summary += f",必须过: {'、'.join(critical)}"

    return {
        "declared": rule["declared"],
        "type": ptype,
        "threshold": threshold,
        "critical": critical,
        "must_pass": list(critical),
        "weights": weights,
        "weighted_items": weighted_items,
        "weight_sum": round(weight_sum, 6),
        "min_strict_ratio": rule["min_strict_ratio"],
        "required_evidence": rule["required_evidence"],
        "block_on_cleanup_fail": rule["block_on_cleanup_fail"],
        "partial_pass_conditions": partial,
        "hard_constraints": hard_constraints,
        "release_gate_allowed": ptype != "any",
        "warnings": warnings,
        "summary": summary,
    }


def _assertion_row(assertion: dict, *, origin: str, judgment: str) -> dict[str, Any]:
    prov = assertion.get("provenance") or {}
    strict = bool(assertion.get("strict"))
    return {
        "id": assertion.get("id"),
        "origin": origin,
        "kind": assertion.get("kind"),
        "layer": assertion.get("layer"),
        "layer_authority": assertion.get("layer_authority")
        or LAYER_AUTHORITY.get(str(assertion.get("layer") or ""), "supporting"),
        "target": assertion.get("target"),
        "operator": assertion.get("operator"),
        "expected": assertion.get("expected"),
        "strict": strict,
        "strength": "严格(可独立判 PASS)" if strict else "弱(仅作辅助证据)",
        "evidence_required": list(assertion.get("evidence_required") or []),
        "provenance": prov,
        "who": str(prov.get("approver") or prov.get("author") or "未署名"),
        "why": str(prov.get("source_quote") or assertion.get("source") or "用例原文"),
        "judgment": judgment,
    }


def explain_assertions(case: dict, *, default_author: str = "") -> list[dict[str, Any]]:
    """逐条解释判定标准:来源 / 算子 / 严格性 / 证据要求 / 谁定的 / 为什么。"""
    case = case or {}
    rows: list[dict[str, Any]] = []
    for oracle in case.get("oracles") or []:
        if not isinstance(oracle, dict) or not oracle.get("id"):
            continue
        assertion = normalize_assertion(oracle, default_author=default_author)
        if assertion.get("source") and not assertion["provenance"].get("source_quote"):
            pass  # 来源原文作为 why 的回退,在 _assertion_row 里处理
        judgment = STRICT_JUDGMENT if assertion["strict"] else WEAK_JUDGMENT
        rows.append(_assertion_row(assertion, origin="oracle", judgment=judgment))

    compiled = compile_business_oracles(case)
    for assertion in compiled["assertions"]:
        prov = normalize_provenance(assertion.get("provenance"), default_author=default_author)
        item = {**assertion, "provenance": prov}
        judgment = LAYER_JUDGMENT if assertion.get("strict") else WEAK_JUDGMENT
        rows.append(_assertion_row(item, origin="business_oracle", judgment=judgment))
    return rows


def explain_case(case: dict, *, default_author: str = "") -> dict[str, Any]:
    """汇总一条用例的判定标准与成功规则。"""
    case = case or {}
    assertions = explain_assertions(case, default_author=default_author)
    rule = explain_rule(case)
    ledger = build_expectation_ledger(case)
    compiled = compile_business_oracles(case)

    approval = case.get("approval") if isinstance(case.get("approval"), dict) else {}
    current_hash = content_hash(case)
    stored_hash = str(approval.get("content_hash") or "")
    hash_match = content_hash_matches(stored_hash, case) if stored_hash else None

    by_layer: dict[str, int] = {}
    for row in assertions:
        layer = str(row.get("layer") or "")
        by_layer[layer] = by_layer.get(layer, 0) + 1
    strict_count = sum(1 for row in assertions if row.get("strict"))
    weak_count = len(assertions) - strict_count

    warnings = list(rule["warnings"])
    for error in compiled["errors"]:
        warnings.append(f"business_oracle 编译失败: {error}")
    if not assertions:
        warnings.append("用例没有任何断言(oracles/business_oracles 均为空)")
    if hash_match is False:
        warnings.append("用例内容已变更(审批 content_hash 与当前不一致),需要重新审批")
    if approval.get("status") == "human_verified" and hash_match is None:
        warnings.append("审批记录缺少 content_hash,无法确认审批对应版本")
    if ledger.get("unresolved"):
        warnings.append(f"台账有 {ledger['unresolved']} 条预期未被断言覆盖(manual/unmatched)")

    summary = (f"用例 {case.get('case_id') or ''}: {rule['summary']};"
               f"断言 {len(assertions)} 条(严格 {strict_count} / 弱 {weak_count});"
               f"台账可判定 {ledger.get('judgeable', 0)}/{ledger.get('total', 0)}")
    return {
        "case_id": str(case.get("case_id") or ""),
        "title": str(case.get("title") or ""),
        "risk": str(case.get("risk") or ""),
        "approval": {
            "status": str(approval.get("status") or ""),
            "reviewer": str(approval.get("reviewer") or ""),
            "approved_at": approval.get("approved_at"),
            "content_hash": stored_hash,
            "current_hash": current_hash,
            "hash_match": hash_match,
        },
        "rule": rule,
        "assertions": assertions,
        "assertion_summary": {
            "total": len(assertions),
            "strict": strict_count,
            "weak": weak_count,
            "by_layer": by_layer,
        },
        "ledger": {
            "total": ledger.get("total", 0),
            "judgeable": ledger.get("judgeable", 0),
            "strict_covered": ledger.get("strict_covered", 0),
            "cross_layer_covered": ledger.get("cross_layer_covered", 0),
            "weak_covered": ledger.get("weak_covered", 0),
            "unresolved": ledger.get("unresolved", 0),
            "by_status": ledger.get("by_status", {}),
        },
        "business_oracles": {
            "count": len(case.get("business_oracles") or [])
            if isinstance(case.get("business_oracles"), list) else 0,
            "compiled_assertions": len(compiled["assertions"]),
            "errors": compiled["errors"],
        },
        "warnings": warnings,
        "summary": summary,
    }


def format_explain_text(report: dict[str, Any]) -> str:
    """把 explain_case 的结果渲染成终端可读中文文本。"""
    lines: list[str] = []
    lines.append(f"用例: {report.get('case_id') or '-'}  {report.get('title') or ''}".rstrip())
    lines.append(f"风险: {report.get('risk') or '-'}")
    approval = report.get("approval") or {}
    if approval.get("status"):
        match = approval.get("hash_match")
        hash_note = "哈希一致" if match is True else "哈希不一致(需重审)" if match is False else "缺哈希"
        lines.append(f"审批: {approval.get('status')} / 复核人 {approval.get('reviewer') or '-'} / {hash_note}")
    rule = report.get("rule") or {}
    lines.append(f"成功规则: {rule.get('summary') or rule.get('type')}")
    if rule.get("threshold") is not None:
        lines.append(f"  阈值: {rule['threshold']:.0%}")
    if rule.get("must_pass"):
        lines.append(f"  必须过(critical): {', '.join(rule['must_pass'])}")
    if rule.get("min_strict_ratio") is not None:
        lines.append(f"  严格通过率下限: {rule['min_strict_ratio']:.0%}")
    if rule.get("required_evidence"):
        lines.append(f"  必需证据: {', '.join(rule['required_evidence'])}")
    lines.append(f"  清理失败阻断: {rule.get('block_on_cleanup_fail')}")
    for text in rule.get("partial_pass_conditions") or []:
        lines.append(f"  部分通过条件: {text}")
    for text in rule.get("hard_constraints") or []:
        lines.append(f"  硬约束: {text}")
    lines.append("断言:")
    for row in report.get("assertions") or []:
        prov = row.get("provenance") or {}
        lines.append(
            f"  - [{row.get('id')}] {row.get('kind')} 算子={row.get('operator')} "
            f"期望={row.get('expected')!r} {row.get('strength')}")
        lines.append(
            f"      证据要求={row.get('evidence_required')} 判定={row.get('judgment')}")
        lines.append(
            f"      谁定的={row.get('who')} 来源={prov.get('origin')} "
            f"依据={row.get('why')!r}")
    ledger = report.get("ledger") or {}
    lines.append(
        f"台账: 预期 {ledger.get('total', 0)} 条, 可判定 {ledger.get('judgeable', 0)} 条, "
        f"状态 {ledger.get('by_status')}")
    for warning in report.get("warnings") or []:
        lines.append(f"警告: {warning}")
    return "\n".join(lines)
