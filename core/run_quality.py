"""运行质量分:从一次 case-run 的 summary.json 折算"这次跑得有多可判"。

它衡量的是运行质量(执行率、可判定率、预期覆盖、严格断言、跨层执行、证据完整),
不是业务通过率——被测系统可以 FAIL 而本次运行质量仍然高。阻断/不确定用例另计扣分,
让"大部分用例 NEEDS_INPUT / INCONCLUSIVE"的运行分数显著下降。

纯函数输入 summary dict,输出稳定可复算的 JSON;写盘由 write_run_quality 负责。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_EXECUTED_STATUSES = {"PASSED", "FAILED", "INCONCLUSIVE"}
_BLOCKED_STATUSES = {"BLOCKED", "AUTH_REQUIRED", "AUTH_UNCERTAIN", "ENV_ERROR"}
_GATED_STATUSES = {"NEEDS_INPUT", "DEFERRED"}
# 计入"失败用例"的状态:执行失败、被环境/权限阻断、清理失败。
_FAILED_STATUSES = {"FAILED", "ENV_ERROR", "AUTH_REQUIRED", "AUTH_UNCERTAIN",
                    "TIMEOUT", "BLOCKED"}

# 失败归因标签与分类逻辑统一在 core.failure_class(与 executor/断路器同源)。
from core.failure_class import canonical_failure as _canonical_failure

_ATTRIBUTION_LABELS = (
    ("locator", "定位失效"),
    ("assertion", "断言失败"),
    ("environment", "环境问题"),
    ("auth", "登录/权限"),
    ("cleanup", "清理失败"),
    ("other", "其他"),
)

# name, label, weight(可适用时按比例归一)
_DIMENSIONS = (
    ("execution", "执行完成率", 0.20),
    ("judged", "可判定率", 0.25),
    ("expectations", "预期可判定覆盖率", 0.20),
    ("strictness", "严格断言占比", 0.10),
    ("cross_layer", "跨层执行率", 0.15),
    ("evidence", "证据完整率", 0.10),
)

_GRADE_BANDS = ((85.0, "A"), (70.0, "B"), (55.0, "C"))


def _case_id(case: dict, index: int) -> str:
    return str(case.get("case_id") or f"case-{index}")


def _status(case: dict) -> str:
    return str(case.get("status") or "").upper()


def _gate(case: dict) -> dict:
    acceptance = case.get("acceptance") if isinstance(case.get("acceptance"), dict) else {}
    gate = acceptance.get("gate") if isinstance(acceptance.get("gate"), dict) else {}
    return gate


def _layer_entries(case: dict) -> dict[str, dict]:
    layers = case.get("layers") if isinstance(case.get("layers"), dict) else {}
    return {str(name): value for name, value in layers.items()
            if name != "ui" and isinstance(value, dict)}


def _layer_executed(entry: dict) -> bool:
    results = entry.get("results") or []
    return any(str(item.get("status") or "").upper() in _EXECUTED_STATUSES
               for item in results if isinstance(item, dict))


def _judged(case: dict) -> bool:
    gate = _gate(case)
    if gate and int(gate.get("passed") or 0) + int(gate.get("failed") or 0) > 0:
        return True
    # gate 没有可判定行(用例没有预期台账)时,退化为"有门禁断言且技术结论确定"。
    results = ((case.get("acceptance") or {}).get("results") or [])
    return (bool(case.get("strict_oracles"))
            and any(isinstance(row, dict) and row.get("gating", True) for row in results)
            and _status(case) in {"PASSED", "FAILED"})


def _expectation_counts(case: dict) -> tuple[int, int]:
    acceptance = case.get("acceptance") or {}
    ledger = acceptance.get("expectations") if isinstance(acceptance.get("expectations"), dict) else {}
    if ledger:
        return int(ledger.get("total") or 0), int(ledger.get("judgeable") or 0)
    gate = _gate(case)
    return int(gate.get("expectations") or 0), int(gate.get("judgeable") or 0)


def _evidence_ratio(case: dict) -> float:
    evidence = case.get("evidence") if isinstance(case.get("evidence"), dict) else {}
    execution = case.get("execution") if isinstance(case.get("execution"), dict) else {}
    components = [bool(evidence.get("trace")),
                  bool(execution.get("actions_replayed") or execution.get("assertions"))]
    for entry in _layer_entries(case).values():
        if entry:
            components.append(_layer_executed(entry))
    return (sum(1 for item in components if item) / len(components)) if components else 0.0


def _failed_assertions(case: dict) -> list[dict]:
    """门禁断言里明确 passed=false 的行。

    断言结果可能落在 execution.assertions(运行时判定)或 acceptance.results
    (验收判定);只认门禁行,非门禁的观察项失败不代表用例失败。
    """
    execution = case.get("execution") if isinstance(case.get("execution"), dict) else {}
    acceptance = case.get("acceptance") if isinstance(case.get("acceptance"), dict) else {}
    rows = list(execution.get("assertions") or []) + list(acceptance.get("results") or [])
    return [item for item in rows if isinstance(item, dict)
            and item.get("gating", True) and item.get("passed") is False]


def _cleanup_failed(case: dict) -> bool:
    cleanup = case.get("cleanup")
    if not isinstance(cleanup, dict):
        return False
    if str(cleanup.get("status") or "").strip().upper() == "FAILED":
        return True
    residue = cleanup.get("residue")
    if residue is None or isinstance(residue, bool):
        return False
    try:
        return float(residue) > 0
    except (TypeError, ValueError):
        return False


def _is_failed_case(case: dict) -> bool:
    if _cleanup_failed(case):
        return True
    if _status(case) in _FAILED_STATUSES:
        return True
    return str(case.get("verdict") or "").upper() in {"FAIL", "INCONCLUSIVE"}


def _classify_failure(case: dict) -> str:
    """给失败用例归一个主因:清理 > 登录/权限 > 环境 > 定位 > 断言 > 其他。

    主因决定"下一轮该修什么":定位失效要补选择器/绑定,断言失败要看需求口径,
    环境问题要补 profile/网络,互不混淆。归因统一走 ``core.failure_class``,
    与 executor/断路器同源;正则只在结构化状态拿不到时兜底。
    """
    return _canonical_failure(case)


def _locatable(case: dict) -> bool:
    """失败可定位 = 有 trace 现场证据,且能说清失败在哪(原因/错误/失败断言)。"""
    evidence = case.get("evidence") if isinstance(case.get("evidence"), dict) else {}
    if not evidence.get("trace"):
        return False
    execution = case.get("execution") if isinstance(case.get("execution"), dict) else {}
    has_reason = bool(str(case.get("reason") or "").strip()
                      or str(execution.get("error") or "").strip())
    return has_reason or bool(_failed_assertions(case))


def _declared_layers(case: dict) -> set[str]:
    return {str(name) for name in case.get("required_layers") or []
            if str(name) and str(name) != "ui"}


def _layer_coverage(cases: list[dict], name: str) -> dict[str, Any]:
    requested = executed = passed = 0
    for case in cases:
        entries = _layer_entries(case)
        if name in _declared_layers(case) or name in entries:
            requested += 1
        entry = entries.get(name) or {}
        if entry and _layer_executed(entry):
            executed += 1
            if str(entry.get("status") or "").upper() == "PASSED":
                passed += 1
    return {
        "requested": requested,
        "executed": executed,
        "passed": passed,
        "rate": round(executed / requested, 4) if requested else 0.0,
        "pass_rate": round(passed / requested, 4) if requested else 0.0,
    }


def _requirement_facts(cases: list[dict]) -> dict[str, Any]:
    """PRD 条目覆盖:有意执行且有可判定门禁断言的用例才算覆盖该需求。"""
    declared: dict[str, bool] = {}
    for case in cases:
        for req in case.get("requirements") or []:
            req = str(req)
            if not req.strip():
                continue
            covered = (_status(case) in _EXECUTED_STATUSES and _judged(case))
            declared[req] = bool(declared.get(req)) or covered
    total = len(declared)
    covered = sum(1 for value in declared.values() if value)
    uncovered = sorted(req for req, value in declared.items() if not value)
    return {"total": total, "covered": covered,
            "rate": round(covered / total, 4) if total else 0.0,
            "uncovered": uncovered[:20]}


def _coverage_facts(cases: list[dict]) -> dict[str, Any]:
    total = len(cases)
    pages_executed = sum(1 for case in cases if _status(case) in _EXECUTED_STATUSES)
    rules_covered = sum(1 for case in cases if int(case.get("strict_oracles") or 0) > 0)
    return {
        "pages": {"total": total, "executed": pages_executed,
                  "rate": round(pages_executed / total, 4) if total else 0.0},
        "api": _layer_coverage(cases, "api"),
        "db": _layer_coverage(cases, "db"),
        "rules": {"total": total, "covered": rules_covered,
                  "rate": round(rules_covered / total, 4) if total else 0.0},
        # PRD 需求条目覆盖(不再是"有用例+有严格断言"的代理指标)。
        "requirements": _requirement_facts(cases),
    }


def _failure_facts(cases: list[dict]) -> tuple[dict[str, int], dict[str, Any]]:
    attribution = {key: 0 for key, _label in _ATTRIBUTION_LABELS}
    failed = [case for case in cases if _is_failed_case(case)]
    for case in failed:
        attribution[_classify_failure(case)] += 1
    locatable = sum(1 for case in failed if _locatable(case))
    return attribution, {
        "failed_cases": len(failed),
        "locatable": locatable,
        "rate": round(locatable / len(failed), 4) if failed else 0.0,
    }


def _grade(score: float) -> str:
    for threshold, grade in _GRADE_BANDS:
        if score >= threshold:
            return grade
    return "D"


def score_run(summary: dict) -> dict[str, Any]:
    """Compute the deterministic run-quality score (0-100)."""
    summary = summary if isinstance(summary, dict) else {}
    cases = [case for case in summary.get("cases") or [] if isinstance(case, dict)]
    total = len(cases)
    if not total:
        return {
            "schema_version": 1,
            "score": 0.0,
            "grade": "NO_DATA",
            "dimensions": [],
            "penalties": [],
            "facts": {
                "total_cases": 0,
                "coverage": _coverage_facts([]),
                "failure_attribution": {key: 0 for key, _label in _ATTRIBUTION_LABELS},
                "failure_locatable": {"failed_cases": 0, "locatable": 0, "rate": 0.0},
            },
            "findings": ["没有可评分的用例结果"],
        }

    executed = [case for case in cases if _status(case) in _EXECUTED_STATUSES]
    judged = [case for case in executed if _judged(case)]
    strict_total = sum(int(case.get("strict_oracles") or 0) for case in cases)
    weak_total = sum(int(case.get("weak_oracles") or 0) for case in cases)
    exp_total = exp_judgeable = 0
    for case in cases:
        row_total, row_judgeable = _expectation_counts(case)
        exp_total += row_total
        exp_judgeable += row_judgeable

    requested_layers = executed_layers = 0
    for case in cases:
        entries = _layer_entries(case)
        # 声明层(required_layers)与执行层取并集:用例声明了 API/DB 但执行层没出现时,
        # 也必须计入 requested,否则"没执行"会被悄悄统计成"没要求"。
        declared = {str(name) for name in case.get("required_layers") or []
                    if str(name) and str(name) != "ui"}
        for name in declared | set(entries):
            requested_layers += 1
            if _layer_executed(entries.get(name) or {}):
                executed_layers += 1

    evidence_values = [_evidence_ratio(case) for case in executed]

    ratios = {
        "execution": len(executed) / total,
        "judged": (len(judged) / len(executed)) if executed else 0.0,
        "expectations": (exp_judgeable / exp_total) if exp_total else 0.0,
        "strictness": (strict_total / (strict_total + weak_total))
        if (strict_total + weak_total) else 0.0,
        "cross_layer": (executed_layers / requested_layers) if requested_layers else 0.0,
        "evidence": (sum(evidence_values) / len(evidence_values)) if evidence_values else 0.0,
    }
    applicable = {
        "execution": True,
        "judged": bool(executed),
        "expectations": bool(exp_total),
        "strictness": bool(strict_total + weak_total),
        "cross_layer": bool(requested_layers),
        "evidence": bool(executed),
    }

    weight_sum = sum(weight for name, _label, weight in _DIMENSIONS if applicable[name])
    dimensions: list[dict] = []
    weighted = 0.0
    for name, label, weight in _DIMENSIONS:
        if not applicable[name]:
            dimensions.append({"name": name, "label": label, "applicable": False,
                               "weight": 0.0, "ratio": 0.0, "score": 0.0})
            continue
        normalized = weight / weight_sum if weight_sum else 0.0
        value = ratios[name]
        weighted += value * normalized
        dimensions.append({
            "name": name, "label": label, "applicable": True,
            "weight": round(normalized, 4),
            "ratio": round(value, 4),
            "score": round(value * 100, 1),
        })

    penalties: list[dict] = []
    gated = sum(1 for case in cases if _status(case) in _GATED_STATUSES)
    if gated:
        penalties.append({"kind": "needs_input", "label": "未执行/需补充输入",
                          "count": gated, "points": min(gated * 2, 10)})
    blocked = sum(1 for case in cases if _status(case) in _BLOCKED_STATUSES)
    if blocked:
        penalties.append({"kind": "blocked", "label": "环境/权限阻断",
                          "count": blocked, "points": min(blocked * 3, 10)})
    uncertain = sum(1 for case in cases if str(case.get("verdict") or "") == "INCONCLUSIVE")
    if uncertain:
        penalties.append({"kind": "inconclusive", "label": "结论不确定",
                          "count": uncertain, "points": min(uncertain, 5)})
    partial = sum(1 for case in cases if str(case.get("verdict") or "") == "PARTIAL_PASS")
    if partial:
        # 自定义成功规则的"部分通过"不是全绿:达标/未达标项必须人工确认,扣少量分。
        penalties.append({"kind": "partial_pass", "label": "部分通过（PARTIAL_PASS）",
                          "count": partial, "points": min(partial, 5)})
    stability = summary.get("stability") if isinstance(summary.get("stability"), dict) else {}
    flaky_count = int(stability.get("flaky_count") or 0)
    if flaky_count:
        # 多轮结果不一致的用例即使某轮跑绿也不能当稳定通过。
        penalties.append({"kind": "flaky", "label": "结果不稳定(flaky)",
                          "count": flaky_count, "points": min(flaky_count * 3, 10)})
    penalty_points = sum(item["points"] for item in penalties)
    raw = weighted * 100 - penalty_points
    score = round(max(0.0, min(100.0, raw)), 1)

    findings: list[str] = []
    for index, case in enumerate(cases, start=1):
        case_id = _case_id(case, index)
        status = _status(case)
        if status in _GATED_STATUSES:
            findings.append(f"{case_id}: 未执行（{status}）")
        elif status in _BLOCKED_STATUSES:
            findings.append(f"{case_id}: 被执行环境阻断（{status}）")
        if str(case.get("verdict") or "").upper() == "PARTIAL_PASS":
            findings.append(f"{case_id}: 部分通过（PARTIAL_PASS）,未达标项需人工确认")
        for layer, entry in _layer_entries(case).items():
            if not _layer_executed(entry):
                findings.append(
                    f"{case_id}: {layer} 层未执行（{entry.get('status') or 'NO_RESULT'}）")
        if (not _judged(case) and int(case.get("weak_oracles") or 0) > 0):
            findings.append(f"{case_id}: 只有弱断言，不能形成可判定结论")
    missing_trace = sum(1 for case in executed
                        if not (case.get("evidence") or {}).get("trace"))
    if missing_trace:
        findings.append(f"{missing_trace} 条已执行用例缺少 trace 证据")
    if not exp_total:
        findings.append("用例没有预期台账，无法衡量预期覆盖")

    attribution, locatable_facts = _failure_facts(cases)
    coverage_facts = _coverage_facts(cases)
    if coverage_facts["api"]["requested"] and coverage_facts["api"]["rate"] < 1.0:
        findings.append("API 层有请求但未全部执行，接口断言覆盖不足")
    if coverage_facts["db"]["requested"] and coverage_facts["db"]["rate"] < 1.0:
        findings.append("DB 层有请求但未全部执行，数据断言覆盖不足")
    req_facts = coverage_facts.get("requirements") or {}
    if req_facts.get("uncovered"):
        findings.append("PRD 条目未覆盖：" + "、".join(req_facts["uncovered"][:10]))
    if flaky_count:
        flaky_ids = [str(item.get("case_id") or "") for item in stability.get("flaky") or []]
        findings.append(f"结果不稳定(flaky)用例 {flaky_count} 条：" + "、".join(flaky_ids[:10]))

    return {
        "schema_version": 1,
        "score": score,
        "grade": _grade(score),
        "dimensions": dimensions,
        "penalties": penalties,
        "facts": {
            "total_cases": total,
            "executed_cases": len(executed),
            "judged_cases": len(judged),
            "verdicts": {
                "pass": sum(1 for case in cases if case.get("verdict") == "PASS"),
                "fail": sum(1 for case in cases if case.get("verdict") == "FAIL"),
                "inconclusive": uncertain,
                "partial_pass": partial,
                "deferred": sum(1 for case in cases
                                if case.get("verdict") in {"DEFERRED", "BLOCKED"}),
            },
            "strict_oracles": strict_total,
            "weak_oracles": weak_total,
            "expectation_total": exp_total,
            "expectation_judgeable": exp_judgeable,
            "cross_layer_requested": requested_layers,
            "executed_layers": executed_layers,
            "coverage": coverage_facts,
            "failure_attribution": attribution,
            "failure_locatable": locatable_facts,
            "flaky_cases": flaky_count,
        },
        "findings": findings[:20],
    }


def _pct(value: Any) -> str:
    try:
        return f"{float(value or 0.0):.0%}"
    except (TypeError, ValueError):
        return "—"


def _render_markdown(result: dict) -> str:
    lines = [
        "# 运行质量分",
        "",
        f"**运行质量分：{result['score']} / 100（{result['grade']}）**",
        "",
        "> 质量分衡量本次运行的可判定程度与证据完整度，不代表被测系统业务通过率。",
        "",
        "| 维度 | 权重 | 比率 | 得分 |",
        "|---|---:|---:|---:|",
    ]
    for dim in result.get("dimensions") or []:
        if not dim.get("applicable"):
            lines.append(f"| {dim['label']} | — | N/A | — |")
            continue
        lines.append(f"| {dim['label']} | {dim['weight']:.0%} | "
                     f"{dim['ratio']:.0%} | {dim['score']} |")
    if result.get("penalties"):
        lines += ["", "## 扣分", "", "| 类型 | 数量 | 扣分 |", "|---|---:|---:|"]
        for item in result["penalties"]:
            lines.append(f"| {item['label']} | {item['count']} | -{item['points']} |")
    facts = result.get("facts") or {}
    coverage = facts.get("coverage") or {}
    if coverage:
        pages = coverage.get("pages") or {}
        api = coverage.get("api") or {}
        db = coverage.get("db") or {}
        rules = coverage.get("rules") or {}
        lines += [
            "", "## 覆盖率", "",
            "| 维度 | 总量 | 已执行 | 通过 | 覆盖率 | 通过率 |",
            "|---|---:|---:|---:|---:|---:|",
            f"| 页面 | {pages.get('total', 0)} | {pages.get('executed', 0)} | — | "
            f"{_pct(pages.get('rate'))} | — |",
            f"| 接口 | {api.get('requested', 0)} | {api.get('executed', 0)} | "
            f"{api.get('passed', 0)} | {_pct(api.get('rate'))} | {_pct(api.get('pass_rate'))} |",
            f"| 数据库 | {db.get('requested', 0)} | {db.get('executed', 0)} | "
            f"{db.get('passed', 0)} | {_pct(db.get('rate'))} | {_pct(db.get('pass_rate'))} |",
            f"| 规则 | {rules.get('total', 0)} | {rules.get('covered', 0)} | — | "
            f"{_pct(rules.get('rate'))} | — |",
        ]
        requirements = coverage.get("requirements") or {}
        if requirements.get("total"):
            lines.append(
                f"| PRD 条目 | {requirements.get('total', 0)} | "
                f"{requirements.get('covered', 0)} | — | "
                f"{_pct(requirements.get('rate'))} | — |")
    attribution = facts.get("failure_attribution") or {}
    if attribution:
        lines += ["", "## 失败归因", "", "| 类别 | 数量 |", "|---|---:|"]
        for key, label in _ATTRIBUTION_LABELS:
            lines.append(f"| {label} | {int(attribution.get(key) or 0)} |")
    locatable = facts.get("failure_locatable") or {}
    if locatable:
        lines += [
            "", "## 失败可定位率", "",
            f"- 失败用例：{locatable.get('failed_cases', 0)}；"
            f"有现场证据可定位：{locatable.get('locatable', 0)}；"
            f"可定位率：{_pct(locatable.get('rate'))}",
        ]
    if result.get("findings"):
        lines += ["", "## 主要发现", ""]
        lines += [f"- {item}" for item in result["findings"]]
    lines += [
        "",
        f"- 用例总数：{facts.get('total_cases')}；已执行：{facts.get('executed_cases')}；"
        f"可判定：{facts.get('judged_cases')}",
        f"- 严格断言：{facts.get('strict_oracles')}；弱断言：{facts.get('weak_oracles')}",
        f"- 预期覆盖：{facts.get('expectation_judgeable')}/{facts.get('expectation_total')}",
        f"- 跨层执行：{facts.get('executed_layers')}/{facts.get('cross_layer_requested')}",
        "",
    ]
    return "\n".join(lines)


def write_run_quality(run_dir: str | Path) -> dict[str, Any]:
    """Score a completed run directory and write JSON + Markdown next to summary."""
    directory = Path(run_dir)
    summary_path = directory / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    result = score_run(summary)
    (directory / "run_quality.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "run_quality.md").write_text(_render_markdown(result), encoding="utf-8")
    return result
