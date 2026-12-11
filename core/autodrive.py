"""统一 autodrive 编排器（步骤3）：给 url+用例 → 识别断言缺口 → 自动补候选断言 → 诚实判定就绪度。

定位：**规划期编排**，不是浏览器驱动。它把已有四块能力串成一条诚实的流水线：
  1. build_agent_plan      自然语言 → 动作 + 既有 oracle（确定性、离线）
  2. 缺口识别              有动作但无任何可判 oracle / 有未解析预期 → 如实标注，不假装就绪
  3. oracle_autogen        从预期文本补**候选** oracle（status=candidate，绝不自动过闸）
  4. 就绪度判定            READY / NEEDS_ASSERTION / NEEDS_INPUT / BLOCKED

真正的「自己探页面、自己点」自驱仍在 core.ui_agent.runtime.AgentRuntime.run（步骤2 已端到端证实）；
autodrive 是它**上游**的规划编排：先把一份该跑、可判、不臆造的计划备好，再交给 runtime 执行。

铁律：
  - core 零业务：领域文本模式仍只在 workspace/config/oracle_patterns.yaml，本模块只做编排；
  - 诚实：候选断言永远 candidate，绝不混进「可判断言」冒充已判；补不出就报 NEEDS_ASSERTION，
    **绝不伪造 oracle 把缺口填成 READY**（宁可报缺口，也不假就绪）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.agent_test_intake import AgentTestPlan, AgentTestRequest, build_agent_plan, validate_request
from core.oracle_autogen import generate as autogen_generate


# 这些 oracle 种类是「规划期即可判」的确定性断言；user 自然语言派生的其它 kind 也计入可判。
# 判定口径从宽：只要有 kind 且非空即视为「可判断言槽」，真正判不判由 runtime.verify 负责。
@dataclass
class AutoDriveReport:
    readiness: str                                   # READY | NEEDS_ASSERTION | NEEDS_INPUT | BLOCKED
    gap: str = ""                                    # 缺口/阻塞原因的人读说明（READY 时为空）
    actions: list[dict] = field(default_factory=list)
    checkable_oracles: list[dict] = field(default_factory=list)    # 计划自带、可判的 oracle
    candidate_oracles: list[dict] = field(default_factory=list)    # 自动补的、candidate 态、未过闸
    unresolved_expectations: list[str] = field(default_factory=list)
    clarifications: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "readiness": self.readiness,
            "gap": self.gap,
            "actions": list(self.actions),
            "checkable_oracles": list(self.checkable_oracles),
            "candidate_oracles": list(self.candidate_oracles),
            "unresolved_expectations": list(self.unresolved_expectations),
            "clarifications": list(self.clarifications),
        }


def _split_expectation_text(plan: AgentTestPlan) -> str:
    """拼出用于 autogen 的预期文本：source_instruction 里的预期切片 + 未解析行。

    autogen 只从「有确定性锚点的预期」抽候选，抽不出就返回空——这正是诚实缺口识别的依据。
    """
    parts = [plan.source_instruction or ""]
    parts.extend(plan.unresolved_expectations or [])
    return "\n".join(p for p in parts if str(p).strip())


def _is_checkable(oracle: dict) -> bool:
    """一条计划 oracle 是否算「可判」：有非空 kind。空 kind / 纯提示不算。"""
    return bool(str(oracle.get("kind") or "").strip())


def autodrive(request: AgentTestRequest) -> AutoDriveReport:
    """规划期编排：给一条 url+用例，产出诚实就绪度报告。离线、确定性、零业务。"""
    errors = validate_request(request)
    if errors:
        return AutoDriveReport(
            readiness="BLOCKED",
            gap="入参非法：" + "; ".join(item["message"] for item in errors),
        )

    plan = build_agent_plan(request)
    actions = list(plan.actions or [])
    oracles = list(plan.oracles or [])
    checkable = [o for o in oracles if _is_checkable(o)]
    unresolved = list(plan.unresolved_expectations or [])

    # 3) 缺口已在 → 从预期文本补候选断言（只产 candidate，绝不自动过闸）。
    candidates: list[dict] = []
    if not checkable or unresolved:
        for cand in autogen_generate(_split_expectation_text(plan)):
            if cand.get("status") != "candidate":
                cand = {**cand, "status": "candidate"}  # 兜底：输出侧恒 candidate
            candidates.append(cand)

    # 4) 诚实就绪度判定。
    if checkable and not unresolved:
        return AutoDriveReport(
            readiness="READY", gap="", actions=actions,
            checkable_oracles=checkable, candidate_oracles=candidates,
            unresolved_expectations=unresolved, clarifications=list(plan.clarifications or []),
        )
    if unresolved and not checkable:
        return AutoDriveReport(
            readiness="NEEDS_INPUT",
            gap="预期无法解析为可判断言：" + "; ".join(unresolved),
            actions=actions, checkable_oracles=checkable, candidate_oracles=candidates,
            unresolved_expectations=unresolved, clarifications=list(plan.clarifications or []),
        )
    # checkable 与 unresolved 同存，或缺 checkable：仍是断言缺口（有待补齐/待人工确认项）。
    if not checkable:
        gap = "计划有动作但没有任何可判断言（纯导航/无预期措辞）——需补一条确定性断言"
    else:
        gap = "仍有未解析预期，需人工确认或补断言：" + "; ".join(unresolved)
    readiness = "NEEDS_INPUT" if unresolved else "NEEDS_ASSERTION"
    return AutoDriveReport(
        readiness=readiness, gap=gap, actions=actions,
        checkable_oracles=checkable, candidate_oracles=candidates,
        unresolved_expectations=unresolved, clarifications=list(plan.clarifications or []),
    )
