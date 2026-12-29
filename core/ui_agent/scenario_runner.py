"""场景执行闭环驱动器:把 scenario_execution_drafts 的草稿逐条只读真跑、分别报告。

兑现审计建议 #3 的最后一步——此前 scenario_execution_drafts 只产"可执行草稿"(draft),
没有任何 runner 真正逐条执行并分别报告。本模块补上这一步,且严守铁律:

  · read-only 优先:只执行 state=="draft" 的只读场景;写操作场景(needs_authorization)
    一律**不执行**,只在矩阵里标 SKIPPED_NEEDS_AUTH(与 risk_policy=read_only 双保险)。
  · 不自动晋级 / 不伪造:verdict 直接取自 AgentRuntime.run 的真实判定,本模块不改判。
  · 零业务:只认 scenario_execution_drafts 产出的通用场景 id,不认任何业务词。
  · 异常隔离:单条场景抛错不连累其余(记 ENV_ERROR + reason)。

复用:build_agent_plan(带 oracles 的完整 plan)、AgentRuntime.run(真实执行+判定)。
不新造计划或判定逻辑。
"""
from __future__ import annotations

from core.observability import observe_swallowed

from pathlib import Path
from typing import Any, Callable


def _check_write_gate(draft: dict[str, Any], sid: str, *, allow_write: bool,
                      approval: dict[str, Any] | None) -> dict[str, Any]:
    """写场景闸门:allow_write + 显式审批 + cleanup 契约 + AUTOTEST_ marker,四者齐备才放行。"""
    skip_reason = draft.get("reason") or "写操作场景需显式人审授权,不自动执行"
    if not allow_write or not isinstance(approval, dict):
        return {"status": "skip", "reason": skip_reason, "marker": None, "approval": None}
    approved_by = str(approval.get("approved_by") or "").strip()
    approval_reason = str(approval.get("reason") or "").strip()
    if not approved_by or not approval_reason:
        return {"status": "skip", "reason": skip_reason, "marker": None, "approval": None}
    from core.write_cleanup import cleanup_contract_errors

    errors = cleanup_contract_errors({"risk": "write", "cleanup": draft.get("cleanup")})
    if errors:
        return {"status": "blocked",
                "reason": "写场景 cleanup 契约缺失或不合法:" + ";".join(str(e) for e in errors)[:200],
                "marker": None, "approval": None}
    marker = str(draft.get("marker") or "").strip()
    if not marker:
        from core.marker import make_marker

        marker = make_marker(sid or "scenario")
    if not marker.startswith("AUTOTEST_"):
        return {"status": "blocked", "reason": "写场景 marker 必须以 AUTOTEST_ 开头",
                "marker": None, "approval": None}
    return {"status": "execute", "reason": "",
            "marker": marker,
            "approval": {"approved_by": approved_by, "reason": approval_reason}}


def run_scenarios(
    *,
    page,
    request: Any,
    scenario_drafts: list[dict[str, Any]],
    run_dir: str | Path,
    runtime_factory: Callable[[], Any],
    plan_builder: Callable[[Any], Any] | None = None,
    allow_write: bool = False,
    approval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """逐条执行场景草稿,各产独立证据与判定,汇总覆盖矩阵。

    参数:
      page            : 已登录的 playwright page(调用方在同一 context 建好,复用登录态)。
      request         : AgentTestRequest,携带 url / instruction / role / risk_policy。
      scenario_drafts : scenario_execution_drafts(request) 的产物。
      run_dir         : 本次运行根目录;每场景在 run_dir/scenarios/<sid>/evidence 下独立产证。
      runtime_factory : 无参工厂,返回一个 AgentRuntime(policy/allow_write 由调用方绑定)。
      plan_builder    : 可注入的建计划函数(测试用桩);缺省用 build_agent_plan。
      allow_write     : 是否允许执行写场景(默认 False → 一律 SKIPPED_NEEDS_AUTH)。
      approval        : 写场景显式审批 ``{"approved_by","reason"}``;缺一不可。
                        放行还要求草稿自带合法 cleanup 契约 + AUTOTEST_ marker。

    返回覆盖矩阵 dict。
    """
    root = Path(run_dir)
    scen_dir = root / "scenarios"

    if plan_builder is None:
        from core.agent_test_intake import AgentTestRequest, build_agent_plan

        def plan_builder(instruction: str):  # type: ignore[misc]
            return build_agent_plan(AgentTestRequest(
                url=str(getattr(request, "url", "") or ""),
                instruction=instruction,
                role=str(getattr(request, "role", "default") or "default"),
                risk_policy=str(getattr(request, "risk_policy", "read_only") or "read_only"),
            ))

    rows: list[dict[str, Any]] = []
    for draft in scenario_drafts:
        sid = str(draft.get("scenario") or "")
        title = draft.get("title")
        state = draft.get("state")

        # 写操作场景:默认绝不自动执行,只标记需人审授权;仅当 allow_write + 显式审批 +
        # cleanup 契约 + AUTOTEST_ marker 四者齐备时放行(Phase 2 写场景执行)。
        write_marker: str | None = None
        write_approval: dict[str, Any] | None = None
        if state == "needs_authorization":
            gate = _check_write_gate(draft, sid, allow_write=allow_write, approval=approval)
            if gate["status"] == "skip":
                rows.append({"scenario": sid, "title": title, "verdict": "SKIPPED_NEEDS_AUTH",
                             "executed": False, "reason": gate["reason"]})
                continue
            if gate["status"] == "blocked":
                rows.append({"scenario": sid, "title": title, "verdict": "BLOCKED",
                             "executed": False, "reason": gate["reason"]})
                continue
            write_marker = gate["marker"]
            write_approval = gate["approval"]
        # 建模阶段就失败的草稿:不执行,如实记录。
        elif state == "draft_failed":
            rows.append({"scenario": sid, "title": title, "verdict": "DRAFT_FAILED",
                         "executed": False, "reason": draft.get("reason") or "场景建模失败"})
            continue
        # 缺陷3:场景在当前输入下无法兑现意图(如 not_found 没有查询输入可注入)→ BLOCKED,
        # 绝不降级成能假通过的动作。
        elif state == "blocked":
            rows.append({"scenario": sid, "title": title, "verdict": "BLOCKED",
                         "executed": False, "reason": draft.get("reason") or "场景无法兑现意图"})
            continue
        elif state != "draft":
            rows.append({"scenario": sid, "title": title, "verdict": "SKIPPED_UNKNOWN_STATE",
                         "executed": False, "reason": f"未知草稿状态:{state!r}"})
            continue

        instruction = str(draft.get("instruction") or "")
        evidence_dir = scen_dir / (sid or "scenario") / "evidence"
        try:
            plan = plan_builder(instruction)
            # 缺陷3:场景的**动作**以草稿里经 apply_scenario_mutation 变换后的结构化动作为准,
            # 绝不用 plan_builder 从指令文本重解析的动作顶替——否则场景意图(empty_query 的
            # 空值、not_found 的 AUTOTEST_ 不存在值、reset_filter 的填→查→重置顺序)会丢失。
            draft_actions = list(draft.get("actions") or [])
            if draft_actions and hasattr(plan, "actions"):
                plan.actions = [dict(a) for a in draft_actions]
            # 边界场景的结构化可观察 oracle 由 scenario_execution_drafts 附在草稿上;
            # plan_builder 只从指令文本重建计划,拿不到这些结构化断言,故在此并入计划的
            # oracles(去重),让 empty_query/not_found/reset_filter 真正带着可判断言执行。
            draft_oracles = list(draft.get("oracles") or [])
            if draft_oracles and hasattr(plan, "oracles"):
                existing = list(getattr(plan, "oracles") or [])
                for extra in draft_oracles:
                    if not any(o.get("kind") == extra.get("kind")
                               and str(o.get("value")) == str(extra.get("value"))
                               for o in existing):
                        existing.append(dict(extra))
                plan.oracles = existing
            # 回到场景起点再跑(确定性、只读);goto 失败不阻断,交给 runtime 内部处理。
            try:
                page.goto(getattr(plan, "url", "") or str(getattr(request, "url", "")),
                          wait_until="domcontentloaded", timeout=20000)
            except Exception as exc:
                observe_swallowed("scenario_runner.run_scenarios", exc)
            runtime = runtime_factory()
            execution = runtime.run(page, plan, evidence_dir)
            exec_dict = execution.to_dict() if hasattr(execution, "to_dict") else dict(execution)
            assertions = exec_dict.get("assertions") or []
            row = {
                "scenario": sid,
                "title": title,
                "instruction": instruction,
                "verdict": exec_dict.get("status", "INCONCLUSIVE"),
                "executed": True,
                "assertions": [
                    {"kind": a.get("kind"), "target": a.get("target") or a.get("value"),
                     "expected": a.get("expected"), "actual": a.get("actual"),
                     "passed": a.get("passed")}
                    for a in assertions
                ],
                "assertions_total": len(assertions),
                "assertions_passed": sum(1 for a in assertions if a.get("passed") is True),
                "evidence_dir": str(evidence_dir),
                "error": exec_dict.get("error") or "",
            }
            if write_marker:
                row["marker"] = write_marker
                row["approval"] = write_approval
                row["cleanup"] = draft.get("cleanup")
            rows.append(row)
        except Exception as exc:  # noqa: BLE001  单条场景异常不连累其余
            error_row = {"scenario": sid, "title": title, "verdict": "ENV_ERROR",
                         "executed": True, "instruction": instruction,
                         "evidence_dir": str(evidence_dir), "error": str(exc)[:300]}
            if write_marker:
                error_row["marker"] = write_marker
                error_row["approval"] = write_approval
            rows.append(error_row)

    counts: dict[str, int] = {}
    for row in rows:
        verdict = row.get("verdict") or "UNKNOWN"
        counts[verdict] = counts.get(verdict, 0) + 1
    executed = sum(1 for row in rows if row.get("executed"))
    return {
        "total": len(rows),
        "executed": executed,
        "skipped_needs_auth": sum(1 for r in rows if r.get("verdict") == "SKIPPED_NEEDS_AUTH"),
        "counts": counts,
        "scenarios": rows,
    }
