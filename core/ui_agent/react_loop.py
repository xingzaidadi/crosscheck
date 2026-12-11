"""ReAct 驱动的自主 UI 探索循环(P1 新增,零业务、默认走可选 provider)。

这是审计里指出的真缺口的补齐:现有 ObservationPlanner 是"正则先把动作解析好、LLM 只在
弱匹配时消歧一个既定 desired_action";而真正的『给自然语言→agent 自己看页面→自己决定下一步』
需要一个 ReAct 闭环——观察(Observe)→思考(Reason,交 LLM)→行动(Act)→再观察,直到目标
达成或判定走不通。本模块就是这个闭环的**核心驱动**,它:

  1. 只负责"下一步选什么动作":把 (自然语言目标 + 当前实时观察 + 历史动作) 交给已注册的
     ``ui_react_planner`` provider(默认未注册→返回 None→调用方回退确定性 ObservationPlanner,
     离线/零成本/可复现铁律不破)。
  2. **不信任** LLM 的原始输出:复用现有 provider.normalize_proposal + SAFE_PROVIDER_ACTIONS
     把动作过一遍白名单,再用 _action_grounded_in 校验"动作指向的控件/字段真的在当前观察里"
     (杜绝幻觉控件),危险写操作一律拒。LLM 只提议动作,**从不**当裁判判 PASS/FAIL。
  3. 自带步数预算与停滞检测:避免 LLM 绕圈烧 token——连续多轮观察指纹不变 → blocked;
     步数超预算 → blocked;LLM 主动给 {"action":"done"} → complete(交回确定性断言层判定)。

安全边界与现有 planner 完全一致(同一套 SAFE_PROVIDER_ACTIONS / 禁 selector·xpath·js /
禁危险写),所以即便模型乱答也点不出格、更判不出假绿。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.ui_agent.provider import (
    SAFE_PROVIDER_ACTIONS,
    invoke_planner,
    normalize_proposal,
)
from core.ui_agent.semantic import equivalent


def _control_name(control: dict[str, Any]) -> str:
    return str(control.get("text") or control.get("label") or control.get("name") or "").strip()


def _observation_fingerprint(observation: dict[str, Any]) -> str:
    """当前页面的稳定指纹:URL + 正文前缀 + 可见控件名。用于停滞检测(连续不变=绕圈)。"""
    return "|".join([
        str(observation.get("url") or ""),
        str(observation.get("body_text") or "")[:1000],
        ",".join(_control_name(item) for item in observation.get("controls") or []),
    ])


def action_grounded_in(action: dict[str, Any], observation: dict[str, Any]) -> bool:
    """动作指向的控件/字段是否真实存在于当前观察里(杜绝 LLM 幻觉出不存在的控件)。

    与 planner._provider_action_is_safe 同源的 grounding 判据,但独立出来供 ReAct 复用:
      - observe / done                : 恒允许(纯观察 / 收尾信号)
      - open_first_record             : 必须当前有表格或行记录
      - go_to_page                    : 目标页码须出现在某个可见控件名里
      - press                         : 只允许安全按键(enter/escape/tab/方向键)
      - text/number/textarea/...(填值) : label 须匹配某个可见字段的 label/name
      - click/hover(等默认)          : text 须精确或语义等价某个可见控件名
    任一不满足 → False(调用方丢弃该提议,回退确定性层或判 blocked)。
    """
    kind = str(action.get("action") or "")
    # 任何带 selector/xpath/javascript 的提议一律拒(与现有闸同口径)。
    if action.get("selector") or action.get("xpath") or action.get("javascript"):
        return False
    if kind in {"observe", "done"}:
        return True
    if kind == "open_first_record":
        return bool(observation.get("tables") or observation.get("rows"))
    if kind == "go_to_page":
        target = str(action.get("page") or "")
        return bool(target and any(
            target in _control_name(item) for item in observation.get("controls") or []
        ))
    if kind == "press":
        return str(action.get("key") or "").lower() in {"enter", "escape", "tab", "arrowdown", "arrowup"}
    if kind in {"text", "number", "textarea", "select", "search_select", "date"}:
        label = str(action.get("label") or "")
        if not label:
            return False
        return any(
            label in str(field.get("label") or "") or label in str(field.get("name") or "")
            for field in observation.get("fields") or []
        )
    # 默认(click/hover 等):目标文字须命中某个可见控件(精确或语义等价)。
    target = str(action.get("text") or action.get("label") or "")
    if not target:
        return False
    for item in observation.get("controls") or []:
        name = _control_name(item)
        if name and (target == name or equivalent(target, name)):
            return True
    return False


@dataclass
class ReactDecision:
    kind: str  # "act" | "verify" | "complete" | "blocked"
    action: dict[str, Any] | None
    reason: str
    confidence: float
    source: str = ""  # "react-provider" 表示由 LLM ReAct 规划器给出


@dataclass
class ReactState:
    goal: str
    max_steps: int = 12
    steps: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)
    last_fingerprint: str = ""
    stagnant_rounds: int = 0


class ReactLoop:
    """自主 ReAct 规划循环驱动。不自己驱动浏览器——由调用方(runtime)负责执行动作并回传
    下一次 observation;本类只做"看当前观察→(问 LLM)决定下一步→做安全校验"。

    provider: 已注册的 ui_react_planner(函数或带 .plan 的对象),契约:
        provider(goal=..., observation=..., history=[...]) -> {"action": {...},
                 "confidence": float, "reason": str} 或 None。
      为 None 时本循环恒返回 blocked(source=""),调用方应回退确定性 ObservationPlanner。
    """

    def __init__(self, goal: str, provider=None, *, max_steps: int = 12):
        self.state = ReactState(goal=goal, max_steps=max_steps)
        self.provider = provider

    def _update_stagnation(self, observation: dict[str, Any]) -> None:
        fingerprint = _observation_fingerprint(observation)
        if fingerprint == self.state.last_fingerprint:
            self.state.stagnant_rounds += 1
        else:
            self.state.stagnant_rounds = 0
            self.state.last_fingerprint = fingerprint

    def decide(self, observation: dict[str, Any]) -> ReactDecision:
        self._update_stagnation(observation)
        if self.state.steps >= self.state.max_steps:
            return ReactDecision("blocked", None,
                                 "reached ReAct step budget without completing the goal", 1.0)
        if self.state.stagnant_rounds >= 3:
            return ReactDecision("blocked", None,
                                 "page state did not change after bounded ReAct exploration", 1.0)
        if self.provider is None:
            # 无 LLM 规划器:交回调用方回退确定性层(不自行瞎走)。
            return ReactDecision("blocked", None,
                                 "no ReAct provider registered; fall back to deterministic planner", 0.0)
        try:
            raw = invoke_planner(
                self.provider,
                goal=self.state.goal,
                observation=dict(observation),
                history=list(self.state.history),
            )
        except Exception:  # noqa: BLE001  provider 异常不炸,回退确定性层
            return ReactDecision("blocked", None, "ReAct provider raised; falling back", 0.0)
        proposal = normalize_proposal(raw or {})
        action = proposal.get("action") if isinstance(proposal, dict) else None
        if not isinstance(action, dict):
            return ReactDecision("blocked", None, "ReAct provider returned no usable action", 0.0)
        kind = str(action.get("action") or "")
        # LLM 主动收尾:交回确定性断言层做最终判定(ReAct 从不自己判 PASS/FAIL)。
        if kind == "done":
            return ReactDecision("complete", None,
                                 str(proposal.get("reason") or "planner signalled goal complete"),
                                 float(proposal.get("confidence") or 0.6), source="react-provider")
        # 白名单 + grounding 双校验:动作类型须安全,且指向的控件/字段真的在当前观察里。
        if kind not in SAFE_PROVIDER_ACTIONS:
            return ReactDecision("blocked", None,
                                 f"ReAct action {kind!r} is outside the safe action set", 0.0)
        if not action_grounded_in(action, observation):
            return ReactDecision("blocked", None,
                                 "ReAct action does not ground to any visible control/field", 0.0)
        decision = ReactDecision(
            "verify" if kind == "observe" else "act",
            dict(action),
            str(proposal.get("reason") or "ReAct planner selected a safe, grounded action"),
            float(proposal.get("confidence") or 0.6),
            source="react-provider",
        )
        return decision

    def record(self, action: dict[str, Any], *, outcome: str = "ok") -> None:
        """执行完一步后登记到历史,供下一轮 LLM 参考(它据此知道已经做过什么、别重复)。"""
        self.state.steps += 1
        self.state.history.append({"action": dict(action or {}), "outcome": str(outcome)})
