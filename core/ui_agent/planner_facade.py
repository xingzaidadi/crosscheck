"""统一规划façade:ReAct(LLM 自主)优先、确定性 ObservationPlanner 兜底(P1 接线)。

目的:让 runtime 的执行主体(观察→校验→执行→导航核验→证据)**一字不改**,只把"下一步
选什么"这件事,从"纯确定性 planner"升级为"先问 ReAct 大脑、问不到再退确定性层"。这样既
兑现用户诉求(给自然语言就自己探页面、自己点),又保住离线/零成本/可复现铁律(ReAct provider
默认未注册/未开 → 全程走确定性层,行为与改造前完全一致)。

façade 暴露与 ObservationPlanner 完全相同的四个接口,runtime 无需区分底层是谁:
    .state                      —— 复用确定性 planner 的 state(pending_actions 等)
    .decide(obs, assertions_passed=False) -> PlannerDecision
    .mark_success(PlannerDecision)
    .mark_blocked(decision, obs) -> bool

决策优先级(每一步):
  1. 若 ReAct 可用(provider 已注册)且本轮未判定"ReAct 走不通":调 ReactLoop.decide。
     - act/verify/complete 且动作安全 grounded → 直接用(转成 PlannerDecision,source=react-provider)。
     - ReAct blocked(幻觉/越界/停滞/预算/收尾不明)→ 本轮**回退**确定性 planner.decide,
       让既有的网关/同义/导航退伍逻辑接管(ReAct 不行时不拖累既有能力)。
  2. ReAct 不可用 → 直接用确定性 planner.decide(与改造前一致)。

安全不降级:ReAct 的动作已在 ReactLoop 内过 SAFE_PROVIDER_ACTIONS + grounding;runtime 随后
还会再过 risk_policy.assess_action。LLM 只提议动作,判定仍由确定性断言层做,绝不假通过。
"""
from __future__ import annotations

from typing import Any

from core.ui_agent.planner import ObservationPlanner, PlannerDecision
from core.ui_agent.react_loop import ReactLoop


def _react_provider():
    """取已注册的 ReAct 规划器(workspace/plugins/ui_react_planner.py);没有则 None。"""
    from core.registry import get
    return get("ui_react_planner", "default")


class PlannerFacade:
    """ReAct 优先、确定性兜底的规划façade。接口与 ObservationPlanner 对齐。"""

    def __init__(self, instruction: str, actions: list[dict[str, Any]], *,
                 resolver=None, react_provider=None, max_steps: int = 12,
                 allow_write: bool = False):
        self.deterministic = ObservationPlanner(instruction, actions, resolver=resolver,
                                                allow_write=allow_write)
        provider = react_provider if react_provider is not None else _react_provider()
        self.react = ReactLoop(instruction, provider=provider, max_steps=max_steps) if provider else None
        self._last_source = ""  # 记录上一步决策来源,供 mark_success/mark_blocked 正确路由

    @property
    def state(self):
        # runtime 只读 state.pending_actions 判"是否还有目标";以确定性 planner 的 state 为准。
        return self.deterministic.state

    def decide(self, observation: dict[str, Any], *, assertions_passed: bool = False) -> PlannerDecision:
        # 还有既定 pending 动作时,仍以确定性 planner 为主干(它带导航退伍/幂等/同义网关等
        # 成熟逻辑);ReAct 只在确定性层判 blocked 时补位,避免双脑互相打架。
        det = self.deterministic.decide(observation, assertions_passed=assertions_passed)
        if det.kind != "blocked" or self.react is None:
            self._last_source = det.source or "deterministic"
            return det
        # 确定性层走不通 → 问 ReAct 大脑能否给一条安全 grounded 的下一步。
        rd = self.react.decide(observation)
        if rd.kind in {"act", "verify"} and rd.action:
            self._last_source = "react-provider"
            desired = self.deterministic.state.pending_actions[0] \
                if self.deterministic.state.pending_actions else None
            return PlannerDecision(
                kind="explore" if rd.kind == "act" else "verify",
                action=dict(rd.action),
                reason=rd.reason,
                confidence=rd.confidence,
                desired_action=desired,
                source="react-provider",
            )
        # ReAct 也没辙 → 保留确定性层的 blocked(交 runtime 的 mark_blocked 退伍逻辑)。
        self._last_source = det.source or "deterministic"
        return det

    def mark_success(self, decision: PlannerDecision) -> None:
        if decision.source == "react-provider" and self.react is not None:
            # ReAct 步:登记到 ReAct 历史(供下一轮 LLM 参考),并把对应的既定 pending 动作
            # 视为推进(若该步解决了队首目标)。保守起见只记历史+推进队首,不乱动确定性状态机。
            self.react.record(decision.action or {}, outcome="ok")
            desired = decision.desired_action
            if desired and self.deterministic.state.pending_actions \
                    and desired == self.deterministic.state.pending_actions[0]:
                self.deterministic.state.completed_actions.append(
                    self.deterministic.state.pending_actions.pop(0))
            return
        self.deterministic.mark_success(decision)

    def mark_blocked(self, decision: PlannerDecision, observation: dict[str, Any]) -> bool:
        # 退伍逻辑属确定性层(导航已到达则放行)。ReAct 步被 block 不触发退伍。
        return self.deterministic.mark_blocked(decision, observation)
