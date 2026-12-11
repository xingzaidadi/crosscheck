"""spec_reviewer 插件走共享 _llm 口子 的契约测试。

spec_reviewer 是 CP-1' 语义复核器(档位B),过去自带一份 Anthropic urllib 代码。本测试锁死它已
改走共享 `_llm.chat`——于是「换其他模型 key/厂商」对它也只改 env,不动本文件。

验证点:
  1. SPEC_LLM=1 且 _llm.chat 返回合法 JSON 时,review() 产出一份候选复核结果(tier=llm,
     status 归一为 semantic_ok/needs_human_review,confidence=0.5),证明它吃的是 _llm 的输出。
  2. _llm.chat 返回 None(没配好/网络失败)时,review() 返回 None(降级档位A,不崩)。
  3. SPEC_LLM 未开时根本不调 _llm(离线铁律),返回 None。
  4. 模型输出非法(非 JSON)时,review() 返回 None。

跑:python tests/test_spec_reviewer_llm.py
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


def _load_reviewer():
    path = os.path.join(_ROOT, "workspace", "plugins", "spec_reviewer.py")
    if not os.path.isfile(path):
        return None  # 部署本地插件未落盘 → 调用方干净跳过
    spec = importlib.util.spec_from_file_location("ws_spec_reviewer_ut", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _skip_if_absent():
    if _load_reviewer() is None:
        print("test_spec_reviewer_llm: SKIP(workspace/plugins/spec_reviewer.py 未落盘)")
        return True
    return False


if _load_reviewer() is None:
    try:
        import pytest
        pytestmark = pytest.mark.skip(reason="workspace/plugins/spec_reviewer.py 未落盘(先跑 init_workspace)")
    except Exception:
        pass


_CTX = {"case_id": "TC01", "title": "下单", "steps": "提交订单", "expected": "下单成功",
        "ui": {}, "request": {}, "endpoints": [], "assertions": {}}


def test_reviewer_uses_shared_llm_and_returns_candidate():
    sr = _load_reviewer()
    calls = {"n": 0}

    def fake_chat(prompt, **kw):
        calls["n"] += 1
        return '{"status":"semantic_ok","faithful":true,"reasons":["下单=提交订单"],"semantic_gaps":[]}'

    sr._chat = fake_chat
    os.environ["SPEC_LLM"] = "1"
    try:
        out = sr.review(**_CTX)
    finally:
        os.environ.pop("SPEC_LLM", None)
    assert calls["n"] == 1, "必须经由共享 _llm 口子调用一次"
    assert out is not None
    assert out["tier"] == "llm" and out["confidence"] == 0.5
    assert out["status"] == "semantic_ok" and out["faithful"] is True


def test_reviewer_normalizes_unknown_status():
    sr = _load_reviewer()
    sr._chat = lambda prompt, **kw: '{"status":"whatever","faithful":false,"reasons":["漏了步骤"]}'
    os.environ["SPEC_LLM"] = "1"
    try:
        out = sr.review(**_CTX)
    finally:
        os.environ.pop("SPEC_LLM", None)
    assert out["status"] == "needs_human_review" and out["faithful"] is False


def test_reviewer_degrades_when_llm_returns_none():
    sr = _load_reviewer()
    sr._chat = lambda prompt, **kw: None
    os.environ["SPEC_LLM"] = "1"
    try:
        out = sr.review(**_CTX)
    finally:
        os.environ.pop("SPEC_LLM", None)
    assert out is None


def test_reviewer_offline_when_switch_off():
    sr = _load_reviewer()
    called = {"n": 0}
    sr._chat = lambda prompt, **kw: called.__setitem__("n", called["n"] + 1) or "{}"
    os.environ.pop("SPEC_LLM", None)
    out = sr.review(**_CTX)
    assert out is None
    assert called["n"] == 0, "开关关时绝不调模型"


def test_reviewer_degrades_on_invalid_json():
    sr = _load_reviewer()
    sr._chat = lambda prompt, **kw: "not json at all"
    os.environ["SPEC_LLM"] = "1"
    try:
        out = sr.review(**_CTX)
    finally:
        os.environ.pop("SPEC_LLM", None)
    assert out is None


def main():
    if _skip_if_absent():
        return
    test_reviewer_uses_shared_llm_and_returns_candidate()
    test_reviewer_normalizes_unknown_status()
    test_reviewer_degrades_when_llm_returns_none()
    test_reviewer_offline_when_switch_off()
    test_reviewer_degrades_on_invalid_json()
    print("test_spec_reviewer_llm: ALL PASS")


if __name__ == "__main__":
    main()
