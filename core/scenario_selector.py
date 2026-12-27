"""Phase 1 二.2 scenario_selector:risk_score × 覆盖缺口 × 历史缺陷 × 变更影响 → 推荐执行集/回归范围。

  * evaluate_case(case):在 risk_score(含历史缺陷密度)基础上叠加
    覆盖缺口系数(模块缺该场景类型 → ×1.15)与变更影响系数(命中变更 → ×1.3 或自定义权重),
    每个系数都在 reasons / factors 里留下可读明细;
  * select_execution_set(cases, top=..., min_priority=...):按综合分排序输出
    selected / skipped + gate 结论,人工 level 覆盖永远优先;
  * record_risk_override / apply_risk_override:人工 level 覆盖必须填理由与操作人,
    每次覆盖追加写 risk_override_audit.jsonl 审计;
  * risk_gate(selection, require_priority):检查 skipped 中是否还有达到阈值的用例;
  * plan_schedule(cases, workers):按风险排序后再交给 core.case_schedule 分批
    (写用例仍独占批次),返回批次对应原下标。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core import risk_score as rs
from core import scenario_taxonomy as st
from core.case_schedule import schedule as _schedule
from core.observability import observe_swallowed

SCHEMA_VERSION = 1
PRIORITIES = rs.PRIORITIES
DEFAULT_OVERRIDE_AUDIT = ".crosscheck/risk_override_audit.jsonl"
GAP_BOOST_FACTOR = 1.15
CHANGE_FACTOR_DEFAULT = 1.3


def _is_v2(case: Any) -> bool:
    return isinstance(case, dict) and (case.get("schema_version") == 2 or "oracles" in case)


def _scenario_of(case: Any) -> str:
    if isinstance(case, dict):
        return st.infer_scenario_type(case)
    raw = getattr(case, "scenario_type", "") or ""
    return st.normalize_scenario_type(raw) or "positive"


def _gaps_from(matrix: Any) -> set[tuple[str, str]]:
    gaps: set[tuple[str, str]] = set()
    if not matrix:
        return gaps
    if isinstance(matrix, (list, tuple)):
        for gap in matrix:
            if isinstance(gap, dict) and gap.get("module"):
                scenario = st.normalize_scenario_type(gap.get("scenario_type"))
                if scenario:
                    gaps.add((str(gap["module"]), scenario))
        return gaps
    if isinstance(matrix, dict):
        if isinstance(matrix.get("gaps"), (list, tuple)):
            for gap in matrix["gaps"]:
                if isinstance(gap, dict) and gap.get("module"):
                    scenario = st.normalize_scenario_type(gap.get("scenario_type"))
                    if scenario:
                        gaps.add((str(gap["module"]), scenario))
            return gaps
        modules = matrix.get("modules")
        if isinstance(modules, dict):
            for module, info in modules.items():
                if not isinstance(info, dict):
                    continue
                missing = info.get("missing_types")
                if isinstance(missing, (list, tuple)):
                    for scenario in missing:
                        normalized = st.normalize_scenario_type(scenario)
                        if normalized:
                            gaps.add((str(module), normalized))
                else:
                    for scenario, count in (info.get("counts") or {}).items():
                        normalized = st.normalize_scenario_type(scenario)
                        if normalized and not count:
                            gaps.add((str(module), normalized))
    return gaps


def _gap_factor(module: str, scenario: str, matrix: Any) -> tuple[float, str]:
    if not matrix:
        return 1.0, "覆盖缺口: 未提供覆盖矩阵 → ×1.00"
    gaps = _gaps_from(matrix)
    if (module, scenario) in gaps:
        return GAP_BOOST_FACTOR, (
            f"覆盖缺口: 模块 {module} 缺少 {scenario} 场景 → ×{GAP_BOOST_FACTOR:.2f}")
    return 1.0, f"覆盖缺口: 模块 {module} 的 {scenario} 场景已覆盖 → ×1.00"


def _change_factor(case: Any, module: str, case_id: str,
                   change_impact: Any) -> tuple[float, str]:
    if change_impact in (None, "", [], {}):
        return 1.0, "变更影响: 未提供变更范围 → ×1.00"
    if isinstance(change_impact, dict):
        for key in (case_id, module):
            if not key or key not in change_impact:
                continue
            value = change_impact[key]
            if isinstance(value, bool):
                if value:
                    return CHANGE_FACTOR_DEFAULT, (
                        f"变更影响: 命中 {key} → ×{CHANGE_FACTOR_DEFAULT:.2f}")
                return 1.0, f"变更影响: {key} 标记为未变更 → ×1.00"
            if isinstance(value, (int, float)):
                factor = float(value)
                if factor > 0:
                    return factor, f"变更影响: 命中 {key} 权重 {factor:g} → ×{factor:.2f}"
                return 1.0, f"变更影响: {key} 权重非法,按 ×1.00"
            if isinstance(value, dict):
                raw_weight = value.get("weight")
                factor = float(raw_weight) if raw_weight is not None else CHANGE_FACTOR_DEFAULT
                reason = str(value.get("reason") or f"命中变更 {key}")
                if factor > 0:
                    return factor, f"变更影响: {reason} → ×{factor:.2f}"
                return 1.0, f"变更影响: {reason} 权重非法,按 ×1.00"
        return 1.0, "变更影响: 未命中变更范围 → ×1.00"
    if isinstance(change_impact, (list, tuple, set)):
        for token in change_impact:
            name = str(token or "").strip()
            if not name:
                continue
            if name == case_id or name == module or name in module or name in case_id:
                return CHANGE_FACTOR_DEFAULT, (
                    f"变更影响: 命中变更范围 {name} → ×{CHANGE_FACTOR_DEFAULT:.2f}")
        return 1.0, "变更影响: 未命中变更范围 → ×1.00"
    return 1.0, "变更影响: 输入不可识别,按 ×1.00"


def evaluate_case(case: Any, *, module_criticality: dict | None = None,
                  defect_history: dict | None = None, thresholds: dict | None = None,
                  coverage_matrix: Any = None, change_impact: Any = None) -> dict[str, Any]:
    """给单条用例打综合风险分,返回可解释因子明细。"""
    if _is_v2(case):
        risk = rs.score_v2_case(case, module_criticality=module_criticality,
                                defect_history=defect_history, thresholds=thresholds)
    else:
        risk = rs.score_case(case, module_criticality=module_criticality,
                             defect_history=defect_history, thresholds=thresholds)
    case_id = rs._case_id(case)
    module = rs._module(case) or "default"
    scenario = _scenario_of(case)
    gap_factor, gap_reason = _gap_factor(module, scenario, coverage_matrix)
    change_factor, change_reason = _change_factor(case, module, case_id, change_impact)
    base = float(risk["score"])
    score = round(base * gap_factor * change_factor, 2)
    priority = rs.priority_for(score, thresholds)
    level = rs.normalize_priority(rs._level(case))
    effective = level or priority
    reasons = [f"基础风险分: {base:.2f}({risk['priority']})"]
    reasons.extend(str(reason) for reason in risk.get("reasons") or [])
    reasons.extend([gap_reason, change_reason,
                    f"综合得分: {score:.2f} → 建议 {priority}"
                    + (f";人工 level={level} 优先" if level else "")])
    return {
        "case_id": case_id,
        "module": module,
        "scenario_type": scenario,
        "base_score": base,
        "gap_factor": gap_factor,
        "gap_reason": gap_reason,
        "change_factor": change_factor,
        "change_reason": change_reason,
        "score": score,
        "priority": priority,
        "level": level,
        "effective_priority": effective,
        "risk": risk,
        "reasons": reasons,
        "factors": {
            "risk_score": risk.get("factors") or {},
            "gap": {"factor": gap_factor, "reason": gap_reason},
            "change": {"factor": change_factor, "reason": change_reason},
        },
    }


def risk_gate(selection: dict[str, Any], *, require_priority: str = "P1") -> dict[str, Any]:
    """门禁:skipped 中不允许存在 effective_priority 达到 require_priority 的用例。"""
    require = rs.normalize_priority(require_priority)
    if not require:
        raise ValueError(f"require_priority 必须是 {'/'.join(PRIORITIES)}")
    limit = rs._RANK[require]
    missing: list[dict[str, Any]] = []
    for entry in selection.get("skipped") or []:
        effective = rs.normalize_priority(entry.get("effective_priority")) or "P3"
        if rs._RANK[effective] <= limit:
            missing.append({"case_id": entry.get("case_id", ""),
                            "effective_priority": effective,
                            "score": entry.get("score", 0.0)})
    reasons: list[str] = []
    if missing:
        reasons.append(
            f"有 {len(missing)} 条 {require} 及以上用例未进入执行集: "
            + ", ".join(item["case_id"] or "<unknown>" for item in missing))
    return {"passed": not missing, "require_priority": require,
            "missing": missing, "reasons": reasons}


def select_execution_set(cases: Any, *, risk_config: dict | None = None,
                         coverage_matrix: Any = None, change_impact: Any = None,
                         defect_history: dict | None = None, top: int | None = None,
                         min_priority: str | None = None,
                         thresholds: dict | None = None,
                         module_criticality: dict | None = None) -> dict[str, Any]:
    """推荐执行集/回归范围:综合分排序 + top/min_priority 过滤 + gate 结论。"""
    items = list(cases or [])
    config = risk_config if isinstance(risk_config, dict) else {}
    crit = module_criticality if module_criticality is not None \
        else config.get("module_criticality") or {}
    history = defect_history if defect_history is not None \
        else config.get("defect_history") or {}
    matrix = coverage_matrix
    if matrix is None:
        dict_cases = [case for case in items if isinstance(case, dict)]
        matrix = st.coverage_matrix(dict_cases) if dict_cases else None
    evaluated = [
        evaluate_case(case, module_criticality=crit, defect_history=history,
                      thresholds=thresholds, coverage_matrix=matrix,
                      change_impact=change_impact)
        for case in items
    ]
    order = sorted(range(len(evaluated)), key=lambda index: (-evaluated[index]["score"], index))
    wanted_top = rs._validate_top(top)
    minimum = rs._validate_min_priority(min_priority)
    selected_indices: list[int] = []
    for index in order:
        effective = rs.normalize_priority(evaluated[index]["effective_priority"]) or "P3"
        if minimum and rs._RANK[effective] > rs._RANK[minimum]:
            continue
        selected_indices.append(index)
    if wanted_top is not None:
        selected_indices = selected_indices[:wanted_top]
    chosen = set(selected_indices)
    selected = [dict(evaluated[index], index=index, rank=rank + 1, selected=True)
                for rank, index in enumerate(selected_indices)]
    skipped = [dict(evaluated[index], index=index, rank=0, selected=False)
               for index in range(len(evaluated)) if index not in chosen]
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "total": len(items),
        "selected_count": len(selected),
        "selected": selected,
        "skipped": skipped,
    }
    result["gate"] = risk_gate(result, require_priority=minimum or "P0")
    return result


def record_risk_override(case_id: str, *, level: str, reason: str, actor: str,
                         previous_level: str = "", audit_path: str | Path | None = None,
                         now: str | None = None) -> dict[str, Any]:
    """人工 level 覆盖必须填理由与操作人,并追加写审计 JSONL。"""
    normalized = rs.normalize_priority(level)
    if not normalized:
        raise ValueError(f"非法 level: {level!r},允许 {'/'.join(PRIORITIES)}")
    if not str(case_id or "").strip():
        raise ValueError("case_id 不能为空")
    text = str(reason or "").strip()
    if not text:
        raise ValueError("人工 level 覆盖必须填写理由")
    who = str(actor or "").strip()
    if not who:
        raise ValueError("人工 level 覆盖必须记录操作人")
    record = {
        "ts": now or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "action": "risk_override",
        "case_id": str(case_id).strip(),
        "level": normalized,
        "previous_level": rs.normalize_priority(previous_level) or str(previous_level or ""),
        "reason": text,
        "actor": who,
    }
    target = Path(audit_path) if audit_path else Path(DEFAULT_OVERRIDE_AUDIT)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def read_risk_overrides(audit_path: str | Path | None = None) -> list[dict[str, Any]]:
    target = Path(audit_path) if audit_path else Path(DEFAULT_OVERRIDE_AUDIT)
    if not target.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except ValueError as exc:
            observe_swallowed("scenario_selector.read_overrides", exc)
            continue
        if isinstance(data, dict):
            entries.append(data)
    return entries


def apply_risk_override(case: Any, *, level: str, reason: str, actor: str,
                        audit_path: str | Path | None = None,
                        now: str | None = None) -> dict[str, Any]:
    """把人工 level 写回用例(优先于 risk_score 建议),同时留审计记录。"""
    case_id = rs._case_id(case)
    previous = rs.normalize_priority(rs._level(case)) or ""
    record = record_risk_override(case_id, level=level, reason=reason, actor=actor,
                                  previous_level=previous, audit_path=audit_path, now=now)
    override = {"level": record["level"], "reason": record["reason"],
                "actor": record["actor"], "ts": record["ts"]}
    if isinstance(case, dict):
        case["level"] = record["level"]
        case["level_override"] = override
    else:
        setattr(case, "level", record["level"])
        setattr(case, "level_override", override)
    return {"case_id": case_id, "level": record["level"],
            "previous": previous, "audit": record}


def plan_schedule(cases: Any, *, workers: int = 1, risk_config: dict | None = None,
                  coverage_matrix: Any = None, change_impact: Any = None,
                  defect_history: dict | None = None,
                  thresholds: dict | None = None) -> dict[str, Any]:
    """按风险分排序后交给 case_schedule 分批(写用例仍独占批次),返回原下标批次。"""
    items = list(cases or [])
    selection = select_execution_set(
        items, risk_config=risk_config, coverage_matrix=coverage_matrix,
        change_impact=change_impact, defect_history=defect_history,
        thresholds=thresholds)
    ordered_indices = [entry["index"] for entry in selection["selected"]]
    ordered_cases = [items[index] for index in ordered_indices]
    batches = _schedule(ordered_cases, workers=workers)
    mapped = [[ordered_indices[index] for index in batch] for batch in batches]
    risk = {entry["case_id"]: {
        "score": entry["score"], "priority": entry["priority"],
        "effective_priority": entry["effective_priority"]}
        for entry in selection["selected"]}
    return {"order": ordered_indices, "batches": mapped, "risk": risk}
