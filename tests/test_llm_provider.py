"""共享 LLM provider 口子(_llm)单元测试 —— 让「换其他模型 key/厂商」无需改插件代码。

锁死「口子」的能力契约:
  1. provider 形态可切换:LLM_PROVIDER=anthropic(默认)走 /v1/messages;=openai 走
     /chat/completions,各自正确组装 payload/headers、正确解析响应文本。
  2. 端点/模型/key 全由 env 驱动:换厂商/换 key = 改 env,不动代码。
  3. 鉴权头按形态正确放置(anthropic: x-api-key;openai: Authorization: Bearer)。
  4. 网络调用被注入(不真连网):用假 transport 验证「组装什么、怎么解析」,离线可复现。
  5. 缺 base_url → 返回 None(让上层降级确定性,不崩)。

跑:python tests/test_llm_provider.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import importlib.util

_PLUGIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "workspace", "plugins", "_llm.py")


def _load_llm_or_skip():
    """部署本地插件(.gitignore 的 workspace/plugins/_llm.py)缺失时干净跳过。

    新克隆尚未 `python scripts/init_workspace.py <ws>` 时该文件不存在——此时跳过而非
    报错,保证 run_tests.py(returncode==0 即通过)与 pytest 下均不假失败。模板本身
    已跟踪为 templates/_llm.example.py,由 test_init_workspace_llm_template.py 守其落盘。
    """
    if not os.path.isfile(_PLUGIN):
        return None
    spec = importlib.util.spec_from_file_location("ws_llm_undertest", _PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_llm = _load_llm_or_skip()

if _llm is None:
    # pytest 下:插件未落盘则整文件跳过(非失败);run_tests.py 下由 main() 短路跳过。
    try:
        import pytest
        pytestmark = pytest.mark.skip(reason="workspace/plugins/_llm.py 未落盘(先跑 init_workspace)")
    except Exception:
        pass


def _env(**kw):
    """返回一个只含指定键的 env dict 供注入(不污染真实 os.environ)。"""
    base = {k: "" for k in ("LLM_PROVIDER", "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL",
                            "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "LLM_MODEL",
                            "ANTHROPIC_CUSTOM_MODEL_OPTION",
                            "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL",
                            "ANTHROPIC_CUSTOM_HEADERS")}
    base.update(kw)
    return base


def test_anthropic_shape_assembles_messages_endpoint_and_parses():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["url"] = url
        captured["data"] = data
        captured["headers"] = headers
        # 模拟 anthropic /v1/messages 响应形态
        return {"content": [{"type": "text", "text": "HELLO-A"}]}

    out = _llm.chat("ping", max_tokens=100,
                    env=_env(LLM_PROVIDER="anthropic",
                             ANTHROPIC_BASE_URL="http://gw.test/anthropic",
                             LLM_MODEL="m-1"),
                    transport=fake_transport)
    assert out == "HELLO-A", out
    assert captured["url"] == "http://gw.test/anthropic/v1/messages", captured["url"]
    assert captured["data"]["model"] == "m-1"
    assert captured["data"]["messages"][0]["content"] == "ping"
    # anthropic 形态必须带版本头
    assert captured["headers"].get("anthropic-version")


def test_openai_shape_assembles_chat_completions_and_parses():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["url"] = url
        captured["data"] = data
        captured["headers"] = headers
        return {"choices": [{"message": {"content": "HELLO-O"}}]}

    out = _llm.chat("ping", max_tokens=100,
                    env=_env(LLM_PROVIDER="openai",
                             OPENAI_BASE_URL="http://gw.test/v1",
                             OPENAI_API_KEY="sk-xyz",
                             LLM_MODEL="gpt-x"),
                    transport=fake_transport)
    assert out == "HELLO-O", out
    assert captured["url"] == "http://gw.test/v1/chat/completions", captured["url"]
    assert captured["data"]["model"] == "gpt-x"
    # openai 形态鉴权头为 Authorization: Bearer
    assert captured["headers"].get("Authorization") == "Bearer sk-xyz"


def test_anthropic_key_goes_to_x_api_key_header():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["headers"] = headers
        return {"content": [{"text": "x"}]}

    _llm.chat("p", max_tokens=10,
              env=_env(LLM_PROVIDER="anthropic",
                       ANTHROPIC_BASE_URL="http://gw/anthropic",
                       ANTHROPIC_API_KEY="key-123"),
              transport=fake_transport)
    assert captured["headers"].get("x-api-key") == "key-123"
    assert "Authorization" not in captured["headers"]


def test_missing_base_url_returns_none_not_crash():
    out = _llm.chat("p", max_tokens=10, env=_env(LLM_PROVIDER="anthropic"),
                    transport=lambda *a, **k: {"content": [{"text": "x"}]})
    assert out is None


def test_default_provider_is_anthropic_when_unset():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["url"] = url
        return {"content": [{"text": "d"}]}

    out = _llm.chat("p", max_tokens=10,
                    env=_env(ANTHROPIC_BASE_URL="http://gw/anthropic"),  # 未设 LLM_PROVIDER
                    transport=fake_transport)
    assert out == "d"
    assert captured["url"].endswith("/v1/messages"), "未设 provider 时默认 anthropic 形态"


def test_anthropic_auth_token_goes_to_authorization_bearer():
    """当前环境用 ANTHROPIC_AUTH_TOKEN(没有 ANTHROPIC_API_KEY):按 Bearer 发,不发 x-api-key。"""
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["headers"] = headers
        return {"content": [{"text": "t"}]}

    out = _llm.chat("p", max_tokens=10,
                    env=_env(ANTHROPIC_BASE_URL="http://gw/anthropic",
                             ANTHROPIC_AUTH_TOKEN="tok-abc"),
                    transport=fake_transport)
    assert out == "t"
    assert captured["headers"].get("Authorization") == "Bearer tok-abc"
    assert "x-api-key" not in captured["headers"]


def test_anthropic_auth_token_precedes_api_key():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["headers"] = headers
        return {"content": [{"text": "t"}]}

    _llm.chat("p", max_tokens=10,
              env=_env(ANTHROPIC_BASE_URL="http://gw/anthropic",
                       ANTHROPIC_AUTH_TOKEN="tok-abc", ANTHROPIC_API_KEY="key-123"),
              transport=fake_transport)
    assert captured["headers"].get("Authorization") == "Bearer tok-abc"
    assert "x-api-key" not in captured["headers"]


def test_anthropic_model_reads_anthropic_model_env():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["data"] = data
        return {"content": [{"text": "t"}]}

    _llm.chat("p", max_tokens=10,
              env=_env(ANTHROPIC_BASE_URL="http://gw/anthropic",
                       ANTHROPIC_MODEL="claude-opus-4-8"),
              transport=fake_transport)
    assert captured["data"]["model"] == "claude-opus-4-8"


def test_llm_model_override_wins_over_anthropic_model():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["data"] = data
        return {"content": [{"text": "t"}]}

    _llm.chat("p", max_tokens=10,
              env=_env(ANTHROPIC_BASE_URL="http://gw/anthropic",
                       ANTHROPIC_MODEL="from-env", LLM_MODEL="from-llm-model"),
              transport=fake_transport)
    assert captured["data"]["model"] == "from-llm-model"


def test_anthropic_custom_headers_are_merged():
    captured = {}

    def fake_transport(url, data, headers, timeout):
        captured["headers"] = headers
        return {"content": [{"text": "t"}]}

    _llm.chat("p", max_tokens=10,
              env=_env(ANTHROPIC_BASE_URL="http://gw/anthropic",
                       ANTHROPIC_CUSTOM_HEADERS="X-Tenant: abc\nX-Trace: zzz"),
              transport=fake_transport)
    assert captured["headers"].get("X-Tenant") == "abc"
    assert captured["headers"].get("X-Trace") == "zzz"
    assert captured["headers"].get("anthropic-version")


def main():
    if _llm is None:
        print("test_llm_provider: SKIP(workspace/plugins/_llm.py 未落盘,先跑 init_workspace)")
        return
    test_anthropic_shape_assembles_messages_endpoint_and_parses()
    test_openai_shape_assembles_chat_completions_and_parses()
    test_anthropic_key_goes_to_x_api_key_header()
    test_missing_base_url_returns_none_not_crash()
    test_default_provider_is_anthropic_when_unset()
    test_anthropic_auth_token_goes_to_authorization_bearer()
    test_anthropic_auth_token_precedes_api_key()
    test_anthropic_model_reads_anthropic_model_env()
    test_llm_model_override_wins_over_anthropic_model()
    test_anthropic_custom_headers_are_merged()
    print("test_llm_provider: ALL PASS")


if __name__ == "__main__":
    main()
