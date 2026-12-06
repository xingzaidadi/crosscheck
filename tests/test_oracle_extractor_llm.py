"""oracle_extractor 插件走共享 _llm 口子 的契约测试。

锁死:LLM-backed 断言抽取器不再自带一份 Anthropic urllib 代码,而是调用共享
`_llm.chat`——于是「换其他模型 key/厂商」改 env 即可,无需动插件。

验证点:
  1. ORACLE_LLM=1 且 _llm.chat 返回合法 JSON 数组文本时,extractor 产出结构化候选
     (subject/operator/layer 合法、status=candidate),证明它吃的是 _llm 的输出。
  2. _llm.chat 返回 None(没配好/网络失败)时,extractor 返回 [](降级,不崩)。
  3. ORACLE_LLM 未开时,根本不调 _llm(离线铁律),返回 []。

用假 _llm.chat 注入(monkeypatch 模块属性),离线可复现、不真连网。
跑:python tests/test_oracle_extractor_llm.py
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


def _load_extractor():
    path = os.path.join(_ROOT, "workspace", "plugins", "oracle_extractor.py")
    if not os.path.isfile(path):
        return None  # 部署本地插件未落盘(新克隆未 init_workspace)→ 让调用方干净跳过
    spec = importlib.util.spec_from_file_location("ws_oracle_extractor_ut", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _skip_if_absent():
    if _load_extractor() is None:
        print("test_oracle_extractor_llm: SKIP(workspace/plugins/oracle_extractor.py 未落盘)")
        return True
    return False


if _load_extractor() is None:
    try:
        import pytest
        pytestmark = pytest.mark.skip(reason="workspace/plugins/oracle_extractor.py 未落盘(先跑 init_workspace)")
    except Exception:
        pass


def test_extractor_uses_shared_llm_and_parses_candidates():
    ox = _load_extractor()
    calls = {"n": 0}

    def fake_chat(prompt, **kw):
        calls["n"] += 1
        return '[{"layer":"api","subject":"data.code","operator":"equals","expected":200}]'

    ox._chat = fake_chat  # 把插件对共享口子的引用换成假的
    os.environ["ORACLE_LLM"] = "1"
    try:
        out = ox.extract(expected_text="返回 code=200", case_id="UT1")
    finally:
        os.environ.pop("ORACLE_LLM", None)
    assert calls["n"] == 1, "必须经由共享 _llm 口子调用一次"
    assert len(out) == 1, out
    c = out[0]
    assert c["layer"] == "api" and c["subject"] == "data.code"
    assert c["operator"] == "equals" and c["expected"] == 200
    assert c["status"] == "candidate", "插件产物一律候选态"


def test_extractor_degrades_when_llm_returns_none():
    ox = _load_extractor()
    ox._chat = lambda prompt, **kw: None  # 口子没配好/网络失败
    os.environ["ORACLE_LLM"] = "1"
    try:
        out = ox.extract(expected_text="返回 code=200", case_id="UT2")
    finally:
        os.environ.pop("ORACLE_LLM", None)
    assert out == [], "口子返回 None → 降级空候选,不崩"


def test_extractor_offline_when_switch_off():
    ox = _load_extractor()
    called = {"n": 0}
    ox._chat = lambda prompt, **kw: called.__setitem__("n", called["n"] + 1) or "[]"
    os.environ.pop("ORACLE_LLM", None)  # 总开关关
    out = ox.extract(expected_text="x", case_id="UT3")
    assert out == []
    assert called["n"] == 0, "开关关时绝不调模型(离线铁律)"


def main():
    if _skip_if_absent():
        return
    test_extractor_uses_shared_llm_and_parses_candidates()
    test_extractor_degrades_when_llm_returns_none()
    test_extractor_offline_when_switch_off()
    print("test_oracle_extractor_llm: ALL PASS")


if __name__ == "__main__":
    main()
