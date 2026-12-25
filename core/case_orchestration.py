"""Use-case-first planning and coverage accounting for UI Agent runs."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from core.agent_test_intake import (AgentTestRequest, build_agent_plan,
                                    normalize_expected_text)
from core.case_source import RawCase
from core.clarification_lists import assumptions_from_items
from core.risk_score import select_indices
from core.suite_plan import classify_case


@dataclass
class CasePlan:
    case_id: str
    title: str
    source_row: int
    priority: str
    required_layers: list[str]
    instruction: str
    plan: dict[str, Any]
    source_refs: list[str]
    role: str = ""
    test_data: str = ""
    risk: str = ""
    risk_score: dict[str, Any] | None = None
    risk_priority: str = ""
    clarification_list: list[dict[str, Any]] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# 可见性动词:"页面显示 A001" 里真正要观察的是动词**后面**的 A001,
# 不是前面的"页面"。改写规则与 agent_test_intake.normalize_expected_text 共用,
# 保证报告里的 instruction 和实际编译出的断言同源。


def _instruction(case: RawCase) -> str:
    steps = case.steps_text.strip()
    expected = normalize_expected_text(case.expected_text.strip())
    if expected:
        return f"{steps}；确认{expected}" if steps else f"确认{expected}"
    return steps or case.name


def _case_id(case: RawCase) -> str:
    value = str(case.case_id or "").strip()
    if value:
        return value
    return "case-" + hashlib.sha256((case.name or "").encode()).hexdigest()[:8]


_TAB_HINT = re.compile(r"(待测算|已完成|手工测算|全部)\s*页签")


def _precondition_steps(case: RawCase) -> str:
    """前置条件写明"处于某页签"时,补一步页签切换,否则按钮在该页签下不可见。"""
    match = _TAB_HINT.search(case.preconditions or "")
    if not match:
        return ""
    tab = match.group(1)
    if tab in (case.steps_text or ""):
        return ""
    return f"切换到「{tab}」页签\n"


def build_case_plans(cases: list[RawCase], url: str, source_manifest: dict[str, Any] | None = None,
                     *, risk_policy: str | None = None, allow_write: bool | None = None,
                     write_scope: str | None = None,
                     module_criticality: dict | None = None,
                     defect_history: dict | None = None,
                     thresholds: dict | None = None,
                     top: int | None = None,
                     min_priority: str | None = None) -> list[CasePlan]:
    from core.write_policy import effective_write_policy

    # 默认放开写(与 CLI 入口同一套语义);显式 read_only/allow_write=False 才关闭。
    risk_policy, allow_write, write_scope = effective_write_policy(
        risk_policy, allow_write, write_scope)
    refs = [str(item.get("path")) for item in (source_manifest or {}).get("sources", [])
            if item.get("status") == "INDEXED"]
    classified_rows = [
        classify_case(case, module_criticality=module_criticality,
                      defect_history=defect_history, thresholds=thresholds)
        for case in cases
    ]
    if top is not None or min_priority:
        risks = [row["risk_score"] for row in classified_rows]
        kept = select_indices(list(cases), risks, top=top, min_priority=min_priority)
    else:
        kept = list(range(len(cases)))
    plans: list[CasePlan] = []
    for index in kept:
        case = cases[index]
        classified = classified_rows[index]
        instruction = _instruction(case)
        steps_text = _precondition_steps(case) + case.steps_text.strip()
        # 两栏原文一起交给编译器:动作只从步骤来,断言只从预期来。
        # 写授权必须在这里就带上:否则写用例会在规划阶段被补一条 write_scope
        # 澄清,整条用例还没开浏览器就判 NEEDS_INPUT(报告里表现为"未执行")。
        request = AgentTestRequest(url=url, instruction=instruction,
                                   steps=steps_text,
                                   expected=case.expected_text.strip(),
                                   role=case.role or "default",
                                   risk_policy=risk_policy, allow_write=allow_write,
                                   write_scope=write_scope)
        plan = build_agent_plan(request).to_dict()
        case_id = _case_id(case)
        clarification_list = list(plan.get("clarification_list") or [])
        assumptions = list(plan.get("assumptions") or assumptions_from_items(clarification_list))
        plans.append(CasePlan(case_id=case_id, title=case.name, source_row=case.row,
                              priority=case.level or "P2",
                              required_layers=list(classified.get("required_layers") or ["ui"]),
                              instruction=instruction, plan=plan, source_refs=refs,
                              role=case.role, test_data=case.test_data, risk=case.risk,
                              risk_score=classified.get("risk_score"),
                              risk_priority=str(classified.get("risk_priority") or ""),
                              clarification_list=clarification_list,
                              assumptions=assumptions))
    return plans


def enrich_from_sources(plans: list[CasePlan], source_manifest: dict[str, Any] | None) -> dict[str, Any]:
    """Find likely missing coverage using evidence signals, without inventing cases."""
    case_text = "\n".join(f"{item.title}\n{item.instruction}" for item in plans).lower()
    signals = sorted({signal for source in (source_manifest or {}).get("sources", [])
                      for signal in source.get("signals", [])})
    expectations = {
        "authorization": ("权限", "角色", "越权", "permission", "role"),
        "state_machine": ("状态", "审批", "流转", "state", "status"),
        "validation": ("必填", "校验", "长度", "边界", "required", "validation"),
        "database": ("数据库", "落库", "数据一致", "sql", "table"),
        "api_contract": ("接口", "响应", "请求", "api", "http"),
        "async": ("异步", "消息", "队列", "event", "mq"),
    }
    gaps = []
    for signal in signals:
        terms = expectations.get(signal, ())
        if terms and not any(term in case_text for term in terms):
            gaps.append({"signal": signal, "status": "POTENTIAL_GAP",
                         "reason": "supporting material contains this risk, but no supplied case mentions it"})
    return {"signals": signals, "potential_case_gaps": gaps}


def coverage_report(plans: list[CasePlan], results: list[dict[str, Any]] | None = None,
                    source_manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    result_map = {str(item.get("case_id")): item for item in (results or [])}
    rows = []
    for item in plans:
        result = result_map.get(item.case_id, {})
        execution = result.get("execution") or {}
        rows.append({
            "case_id": item.case_id, "title": item.title, "priority": item.priority,
            "required_layers": item.required_layers,
            "role": item.role, "test_data": item.test_data, "risk": item.risk,
            "ui_actions": len(item.plan.get("actions") or []),
            "ui_oracles": len(item.plan.get("oracles") or []),
            "assumptions": list(item.assumptions or item.plan.get("assumptions") or []),
            "unresolved_expectations": item.plan.get("unresolved_expectations") or [],
            "status": result.get("status", "PLANNED"),
            "evidence": execution.get("evidence") or [],
            "source_refs": item.source_refs,
        })
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {"schema_version": 1, "case_count": len(rows), "status_counts": counts,
            "rows": rows, "not_covered": [row["case_id"] for row in rows if row["status"] == "PLANNED"],
            "evidence_analysis": enrich_from_sources(plans, source_manifest)}


# agent 运行状态 → 报告判定(与 case_execution._VERDICT 同口径)。
_VERDICT = {"PASSED": "PASS", "FAILED": "FAIL", "INCONCLUSIVE": "INCONCLUSIVE",
            "BLOCKED": "BLOCKED", "ENV_ERROR": "ENV_ERROR", "NEEDS_INPUT": "DEFERRED",
            "AUTH_REQUIRED": "BLOCKED", "AUTH_UNCERTAIN": "BLOCKED"}


def _action_row(row: dict[str, Any]) -> dict[str, Any]:
    action = row.get("action") if isinstance(row.get("action"), dict) else {
        "action": str(row.get("action") or "")}
    return {
        "action": str(action.get("action") or ""),
        "target": str(action.get("target") or action.get("text") or action.get("url") or ""),
        "ok": row.get("ok"),
        "error": str(row.get("error") or ""),
    }


def plan_report_case(item: CasePlan, raw: RawCase, result: dict[str, Any], *,
                     trace_rel: str = "",
                     evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    """一次散文用例的 agent 运行 → summary.json 的用例行。

    与 --compiled 的 ``to_report_case`` 保持同构,这样 ``render_summary`` 对两条
    执行链都能出同一份 HTML 报告;未执行(NEEDS_INPUT)绝不能渲染成 PASS。
    """
    status = str(result.get("status") or "INCONCLUSIVE")
    verdict = _VERDICT.get(status, "INCONCLUSIVE")
    execution = dict(result.get("execution") or {})
    assertions = [dict(row) for row in execution.get("assertions") or []
                  if isinstance(row, dict)]
    actions = [_action_row(row) for row in execution.get("actions") or []
               if isinstance(row, dict)]
    unresolved = [str(text) for text in (item.plan.get("unresolved_expectations") or [])]
    oracles = [dict(row) for row in (item.plan.get("oracles") or []) if isinstance(row, dict)]
    total = len(oracles) + len(unresolved)
    covered = len(assertions)
    run_evidence = dict(evidence or {})
    if trace_rel:
        run_evidence.setdefault("trace", trace_rel)
    if not run_evidence.get("trace"):
        # 与 to_report_case 同款回填:证据清单里已含 trace 时据此补上,
        # 否则 run_quality 会把已跑完的用例算成“缺少 trace 证据”。
        run_evidence["trace"] = next(
            (str(path) for path in run_evidence.get("data") or []
             if str(path).endswith("trace.json")), "")
    # 故障层归因:与 to_report_case 同口径,仅失败/证据不足/环境错误时给出。
    fault_layer = None
    if verdict in {"FAIL", "INCONCLUSIVE", "ENV_ERROR"}:
        from core.case_execution import fault_layer_evidence
        from core.fault_layer_classifier import classify_failure
        fault_layer = classify_failure(fault_layer_evidence(result))
    return {
        "case_id": item.case_id,
        "title": item.title,
        "verdict": verdict,
        "status": status,
        "reason": str(execution.get("error") or ""),
        "risk": item.risk,
        "source_module": raw.module,
        "source_preconditions": raw.preconditions,
        "source_steps": raw.steps_text,
        "source_expected": raw.expected_text,
        "execution": {
            "technical_verdict": _VERDICT.get(str(execution.get("status") or status),
                                              "INCONCLUSIVE"),
            "actions_replayed": actions,
            "duration_s": execution.get("duration_s") or 0,
            "error": str(execution.get("error") or ""),
        },
        "acceptance": {
            "verdict": verdict,
            # 门禁覆盖率:有没有至少一条可判断言真实执行过。
            "coverage": 1.0 if assertions else 0.0,
            "results": assertions,
            "unresolved": unresolved,
            "expectations": {
                "total": total,
                "covered": covered,
                "judgeable": len(oracles),
                "unresolved": len(unresolved),
                "coverage": round(min(1.0, covered / total), 3) if total else 0.0,
            },
            "capability_demand": [],
        },
        "evidence": run_evidence,
        # 已执行断言的严格/弱口径:与 --compiled 行同构,run_quality 与
        # --min-strict-ratio 都能直接按声明计数,不必再猜。
        "strict_oracles": sum(1 for row in assertions if row.get("gating", True)),
        "weak_oracles": sum(1 for row in assertions if not row.get("gating", True)),
        # 增量 C:假设列表与结构化三清单直接进报告/plan。
        "assumptions": list(item.assumptions or item.plan.get("assumptions") or []),
        "clarifications": list(item.clarification_list or item.plan.get("clarification_list") or []),
        # 散文用例没有 v2 traceability 字段:保留同名键,报告/评分按空列表处理。
        "requirements": list(getattr(raw, "requirements", []) or []),
        # 写用例清理核对(执行前/后残留计数);只读用例为 None。
        "cleanup": dict(result["cleanup"]) if isinstance(result.get("cleanup"), dict) else None,
        # 故障层归因(主故障层/证据链/置信度);非失败结论时为 None。
        "fault_layer": fault_layer,
        # 步骤检查点(与 --compiled 行同构);散文链路步骤无 checkpoint 时为 None。
        "step_checkpoints": (dict(result["step_checkpoints"])
                             if isinstance(result.get("step_checkpoints"), dict) else None),
        # 用例声明的执行层(计划里的 required_layers):与 layers 实际执行对账。
        "required_layers": list(item.required_layers or ["ui"]),
        # 跨层判定(UI/API/DB 各自的 PASSED/FAILED/NEEDS_CONFIG 与明细)原样带进报告,
        # 否则 summary 只剩 UI 断言,看不出接口/库校验是否真的执行。
        "layers": dict(result.get("layers") or {}),
        "agent_run_id": str(result.get("run_id") or ""),
        "report_dir": str(result.get("report_dir") or ""),
    }
