"""共享 LLM provider 口子(_llm)—— 让「换其他模型 key / 换厂商」只改 env,不动插件代码。

**为什么有这层:** oracle_extractor / ui_react_planner / spec_reviewer / xlayer_reviewer 过去各自
复制一份「Anthropic /v1/messages + urllib」调用代码——想换别的模型 key 或 OpenAI 兼容网关得逐个
改插件。这层把「怎么调模型」收口到一处、按 env 切形态:插件只管「提示词→文本」,provider 可换。

下划线开头 → registry 的 workspace/plugins 惰性加载会**跳过**本文件(它不是插件、不注册任何实现),
但同目录插件可 `from _llm import chat` 直接复用。零业务、零 SDK(标准库 urllib)。

env 口子(换厂商/换 key 全在这几个变量,不动代码):
  LLM_PROVIDER            anthropic(默认) | openai —— 决定端点形态/鉴权头/响应解析
  LLM_MODEL              统一模型名覆盖(最高优先);缺省回退各形态默认
  anthropic 形态:
    ANTHROPIC_BASE_URL    网关地址(拼 /v1/messages)
    ANTHROPIC_AUTH_TOKEN  鉴权令牌,置于 Authorization: Bearer 头(优先;当前运行环境用这个)
    ANTHROPIC_API_KEY     可选,置于 x-api-key 头(无 AUTH_TOKEN 时回退;本地免 key 网关可空)
    ANTHROPIC_MODEL       模型名(LLM_MODEL 未设时使用)
    ANTHROPIC_CUSTOM_HEADERS 自定义请求头,每行 `Name: Value`,合并进请求头
    ANTHROPIC_CUSTOM_MODEL_OPTION / 默认 easyrouter/claude-opus-4-8
  openai 形态:
    OPENAI_BASE_URL       网关地址(拼 /chat/completions)
    OPENAI_API_KEY        置于 Authorization: Bearer 头
    默认模型 gpt-4o-mini

调用方注入点(便于测试、便于复现):
  chat(prompt, *, max_tokens, env=None, transport=None) -> str | None
    env:       缺省读 os.environ;测试可注入纯 dict,不污染进程环境。
    transport: 缺省用 urllib 真连网;测试注入假函数,离线验证「组装什么/怎么解析」。
    返回 None = 没配好 base_url 或网络失败 → 上层据此降级确定性,不崩。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable


def _get(env: dict, key: str) -> str:
    return str(env.get(key) or "").strip()


def _model(env: dict, provider: str) -> str:
    override = _get(env, "LLM_MODEL")
    if override:
        return override
    if provider == "openai":
        return "gpt-4o-mini"
    return (_get(env, "ANTHROPIC_MODEL")
            or _get(env, "ANTHROPIC_CUSTOM_MODEL_OPTION")
            or "easyrouter/claude-opus-4-8")


def _custom_headers(env: dict) -> dict:
    """ANTHROPIC_CUSTOM_HEADERS:每行 `Name: Value`,解析成请求头字典(空/无冒号行忽略)。"""
    out: dict[str, str] = {}
    for line in _get(env, "ANTHROPIC_CUSTOM_HEADERS").splitlines():
        name, sep, value = line.partition(":")
        name, value = name.strip(), value.strip()
        if sep and name and value:
            out[name] = value
    return out


def _urllib_transport(url: str, data: dict, headers: dict, timeout: int) -> dict | None:
    body = json.dumps(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, OSError, ValueError):
        return None


def chat(prompt: str, *, max_tokens: int = 800,
         env: dict | None = None,
         transport: Callable[..., Any] | None = None,
         timeout: int = 60) -> str | None:
    """把一段提示词发给当前配置的 LLM provider,返回纯文本(失败/未配置 → None)。

    provider 形态、端点、模型、鉴权头全由 env 决定——换其他模型 key 只改 env。
    """
    env = os.environ if env is None else env
    transport = transport or _urllib_transport
    provider = (_get(env, "LLM_PROVIDER") or "anthropic").lower()

    if provider == "openai":
        base = _get(env, "OPENAI_BASE_URL").rstrip("/")
        if not base:
            return None
        url = base + "/chat/completions"
        headers = {"content-type": "application/json"}
        key = _get(env, "OPENAI_API_KEY")
        if key:
            headers["Authorization"] = "Bearer " + key
        payload = {"model": _model(env, provider), "max_tokens": max_tokens,
                   "messages": [{"role": "user", "content": prompt}]}
        data = transport(url, payload, headers, timeout)
        if not isinstance(data, dict):
            return None
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            text = str(msg.get("content") or "")
            return text or None
        return None

    # 默认 anthropic 形态(/v1/messages)
    base = _get(env, "ANTHROPIC_BASE_URL").rstrip("/")
    if not base:
        return None
    url = base + "/v1/messages"
    headers = {"content-type": "application/json", "anthropic-version": "2023-06-01"}
    token = _get(env, "ANTHROPIC_AUTH_TOKEN")
    key = _get(env, "ANTHROPIC_API_KEY")
    if token:
        headers["Authorization"] = "Bearer " + token
    elif key:
        headers["x-api-key"] = key
    headers.update(_custom_headers(env))
    payload = {"model": _model(env, provider), "max_tokens": max_tokens,
               "messages": [{"role": "user", "content": prompt}]}
    data = transport(url, payload, headers, timeout)
    if not isinstance(data, dict):
        return None
    parts = data.get("content") or []
    text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
    return text or None
