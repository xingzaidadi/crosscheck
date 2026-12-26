"""可选 LLM 编译 pass:只把未解析预期转成受限枚举断言,默认不调用模型。"""
from __future__ import annotations

import json
from types import SimpleNamespace

from core.llm_compile import apply_proposals, build_prompt, compile_case_with_llm, parse_proposals


def _raw(**values):
    defaults = {"name": "TC9-列表", "case_id": "TC9", "module": "/模块/列表", "level": "P1",
                "preconditions": "存在单据", "test_data": "", "notes": "", "tags": "",
                "edit_mode": "", "owner_name": "", "owner_id": "", "role": "", "risk": "",
                "steps_text": "进入列表", "expected_text": "1. 页面提示“保存成功”\n2. 列表数据对应刷新"}
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_prompt_only_carries_case_text_and_allowed_kinds():
    from core.case_compile import compile_case
    case, _ = compile_case(_raw(), "https://test.example/list")
    messages = build_prompt(case)
    text = json.dumps(messages, ensure_ascii=False)
    assert "页面提示“保存成功”" in text
    assert "visibility" in text and "text_contains" in text
    assert "API_KEY" not in text and "password" not in text.lower()


def test_apply_valid_proposal_adds_oracle_and_clears_issue():
    from core.case_compile import compile_case
    case, issues = compile_case(_raw(), "https://test.example/list")
    line = "列表数据对应刷新"
    result = apply_proposals(case, issues, [{"line": line, "kind": "text_contains",
                                             "value": "刷新", "reason": "刷新后可见"}])
    assert result["applied"] and not result["rejected"]
    assert any(oracle.get("kind") == "text_contains" and oracle["exec"]["value"] == "刷新"
               for oracle in result["case"]["oracles"])
    assert line not in [issue["line"] for issue in result["case"]["issues"]
                        if issue["code"] == "NOT_OBSERVABLE"]


def test_proposal_on_deterministically_covered_line_is_reported_not_rejected():
    """确定性能力已覆盖的行,提案应记为 already_resolved,而不是非法提案。"""
    from core.case_compile import compile_case
    case, issues = compile_case(_raw(), "https://test.example/list")
    result = apply_proposals(case, issues, [{"line": "页面提示“保存成功”",
                                             "kind": "visibility", "value": "保存成功"}])
    assert not result["applied"] and not result["rejected"]
    assert result["already_resolved"][0]["reason"].startswith("确定性规则已覆盖")
    # 不会为同一行再加一条重复断言
    assert len(result["case"]["oracles"]) == len(case["oracles"])


def test_unknown_kind_or_line_is_rejected_not_guessed():
    from core.case_compile import compile_case
    case, issues = compile_case(_raw(), "https://test.example/list")
    result = apply_proposals(case, issues, [
        {"line": "列表数据对应刷新", "kind": "telepathy", "value": "x"},
        {"line": "不存在的行", "kind": "visibility", "value": "x"},
    ])
    assert len(result["rejected"]) == 2 and not result["applied"]
    assert len(result["case"]["oracles"]) == len(case["oracles"])


def test_parse_proposals_tolerates_code_fence():
    text = "```json\n[{\"line\": \"a\", \"kind\": \"count\", \"value\": \"3\"}]\n```"
    assert parse_proposals(text) == [{"line": "a", "kind": "count", "value": "3"}]


def test_compile_with_fake_llm_end_to_end():
    def fake_llm(messages):
        return json.dumps([{"line": "列表数据对应刷新", "kind": "text_contains",
                            "value": "刷新"}], ensure_ascii=False)
    case, issues, audit = compile_case_with_llm(_raw(), "https://test.example/list", fake_llm)
    assert audit["applied"] == 1
    assert any(oracle.get("kind") == "text_contains" for oracle in case["oracles"])


def test_compile_without_llm_is_unchanged():
    from core.case_compile import compile_case
    plain, plain_issues = compile_case(_raw(), "https://test.example/list")
    same, same_issues, audit = compile_case_with_llm(_raw(), "https://test.example/list", None)
    assert same == plain and same_issues == plain_issues
    assert audit["enabled"] is False


# ── 方案 2.3:LLM 配置统一到 ANTHROPIC_*(VTA_LLM_* 显式覆盖优先),端点 /v1/messages ──


def test_resolve_llm_config_prefers_vta_over_anthropic():
    from core.llm_compile import resolve_llm_config
    env = {"VTA_LLM_BASE_URL": "https://vta.example", "VTA_LLM_MODEL": "vta-model",
           "VTA_LLM_API_KEY": "vta-key", "ANTHROPIC_BASE_URL": "https://anth.example",
           "ANTHROPIC_MODEL": "claude-x", "ANTHROPIC_AUTH_TOKEN": "tok",
           "ANTHROPIC_API_KEY": "anth-key"}
    cfg = resolve_llm_config(env)
    assert cfg["endpoint"] == "https://vta.example/v1/messages"
    assert cfg["model"] == "vta-model"
    assert cfg["auth_token"] == "vta-key" and cfg["api_key"] == ""
    assert cfg["configured"] is True


def test_resolve_llm_config_falls_back_to_anthropic_env():
    from core.llm_compile import resolve_llm_config
    env = {"ANTHROPIC_BASE_URL": "https://anth.example/", "ANTHROPIC_MODEL": "claude-x",
           "ANTHROPIC_AUTH_TOKEN": "tok",
           "ANTHROPIC_CUSTOM_HEADERS": "X-Trace: abc\n\nno-colon-line\nX-Empty:"}
    cfg = resolve_llm_config(env)
    assert cfg["endpoint"] == "https://anth.example/v1/messages"
    assert cfg["model"] == "claude-x"
    assert cfg["auth_token"] == "tok" and cfg["api_key"] == ""
    assert cfg["custom_headers"] == {"X-Trace": "abc"}
    assert cfg["configured"] is True


def test_resolve_llm_config_endpoint_normalization_and_unconfigured():
    from core.llm_compile import resolve_llm_config
    assert resolve_llm_config({}, base_url="https://x.test/v1", model="m")["endpoint"] \
        == "https://x.test/v1/messages"
    assert resolve_llm_config({}, base_url="https://x.test/v1/messages", model="m")["endpoint"] \
        == "https://x.test/v1/messages"
    assert resolve_llm_config({}, base_url="https://x.test", model="m")["endpoint"] \
        == "https://x.test/v1/messages"
    assert resolve_llm_config({})["configured"] is False
    # 只有 base 没有 model 仍视为未配置(绝不发半截请求)
    assert resolve_llm_config({}, base_url="https://x.test")["configured"] is False


def _fake_urlopen(captured, payload):
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    def _open(request, timeout=0):
        captured["url"] = request.full_url
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _Resp()

    return _open


def test_llm_from_env_posts_to_messages_with_bearer_and_custom_headers(monkeypatch):
    from core.llm_compile import llm_from_env
    captured = {}
    monkeypatch.setattr("core.llm_compile.urllib.request.urlopen",
                        _fake_urlopen(captured, {"content": [
                            {"type": "thinking", "text": "ignore"},
                            {"type": "text", "text": "[]"}]}))
    env = {"ANTHROPIC_BASE_URL": "https://anth.example", "ANTHROPIC_MODEL": "claude-x",
           "ANTHROPIC_AUTH_TOKEN": "tok", "ANTHROPIC_CUSTOM_HEADERS": "X-Trace: abc"}
    text = llm_from_env([{"role": "system", "content": "sys"},
                         {"role": "user", "content": "hi"}], env=env)
    assert text == "[]"
    assert captured["url"] == "https://anth.example/v1/messages"
    assert captured["headers"]["authorization"] == "Bearer tok"
    assert captured["headers"]["x-trace"] == "abc"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    assert "x-api-key" not in captured["headers"]
    assert captured["body"]["model"] == "claude-x"
    assert captured["body"]["system"] == "sys"
    assert captured["body"]["messages"] == [{"role": "user", "content": "hi"}]
    assert captured["body"]["max_tokens"] > 0


def test_llm_from_env_x_api_key_fallback_and_custom_header_override(monkeypatch):
    from core.llm_compile import llm_from_env
    captured = {}
    monkeypatch.setattr("core.llm_compile.urllib.request.urlopen",
                        _fake_urlopen(captured, {"content": [{"type": "text", "text": "ok"}]}))
    env = {"ANTHROPIC_BASE_URL": "https://anth.example", "ANTHROPIC_MODEL": "claude-x",
           "ANTHROPIC_API_KEY": "anth-key",
           "ANTHROPIC_CUSTOM_HEADERS": "X-Trace: from-env\nanthropic-version: 2099-01-01"}
    text = llm_from_env([{"role": "user", "content": "hi"}], env=env,
                        custom_headers={"X-Trace": "from-arg"})
    assert text == "ok"
    assert captured["headers"]["x-api-key"] == "anth-key"
    assert "authorization" not in captured["headers"]
    assert captured["headers"]["x-trace"] == "from-arg"
    assert captured["headers"]["anthropic-version"] == "2099-01-01"


def test_llm_from_env_refuses_when_unconfigured_without_request(monkeypatch):
    import pytest

    from core.llm_compile import llm_from_env

    def _boom(*args, **kwargs):
        raise AssertionError("未配置时不得发请求")

    monkeypatch.setattr("core.llm_compile.urllib.request.urlopen", _boom)
    with pytest.raises(RuntimeError):
        llm_from_env([{"role": "user", "content": "hi"}], env={})


def test_legacy_alias_openai_compatible_llm_routes_to_messages(monkeypatch):
    from core.llm_compile import openai_compatible_llm
    captured = {}
    monkeypatch.setattr("core.llm_compile.urllib.request.urlopen",
                        _fake_urlopen(captured, {"content": [{"type": "text", "text": "done"}]}))
    monkeypatch.setenv("VTA_LLM_BASE_URL", "https://legacy.example")
    monkeypatch.setenv("VTA_LLM_MODEL", "legacy-model")
    monkeypatch.setenv("VTA_LLM_API_KEY", "legacy-key")
    assert openai_compatible_llm([{"role": "user", "content": "hi"}]) == "done"
    assert captured["url"] == "https://legacy.example/v1/messages"
    assert captured["headers"]["authorization"] == "Bearer legacy-key"
