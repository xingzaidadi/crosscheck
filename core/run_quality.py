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
    if gate:
        return int(gate.get("passed") or 0) + int(gate.get("failed") or 0) > 0
    # 旧报告没有 gate 时,退化为"有门禁断言且技术结论确定"。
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
            "facts": {"total_cases": 0},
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
                "deferred": sum(1 for case in cases
                                if case.get("verdict") in {"DEFERRED", "BLOCKED"}),
            },
            "strict_oracles": strict_total,
            "weak_oracles": weak_total,
            "expectation_total": exp_total,
            "expectation_judgeable": exp_judgeable,
            "cross_layer_requested": requested_layers,
            "executed_layers": executed_layers,
        },
        "findings": findings[:20],
    }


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
    if result.get("findings"):
        lines += ["", "## 主要发现", ""]
        lines += [f"- {item}" for item in result["findings"]]
    facts = result.get("facts") or {}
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
