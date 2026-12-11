"""ui_planner 插件走共享 _llm 口子 的契约测试。

ui_planner 是 AgentRuntime 里『确定性网关弱匹配时才问一次』的语义桥(PlannerFacade 的
deterministic.resolver),过去自带一份 Anthropic urllib 代码。本测试锁死它已改走共享
`_llm.chat`——于是「换其他模型 key/厂商」对它也只改 env,不动本文件。

验证点:
  1. UI_PLANNER_LLM=1 且 _llm.chat 返回合法 JSON、页面有可选控件时,plan() 产出一个白名单内
     的安全动作(action/confidence/reason),证明它吃的是 _llm 的输出。
  2. _llm.chat 返回 None(没配好/网络失败)时,plan() 返回 None(回退确定性,不崩)。
  3. UI_PLANNER_LLM 未开时根本不调 _llm(离线铁律),返回 None。
  4. 模型越界(删除等危险动作)→ plan() 返回 None。

跑:python tests/test_ui_planner_llm.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)


def _load_planner():
    path = os.path.join(_ROOT, "workspace", "plugins", "ui_planner.py")
    if not os.path.isfile(path):
        return None  # 部署本地插件未落盘 → 调用方干净跳过
    spec = importlib.util.spec_from_file_location("ws_ui_planner_ut", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _skip_if_absent():
    if _load_planner() is None:
        print("test_ui_planner_llm: SKIP(workspace/plugins/ui_planner.py 未落盘)")
        return True
    return False


if _load_planner() is None:
    try:
        import pytest
        pytestmark = pytest.mark.skip(reason="workspace/plugins/ui_planner.py 未落盘(先跑 init_workspace)")
    except Exception:
        pass


_OBS = {"controls": [{"text": "订单管理"}], "fields": []}


def test_planner_uses_shared_llm_and_returns_safe_action():
    up = _load_planner()
    calls = {"n": 0}

    def fake_chat(prompt, **kw):
        calls["n"] += 1
        return '{"action":{"action":"click","text":"订单管理"},"confidence":0.7,"reason":"进入订单"}'

    up._chat = fake_chat
    os.environ["UI_PLANNER_LLM"] = "1"
    try:
        out = up.plan(instruction="打开订单管理", desired_action={"action": "reach"},
                      observation=_OBS)
    finally:
        os.environ.pop("UI_PLANNER_LLM", None)
    assert calls["n"] == 1, "必须经由共享 _llm 口子调用一次"
    assert out is not None and out["action"]["action"] == "click"
    assert out["action"]["text"] == "订单管理"


def test_planner_degrades_when_llm_returns_none():
    up = _load_planner()
    up._chat = lambda prompt, **kw: None
    os.environ["UI_PLANNER_LLM"] = "1"
    try:
        out = up.plan(instruction="x", desired_action={}, observation=_OBS)
    finally:
        os.environ.pop("UI_PLANNER_LLM", None)
    assert out is None


def test_planner_offline_when_switch_off():
    up = _load_planner()
    called = {"n": 0}
    up._chat = lambda prompt, **kw: called.__setitem__("n", called["n"] + 1) or "{}"
    os.environ.pop("UI_PLANNER_LLM", None)
    out = up.plan(instruction="x", desired_action={}, observation=_OBS)
    assert out is None
    assert called["n"] == 0, "开关关时绝不调模型"


def test_planner_rejects_dangerous_action():
    up = _load_planner()
    up._chat = lambda prompt, **kw: '{"action":{"action":"delete","text":"删除"},"confidence":0.9}'
    os.environ["UI_PLANNER_LLM"] = "1"
    try:
        out = up.plan(instruction="x", desired_action={}, observation=_OBS)
    finally:
        os.environ.pop("UI_PLANNER_LLM", None)
    assert out is None


def main():
    if _skip_if_absent():
        return
    test_planner_uses_shared_llm_and_returns_safe_action()
    test_planner_degrades_when_llm_returns_none()
    test_planner_offline_when_switch_off()
    test_planner_rejects_dangerous_action()
    print("test_ui_planner_llm: ALL PASS")


if __name__ == "__main__":
    main()
