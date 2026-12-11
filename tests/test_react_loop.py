"""ReAct 自主探索循环(core/ui_agent/react_loop.py)单元测试。

锁死 P1 大脑的安全与闭环行为(不接真网络、用假 provider 驱动):
  1. 合法 grounded 动作 → act,原样透传,source=react-provider
  2. observe 动作 → verify
  3. done 动作 → complete(ReAct 从不自判 PASS/FAIL,交断言层)
  4. 幻觉控件(页面上没有的 text)→ blocked(grounding 挡下)
  5. 危险/带 selector 的动作 → blocked(白名单+禁 selector 挡下)
  6. 不在白名单的动作(如 delete)→ blocked
  7. 无 provider → blocked(source="" → 调用方回退确定性层)
  8. 步数预算耗尽 → blocked
  9. 连续停滞 → blocked
 10. action_grounded_in 对填值 label / open_first_record 的 grounding 判据

跑:python tests/test_react_loop.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_agent.react_loop import ReactLoop, action_grounded_in  # noqa: E402


def _obs(controls=None, fields=None, *, url="https://demo.test/list", body="需求列表页",
         tables=0, rows=None, title="需求管理"):
    return {
        "url": url,
        "title": title,
        "body_text": body,
        "controls": controls or [],
        "fields": fields or [],
        "tables": tables,
        "rows": rows or [],
        "headings": [],
    }


def _provider(proposal):
    """一个固定返回某 proposal 的假 ReAct provider(callable 契约)。"""
    def _plan(**ctx):
        return proposal
    return _plan


def test_grounded_click_flows_through():
    obs = _obs(controls=[{"text": "待处理"}, {"text": "查询"}])
    loop = ReactLoop("切到待处理并查询", provider=_provider(
        {"action": {"action": "click", "text": "待处理"}, "confidence": 0.9, "reason": "切换状态"}))
    d = loop.decide(obs)
    assert d.kind == "act", d.kind
    assert d.action["action"] == "click" and d.action["text"] == "待处理"
    assert d.source == "react-provider"


def test_observe_maps_to_verify():
    obs = _obs(controls=[{"text": "待处理"}])
    loop = ReactLoop("看看页面", provider=_provider(
        {"action": {"action": "observe"}, "confidence": 0.3, "reason": "再看"}))
    assert loop.decide(obs).kind == "verify"


def test_done_maps_to_complete():
    obs = _obs(controls=[{"text": "待处理"}])
    loop = ReactLoop("目标达成", provider=_provider(
        {"action": {"action": "done"}, "confidence": 0.8, "reason": "到了"}))
    d = loop.decide(obs)
    assert d.kind == "complete" and d.source == "react-provider"


def test_hallucinated_control_blocked():
    obs = _obs(controls=[{"text": "待处理"}])
    loop = ReactLoop("点一个不存在的按钮", provider=_provider(
        {"action": {"action": "click", "text": "根本不存在的按钮"}, "confidence": 0.9, "reason": "乱点"}))
    d = loop.decide(obs)
    assert d.kind == "blocked", f"幻觉控件必须被 grounding 挡下,实际 {d.kind}"


def test_selector_action_blocked():
    obs = _obs(controls=[{"text": "待处理"}])
    # normalize_proposal 会因非白名单字段 selector 直接清空 → 无可用动作 → blocked
    loop = ReactLoop("带 selector", provider=_provider(
        {"action": {"action": "click", "text": "待处理", "selector": "#x"}, "confidence": 0.9, "reason": "x"}))
    d = loop.decide(obs)
    assert d.kind == "blocked", f"带 selector 的动作必须被挡,实际 {d.kind}"


def test_non_whitelisted_action_blocked():
    obs = _obs(controls=[{"text": "删除"}])
    # delete 不在 SAFE_ACTION_FIELDS/白名单,normalize 或白名单会挡下
    loop = ReactLoop("删除", provider=_provider(
        {"action": {"action": "delete", "text": "删除"}, "confidence": 0.9, "reason": "危险"}))
    d = loop.decide(obs)
    assert d.kind == "blocked", f"非白名单动作必须被挡,实际 {d.kind}"


def test_no_provider_blocks_for_fallback():
    loop = ReactLoop("无 provider", provider=None)
    d = loop.decide(_obs(controls=[{"text": "待处理"}]))
    assert d.kind == "blocked" and d.source == "", "无 provider 应 blocked 且 source 空(回退确定性层)"


def test_step_budget_exhausted_blocks():
    obs = _obs(controls=[{"text": "待处理"}])
    loop = ReactLoop("预算", provider=_provider(
        {"action": {"action": "click", "text": "待处理"}, "confidence": 0.9, "reason": "x"}), max_steps=2)
    # 走满 2 步
    loop.record({"action": "click", "text": "待处理"})
    loop.record({"action": "click", "text": "待处理"})
    d = loop.decide(obs)
    assert d.kind == "blocked" and "budget" in d.reason, f"步数预算耗尽应 blocked,实际 {d.kind}/{d.reason}"


def test_stagnation_blocks():
    obs = _obs(controls=[{"text": "待处理"}])
    loop = ReactLoop("停滞", provider=_provider(
        {"action": {"action": "click", "text": "待处理"}, "confidence": 0.9, "reason": "x"}))
    # 同一观察连喂 4 次(指纹不变)→ 第 4 次 stagnant_rounds>=3 → blocked
    last = None
    for _ in range(4):
        last = loop.decide(obs)
    assert last.kind == "blocked" and "did not change" in last.reason, f"停滞应 blocked,实际 {last.kind}"


def test_action_grounded_in_judgements():
    obs = _obs(controls=[{"text": "待处理"}],
               fields=[{"label": "需求名称"}], tables=1)
    # 填值 label 命中字段 → grounded
    assert action_grounded_in({"action": "text", "label": "需求名称", "value": "x"}, obs)
    # 填值 label 不命中 → 不 grounded
    assert not action_grounded_in({"action": "text", "label": "不存在字段", "value": "x"}, obs)
    # open_first_record 需有表格 → 有表格 grounded
    assert action_grounded_in({"action": "open_first_record"}, obs)
    assert not action_grounded_in({"action": "open_first_record"}, _obs(tables=0, rows=[]))
    # observe / done 恒 grounded
    assert action_grounded_in({"action": "observe"}, obs)
    assert action_grounded_in({"action": "done"}, obs)
    # 语义等价:控件叫"查询",动作写"检索" → grounded(复用 semantic.equivalent)
    assert action_grounded_in({"action": "click", "text": "检索"},
                              _obs(controls=[{"text": "查询"}]))


def main():
    test_grounded_click_flows_through()
    test_observe_maps_to_verify()
    test_done_maps_to_complete()
    test_hallucinated_control_blocked()
    test_selector_action_blocked()
    test_non_whitelisted_action_blocked()
    test_no_provider_blocks_for_fallback()
    test_step_budget_exhausted_blocks()
    test_stagnation_blocks()
    test_action_grounded_in_judgements()
    print("test_react_loop: ALL PASS")


if __name__ == "__main__":
    main()
