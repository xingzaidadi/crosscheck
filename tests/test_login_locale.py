"""登录页语言/选择器健壮性:中文系统上英文 placeholder 登不上,要能自动换语言重试。

真实案例:同一 CAS 页在 en-US 下是 "Username or Email",在 zh-CN 下是"用户名或邮箱";
profile 里只写了一种,换台机器就 Timeout。这里覆盖:

- selector 支持候选列表,按顺序取第一个可见的;
- 未配置 login.locale 时按 system → en-US → zh-CN 重试,直到登录页元素出现;
- 登录页已经出来但被拒(密码错误)不重试,直接报,避免无谓的重登。
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.login import (  # noqa: E402
    LoginError,
    LoginPageNotReady,
    _credential_login,
    _login_locales,
    _resolve_selector,
    _run_steps,
)
from core.profile import LoginConfig, Profile  # noqa: E402

# 登录页占位符随浏览器语言变化,模拟真实 CAS 的中英文两套文案。
LOCALE_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<form><input id="u"><input id="p" type="password">
<button id="go" type="button">Login</button></form>
<script>
var zh = (navigator.language || '').toLowerCase().indexOf('zh') === 0;
document.getElementById('u').placeholder = zh ? '用户名或邮箱' : 'Username or Email';
document.getElementById('p').placeholder = zh ? '密码' : 'Password';
document.getElementById('go').onclick = function () {
  document.cookie = 'auth=1;path=/';
  document.body.innerHTML = '<div id="app">已登录</div>';
};
</script></body></html>"""

# 页面能渲染,但提交后仍停在登录页:凭据被拒,重试没有意义。
REJECT_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<form><input name="user"><input name="pass" type="password">
<button id="go" type="button">Login</button></form>
<script>document.getElementById('go').onclick = function () {
  document.body.innerHTML = '<p>错误:账号或密码不正确</p>';
};</script></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    hits: dict[str, int] = {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).hits[self.path] = type(self).hits.get(self.path, 0) + 1
        body = REJECT_HTML if self.path == "/reject" else LOCALE_HTML
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))


def _serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _stop(server):
    server.shutdown()
    server.server_close()


def _profile(base: str, login: LoginConfig) -> Profile:
    return Profile(site="localtest", base_url=base, login=login)


def test_login_locales_default_order_then_explicit():
    assert _login_locales(LoginConfig()) == [None, "en-US", "zh-CN"]
    assert _login_locales(LoginConfig(locale="zh-CN")) == ["zh-CN"]


@pytest.mark.parametrize("locale", ["en-US", "zh-CN"])
def test_selector_candidates_are_locale_agnostic(locale):
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(locale=locale)
            page.set_content(LOCALE_HTML)
            page.wait_for_timeout(200)
            selector = _resolve_selector(page, {"selector": [
                'input[placeholder="Username or Email"]',
                'input[placeholder="用户名或邮箱"]',
            ]}, default_timeout=5000)
            page.fill(selector, "tester")
            assert page.input_value(selector) == "tester"
        finally:
            browser.close()


def test_missing_login_page_raises_not_ready():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content("<p>空白页</p>")
            with pytest.raises(LoginPageNotReady):
                _resolve_selector(page, {"selector": ["#nope", ".also-nope"]},
                                  default_timeout=600)
        finally:
            browser.close()


def test_credential_login_retries_other_locale(tmp_path: Path):
    """profile 只写了中文 placeholder:英文环境下前两次失败,zh-CN 那次成功。"""
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(
            mode="credential", login_url=base + "/login", logged_in_selector="#app",
            steps=[
                {"wait_for": {"selector": 'input[placeholder="用户名或邮箱"]', "timeout": 800}},
                {"fill": {"selector": 'input[placeholder="用户名或邮箱"]',
                          "value_from": "username"}},
                {"fill": {"selector": 'input[placeholder="密码"]', "value_from": "password"}},
                {"click": {"selector": 'button:has-text("Login")'}},
            ]))
        session_file = str(tmp_path / "auth.json")
        _credential_login(profile, {"username": "tester", "password": "p"}, session_file,
                          headless=True)
        state = json.loads(Path(session_file).read_text(encoding="utf-8"))
        assert any(c.get("name") == "auth" and c.get("value") == "1"
                   for c in state["cookies"]), state
    finally:
        _stop(server)


def test_credential_login_explicit_locale_first_hit(tmp_path: Path):
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(
            mode="credential", login_url=base + "/login", logged_in_selector="#app",
            locale="zh-CN",
            steps=[
                {"wait_for": {"selector": 'input[placeholder="用户名或邮箱"]', "timeout": 5000}},
                {"fill": {"selector": 'input[placeholder="用户名或邮箱"]',
                          "value_from": "username"}},
                {"fill": {"selector": 'input[placeholder="密码"]', "value_from": "password"}},
                {"click": {"selector": 'button:has-text("Login")'}},
            ]))
        session_file = str(tmp_path / "auth.json")
        _credential_login(profile, {"username": "tester", "password": "p"}, session_file,
                          headless=True)
        assert Path(session_file).is_file()
    finally:
        _stop(server)


def test_credential_rejection_is_not_retried(tmp_path: Path):
    """页面已渲染但密码被拒:只访问一次登录页,直接抛终态错误。"""
    _Handler.hits.clear()
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(
            mode="credential", login_url=base + "/reject", logged_in_selector="#app",
            steps=[
                {"fill": {"selector": 'input[name="user"]', "value_from": "username"}},
                {"fill": {"selector": 'input[name="pass"]', "value_from": "password"}},
                {"click": {"selector": "#go"}},
            ]))
        with pytest.raises(LoginError) as excinfo:
            _credential_login(profile, {"username": "tester", "password": "bad"},
                              str(tmp_path / "auth.json"), headless=True)
        assert "自动登录未成功" in str(excinfo.value)
        assert _Handler.hits.get("/reject", 0) == 1, _Handler.hits
    finally:
        _stop(server)


def test_run_steps_accepts_selector_list():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content("<input id='real'><button id='go'>ok</button>")
            _run_steps(page, [{"fill": {"selector": ["#missing", "#real"], "value": "abc"}}], {})
            assert page.input_value("#real") == "abc"
        finally:
            browser.close()
