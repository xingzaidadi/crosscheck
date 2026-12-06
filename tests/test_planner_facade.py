"""PlannerFacade(ReAct 优先、确定性兜底)单元测试。

锁死:
  1. 无 react provider 时,façade.decide 与确定性 ObservationPlanner 结果一致(零行为漂移)。
  2. 确定性层 blocked 但 react 给出安全 grounded 动作 → façade 返回 explore(source=react-provider)。
  3. react 也无能为力 → 保留确定性 blocked。
  4. state.pending_actions 正确透传。

跑:python tests/test_planner_facade.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_agent.planner import ObservationPlanner  # noqa: E402
from core.ui_agent.planner_facade import PlannerFacade  # noqa: E402


def _obs(controls=None, body="页面", url="https://demo.test/p", tables=0, rows=None, fields=None):
    return {"url": url, "title": "t", "body_text": body,
            "controls": controls or [], "fields": fields or [],
            "tables": tables, "rows": rows or [], "headings": []}


def test_no_provider_matches_deterministic():
    actions = [{"action": "reach", "target": "待处理"}]
    obs = _obs(controls=[{"text": "待处理", "role": "tab"}])
    facade = PlannerFacade("切到待处理", list(actions), react_provider=None)
    det = ObservationPlanner("切到待处理", list(actions)).decide(obs)
    fd = facade.decide(obs)
    assert fd.kind == det.kind, f"façade({fd.kind}) 应与确定性({det.kind})一致"


def test_react_fills_in_when_deterministic_blocks():
    # 构造一个确定性层会 blocked 的局面:pending 动作目标在页面上完全无对应控件/正文。
    actions = [{"action": "click", "text": "风控审批入口"}]
    obs = _obs(controls=[{"text": "会员档案", "role": "button"}])  # 与目标无任何词重合
    # 先确认确定性层确实 blocked(否则本测试没意义)
    det = ObservationPlanner("打开风控审批入口", list(actions)).decide(obs)
    assert det.kind == "blocked", f"预期确定性层 blocked,实际 {det.kind}"

    # react provider 给一个 grounded 的安全动作(点页面上真实存在的"会员档案")
    def react(**ctx):
        return {"action": {"action": "click", "text": "会员档案"}, "confidence": 0.7,
                "reason": "语义上风控审批挂在会员档案页"}

    facade = PlannerFacade("打开风控审批入口", list(actions), react_provider=react)
    fd = facade.decide(obs)
    assert fd.kind == "explore", f"react 补位应给 explore,实际 {fd.kind}"
    assert fd.source == "react-provider"
    assert fd.action["text"] == "会员档案"


def test_react_hallucination_keeps_deterministic_blocked():
    actions = [{"action": "click", "text": "风控审批入口"}]
    obs = _obs(controls=[{"text": "会员档案", "role": "button"}])

    def react(**ctx):  # 幻觉:点页面上不存在的控件 → ReactLoop grounding 挡下
        return {"action": {"action": "click", "text": "根本不存在"}, "confidence": 0.9, "reason": "乱点"}

    facade = PlannerFacade("打开风控审批入口", list(actions), react_provider=react)
    fd = facade.decide(obs)
    assert fd.kind == "blocked", f"react 幻觉应被挡、保留确定性 blocked,实际 {fd.kind}"


def test_pending_actions_surface():
    actions = [{"action": "reach", "target": "X"}]
    facade = PlannerFacade("到 X", list(actions), react_provider=None)
    assert facade.state.pending_actions and facade.state.pending_actions[0]["target"] == "X"


def main():
    test_no_provider_matches_deterministic()
    test_react_fills_in_when_deterministic_blocks()
    test_react_hallucination_keeps_deterministic_blocked()
    test_pending_actions_surface()
    print("test_planner_facade: ALL PASS")


if __name__ == "__main__":
    main()
