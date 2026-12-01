"""ui_react_planner 插件走共享 _llm 口子 的契约测试。

锁死:ReAct UI 规划器(自驱探页的大脑)不再自带 Anthropic urllib 代码,而是调用共享
`_llm.chat`——换其他模型 key/厂商改 env 即可,无需动插件。

验证点:
  1. UI_PLANNER_LLM=1 且 _llm.chat 返回合法 JSON 对象文本、页面有可操作控件时,plan() 产出
     一个在白名单内的安全动作(action/confidence/reason),证明它吃的是 _llm 的输出。
  2. _llm.chat 返回 None(没配好/网络失败)时,plan() 返回 None(让确定性层接管,不崩)。
  3. UI_PLANNER_LLM 未开时根本不调 _llm(离线铁律),返回 None。
  4. 模型越界(给了删除等危险动作)→ plan() 返回 None(不把危险动作放出去)。

跑:python tests/test_ui_react_planner_llm.py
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
    path = os.path.join(_ROOT, "workspace", "plugins", "ui_react_planner.py")
    if not os.path.isfile(path):
        return None  # 部署本地插件未落盘(新克隆未 init_workspace)→ 让调用方干净跳过
    spec = importlib.util.spec_from_file_location("ws_ui_react_planner_ut", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _skip_if_absent():
    if _load_planner() is None:
        print("test_ui_react_planner_llm: SKIP(workspace/plugins/ui_react_planner.py 未落盘)")
        return True
    return False


if _load_planner() is None:
    try:
        import pytest
        pytestmark = pytest.mark.skip(reason="workspace/plugins/ui_react_planner.py 未落盘(先跑 init_workspace)")
    except Exception:
        pass


_OBS = {"title": "需求列表", "controls": [{"text": "待处理"}], "fields": []}


def test_planner_uses_shared_llm_and_returns_safe_action():
    rp = _load_planner()
    calls = {"n": 0}

    def fake_chat(prompt, **kw):
        calls["n"] += 1
        return '{"action":{"action":"click","text":"待处理"},"confidence":0.7,"reason":"切到待处理"}'

    rp._chat = fake_chat
    os.environ["UI_PLANNER_LLM"] = "1"
    try:
        out = rp.plan(goal="切到待处理", observation=_OBS, history=[])
    finally:
        os.environ.pop("UI_PLANNER_LLM", None)
    assert calls["n"] == 1, "必须经由共享 _llm 口子调用一次"
    assert out is not None
    assert out["action"]["action"] == "click" and out["action"]["text"] == "待处理"
    assert 0.0 <= out["confidence"] <= 1.0


def test_planner_degrades_when_llm_returns_none():
    rp = _load_planner()
    rp._chat = lambda prompt, **kw: None
    os.environ["UI_PLANNER_LLM"] = "1"
    try:
        out = rp.plan(goal="x", observation=_OBS, history=[])
    finally:
        os.environ.pop("UI_PLANNER_LLM", None)
    assert out is None, "口子返回 None → 让确定性层接管"


def test_planner_offline_when_switch_off():
    rp = _load_planner()
    called = {"n": 0}
    rp._chat = lambda prompt, **kw: called.__setitem__("n", called["n"] + 1) or "{}"
    os.environ.pop("UI_PLANNER_LLM", None)
    out = rp.plan(goal="x", observation=_OBS, history=[])
    assert out is None
    assert called["n"] == 0, "开关关时绝不调模型(离线铁律)"


def test_planner_rejects_dangerous_action():
    rp = _load_planner()
    rp._chat = lambda prompt, **kw: '{"action":{"action":"delete","text":"删除"},"confidence":0.9}'
    os.environ["UI_PLANNER_LLM"] = "1"
    try:
        out = rp.plan(goal="x", observation=_OBS, history=[])
    finally:
        os.environ.pop("UI_PLANNER_LLM", None)
    assert out is None, "非白名单危险动作一律不放出"


def main():
    if _skip_if_absent():
        return
    test_planner_uses_shared_llm_and_returns_safe_action()
    test_planner_degrades_when_llm_returns_none()
    test_planner_offline_when_switch_off()
    test_planner_rejects_dangerous_action()
    print("test_ui_react_planner_llm: ALL PASS")


if __name__ == "__main__":
    main()
