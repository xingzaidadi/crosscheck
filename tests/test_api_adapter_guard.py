"""
API 适配器写安全闸 验证:DELETE 等不可逆方法默认硬拦,不发请求(纵深防御第二道)。
这是放过误删 472 的那条缝在 HTTP 执行层的补洞 —— 即使 spec 给了 DELETE,
没有显式 allow_irreversible 就绝不自发,直接返回 BLOCKED。

跑:python tests/test_api_adapter_guard.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters.api_adapter import ApiAdapter  # noqa: E402


class _SpyClient:
    """记录是否真的发出了请求 —— 被闸拦下就绝不该走到这里。
    记录后抛 Marker,call() 会 try/except 成 ActionResult;靠 calls 判定是否放行。"""
    def __init__(self):
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        raise RuntimeError("spy-fired")


def _adapter_with_spy():
    a = ApiAdapter(base_url="https://x")
    a._client = _SpyClient()   # 绕过 setup,直接钉一个 spy,确保被拦时零真实请求
    return a


def test_delete_blocked_by_default():
    a = _adapter_with_spy()
    res = a.call({"method": "DELETE", "url": "/sourcing/api/cost-estimation/472"}, {})
    assert res.ok is False, "DELETE 必须被拦"
    assert res.status == "BLOCKED", f"状态应为 BLOCKED,实际 {res.status!r}"
    assert "不可逆" in (res.error or ""), f"错误文案应说明不可逆拦截,实际 {res.error!r}"
    assert a._client.calls == [], "被拦时绝不能发出任何真实请求"
    # 请求证据仍如实保留,便于审计
    assert res.api_request.get("method") == "DELETE"


def test_delete_allowed_only_with_explicit_override():
    a = _adapter_with_spy()
    # 显式 allow_irreversible=True 才放行到执行层(spy 记录到调用即证明"确实放行到发请求这一步")
    a.call({"method": "DELETE", "url": "/x/1", "allow_irreversible": True}, {})
    assert a._client.calls == [("DELETE", "/x/1")], "显式授权后应真正发出 DELETE"


def test_get_and_post_not_affected():
    # 只读 GET 与非破坏写 POST 不被这道不可逆闸影响(POST 的写策略由 assess_action 管,不在这里)
    for method in ("GET", "POST", "PUT"):
        a = _adapter_with_spy()
        a.call({"method": method, "url": "/x"}, {})
        assert a._client.calls == [(method, "/x")], f"{method} 应被正常发出,未被不可逆闸拦"


def main():
    test_delete_blocked_by_default()
    test_delete_allowed_only_with_explicit_override()
    test_get_and_post_not_affected()
    print("test_api_adapter_guard: ALL PASS")


if __name__ == "__main__":
    main()
