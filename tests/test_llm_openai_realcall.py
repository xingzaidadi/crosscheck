"""步骤收尾 #2：OpenAI 兼容分支**真连**一次，证明「换厂商只改 env」对第二种线形态也成立。

不靠 mock：起一个**真实本地 HTTP 服务**模拟 OpenAI /chat/completions 应答，把 _llm.chat 的
OPENAI_BASE_URL 指向它，让其走**真实 urllib 网络调用**。这样验证的是真线协议(URL join、
Authorization: Bearer 头、payload 形态、choices[0].message.content 解析)，不是假函数。

同时锁死：同一个 _llm.chat，仅切 LLM_PROVIDER=openai vs anthropic → 打到不同端点、解析
不同响应体都能拿到文本 → 「换厂商不代码」成立。

跑:python tests/test_llm_openai_realcall.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)


def _load_llm():
    path = os.path.join(_ROOT, "workspace", "plugins", "_llm.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("ws_llm_openai_rt", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _skip_if_absent():
    if _load_llm() is None:
        print("test_llm_openai_realcall: SKIP(workspace/plugins/_llm.py 未落盘)")
        return True
    return False


if _load_llm() is None:
    try:
        import pytest
        pytestmark = pytest.mark.skip(reason="workspace/plugins/_llm.py 未落盘(先跑 init_workspace)")
    except Exception:
        pass


class _FakeOpenAIServer:
    """真实本地 HTTP 服务：按 OpenAI /chat/completions 形态应答，并记录收到的请求。"""

    def __init__(self):
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                resp = json.dumps({
                    "choices": [{"message": {"role": "assistant",
                                             "content": "ok-from-openai-wire"}}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, *a):  # 静音
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_openai_branch_real_http_call():
    """LLM_PROVIDER=openai + 真实本地 HTTP 端点 → 真连拿到文本，且 URL/头/payload 正确。"""
    llm = _load_llm()
    with _FakeOpenAIServer() as srv:
        env = {
            "LLM_PROVIDER": "openai",
            "OPENAI_BASE_URL": f"http://127.0.0.1:{srv.port}/v1",
            "OPENAI_API_KEY": "sk-test-123",
            "LLM_MODEL": "gpt-4o-mini",
        }
        out = llm.chat("你好", max_tokens=32, env=env)  # 走真实 urllib 网络
    assert out == "ok-from-openai-wire", f"真连返回={out!r}"
    assert len(srv.requests) == 1, "应发且只发一次真实请求"
    req = srv.requests[0]
    assert req["path"] == "/v1/chat/completions", req["path"]  # 端点形态正确
    assert req["headers"].get("Authorization") == "Bearer sk-test-123", "Bearer 鉴权头正确"
    assert req["body"]["messages"][0]["content"] == "你好"
    assert req["body"]["model"] == "gpt-4o-mini"


def test_same_seam_switches_provider_via_env_only():
    """同一个 _llm.chat，仅改 env 的 LLM_PROVIDER 就切到不同线形态 —— 「换厂商不动代码」。"""
    llm = _load_llm()
    with _FakeOpenAIServer() as srv:
        openai_env = {"LLM_PROVIDER": "openai",
                      "OPENAI_BASE_URL": f"http://127.0.0.1:{srv.port}/v1"}
        got_openai = llm.chat("x", env=openai_env)
        # 不配 openai base → 直接 None(降级),证明切形态由 env 决定
        got_missing = llm.chat("x", env={"LLM_PROVIDER": "openai"})
    assert got_openai == "ok-from-openai-wire"
    assert got_missing is None, "未配 OPENAI_BASE_URL 应降级 None，不崩"


def test_anthropic_vs_openai_endpoints_differ():
    """openai 形态拼 /chat/completions;anthropic 拼 /v1/messages —— 端点形态由 provider 决定。"""
    llm = _load_llm()
    seen = []

    def capture_transport(url, data, headers, timeout):
        seen.append((url, dict(headers)))
        return {"choices": [{"message": {"content": "o"}}]} if "chat/completions" in url \
            else {"content": [{"text": "a"}]}

    llm.chat("x", env={"LLM_PROVIDER": "openai", "OPENAI_BASE_URL": "http://h/v1"}, transport=capture_transport)
    llm.chat("x", env={"ANTHROPIC_BASE_URL": "http://h"}, transport=capture_transport)
    assert seen[0][0] == "http://h/v1/chat/completions"
    assert seen[1][0] == "http://h/v1/messages"
    assert "anthropic-version" in seen[1][1], "anthropic 形态应带 anthropic-version 头"


def main():
    if _skip_if_absent():
        return
    test_openai_branch_real_http_call()
    test_same_seam_switches_provider_via_env_only()
    test_anthropic_vs_openai_endpoints_differ()
    print("test_llm_openai_realcall: ALL PASS")


if __name__ == "__main__":
    main()
