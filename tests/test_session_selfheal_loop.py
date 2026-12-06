"""
跑批中途 session 失效 → 自动续签 → 不中断继续跑:端到端闭环验证。
照 test_api_refresh_evidence 的 _client + side_effect 手法,但驱动真实的
core.session_ensure.build_refresh_session(接 ensure_session),证明闭环真的接线、真的闭合:
  GET 返回 401 → ApiAdapter 调 refresh 回调 → 回调触发(模拟)重登并写新 session →
  ApiAdapter 重载 cookie → 重发该 GET → 200 → 该条不再失败,后续继续。

跑:python tests/test_session_selfheal_loop.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import session_ensure  # noqa: E402
from adapters.api_adapter import ApiAdapter  # noqa: E402


class Response:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


def _fresh_session_file(cookie_name, cookie_val):
    fd, path = tempfile.mkstemp(suffix="_session.json")
    os.close(fd)
    Path(path).write_text(json.dumps(
        {"cookies": [{"name": cookie_name, "value": cookie_val}], "origins": []}),
        encoding="utf-8")
    return path


def test_build_refresh_session_returns_none_for_unknown_session(monkeypatch=None):
    # 查不到 profile → 不接线(返回 None),保持旧行为,绝不中途弹浏览器。
    cb = session_ensure.build_refresh_session("/no/such/__unknown__.json")
    assert cb is None


def test_selfheal_closed_loop():
    # 一个「B 模式」profile,指向我们的临时 session 文件。
    sess = _fresh_session_file("SESSION", "stale")
    prof = SimpleNamespace(
        site="demo",
        session_file=sess,
        login=SimpleNamespace(mode="credential"),
    )
    # 让 build_refresh_session 认得这个 session:打桩 _profile_for_session。
    orig_lookup = session_ensure._profile_for_session
    session_ensure._profile_for_session = lambda s: prof if Path(s).name == Path(sess).name else None

    # 打桩 site_credentials(零真实凭据) + 一个假的 ensure_session:被调即"重登",写回新 cookie。
    relogin_calls = {"n": 0}

    def fake_ensure(profile, creds, *, force=False, check=True, session_file=None):
        relogin_calls["n"] += 1
        Path(session_file).write_text(json.dumps(
            {"cookies": [{"name": "SESSION", "value": "fresh"}], "origins": []}),
            encoding="utf-8")
        return session_file

    import core.config as config
    orig_sc = config.site_credentials
    config.site_credentials = lambda site: {"account": "x", "password": "y"}

    try:
        refresh = session_ensure.build_refresh_session(sess, ensure_fn=fake_ensure)
        assert refresh is not None, "B 模式站点应接线"

        adapter = ApiAdapter(base_url="https://demo.test", session_file=sess, refresh_session=refresh)
        client = SimpleNamespace()
        seq = [Response(401, {"error": "expired"}), Response(200, {"ok": True, "records": [1, 2, 3]})]
        calls = {"n": 0}

        def _request(method, url, **kwargs):
            i = calls["n"]; calls["n"] += 1
            return seq[i]
        client.request = _request
        client.cookies = {}
        adapter._client = client

        # 一条对账常态的 GET 查询:先 401 → 自愈续签 → 重发 → 200。
        res = adapter.call({"method": "GET", "url": "/api/cost/page"}, {})

        assert res.ok and res.api_status == 200, f"自愈后应 200,实际 {res.api_status}"
        assert relogin_calls["n"] == 1, f"应触发恰好 1 次重登,实际 {relogin_calls['n']}"
        assert calls["n"] == 2, "应重发一次(共 2 次请求)"
        # 重登后 cookie 已换新(证明 _load_cookies 读回了新 session)
        assert client.cookies.get("SESSION") == "fresh", f"重登后应读回新 cookie,实际 {client.cookies}"
    finally:
        session_ensure._profile_for_session = orig_lookup
        config.site_credentials = orig_sc
        try:
            Path(sess).unlink()
        except FileNotFoundError:
            pass


def main():
    test_build_refresh_session_returns_none_for_unknown_session()
    test_selfheal_closed_loop()
    print("test_session_selfheal_loop: ALL PASS")


if __name__ == "__main__":
    main()
