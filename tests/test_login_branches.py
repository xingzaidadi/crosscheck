"""
登录分支(core/login)的真实浏览器路径:判活 / 声明式自动登录成功与失败 / 权限墙。

离线本地 HTTP 服务承载:
  /app   带 auth cookie 才显示 #app(判活选择器);
  /login 填账密点登录 → 页面打标记并写 cookie;
  /wall  登录成功但显示"没有此功能权限";
  /bad   提交后仍停在登录页并提示密码错误。

_manual_login(有头浏览器 + TTY/轮询人工登录)不在离线自测范围内。

跑:python tests/test_login_branches.py(需本地 Playwright Chromium)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.login import (  # noqa: E402
    LoginError, _check_live, _credential_login, _permission_wall, _run_steps,
)
from core.profile import LoginConfig, Profile  # noqa: E402

APP_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<div id="app">已登录</div></body></html>"""
FORM_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<form><input name="user"><input name="pass" type="password"><button id="go"
onclick="document.cookie='auth=1;path=/';document.body.innerHTML='<div id=app>已登录</div>';return false;">登录</button></form>
</body></html>"""
BAD_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<form><input name="user"><input name="pass" type="password"><button id="go"
onclick="document.body.innerHTML='<p>错误:账号或密码不正确</p>';return false;">登录</button></form>
</body></html>"""
WALL_HTML = """<!doctype html><html><head><meta charset=utf-8></head><body>
<p>抱歉,您没有此功能权限</p></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/app" and "auth=1" in (self.headers.get("Cookie") or ""):
            body = APP_HTML
        elif self.path == "/login":
            body = FORM_HTML
        elif self.path == "/bad":
            body = BAD_HTML
        elif self.path == "/wall":
            body = WALL_HTML
        else:
            body = FORM_HTML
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


def _write_state(path: Path, with_cookie: bool) -> str:
    cookies = []
    if with_cookie:
        cookies.append({"name": "auth", "value": "1", "domain": "127.0.0.1", "path": "/",
                        "expires": -1, "httpOnly": False, "secure": False, "sameSite": "Lax"})
    path.write_text(json.dumps({"cookies": cookies, "origins": []}), encoding="utf-8")
    return str(path)


def _profile(base: str, login: LoginConfig) -> Profile:
    return Profile(site="logintest", base_url=base, login=login)


def test_check_live_true_with_saved_cookie(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(liveness_url=base + "/app",
                                             logged_in_selector="#app"))
        assert _check_live(profile, _write_state(tmp_path / "s.json", True)) is True
    finally:
        _stop(server)


def test_check_live_false_without_cookie(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(liveness_url=base + "/app",
                                             logged_in_selector="#app"))
        assert _check_live(profile, _write_state(tmp_path / "s.json", False)) is False
    finally:
        _stop(server)


def test_check_live_optimistic_without_url():
    profile = _profile("", LoginConfig(liveness_url=None))
    assert _check_live(profile, "not-used.json") is True


def test_credential_login_saves_session(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(
            mode="credential", login_url=base + "/login", logged_in_selector="#app",
            steps=[
                {"goto": {"url": base + "/login"}},
                {"fill": {"selector": 'input[name="user"]', "value_from": "username"}},
                {"fill": {"selector": 'input[name="pass"]', "value_from": "password"}},
                {"click": {"selector": "#go"}},
            ]))
        session_file = str(tmp_path / "auth.json")
        _credential_login(profile, {"username": "tester", "password": "p"}, session_file,
                          headless=True)
        state = json.loads(Path(session_file).read_text(encoding="utf-8"))
        assert any(c.get("name") == "auth" and c.get("value") == "1" for c in state["cookies"]), state
    finally:
        _stop(server)


def test_credential_login_requires_steps(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    profile = _profile("http://127.0.0.1:1", LoginConfig(mode="credential"))
    try:
        _credential_login(profile, {}, str(tmp_path / "auth.json"), headless=True)
    except LoginError as exc:
        assert "login.steps" in str(exc), exc
    else:
        raise AssertionError("缺 login.steps 应抛 LoginError")


def test_credential_login_reports_missing_credential_keys(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    profile = _profile("http://127.0.0.1:1", LoginConfig(
        mode="credential", login_url="http://127.0.0.1:1/login",
        steps=[{"fill": {"selector": "#u", "value_from": "password"}}]))
    try:
        _credential_login(profile, {"username": "tester"}, str(tmp_path / "auth.json"),
                          headless=True)
    except LoginError as exc:
        assert "VTA_CRED_LOGINTEST__PASSWORD" in str(exc), exc
    else:
        raise AssertionError("缺凭据应抛 LoginError")


def test_credential_login_permission_wall(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(
            mode="credential", login_url=base + "/wall",
            steps=[{"goto": {"url": base + "/wall"}}]))
        try:
            _credential_login(profile, {}, str(tmp_path / "auth.json"), headless=True)
        except LoginError as exc:
            assert "没有目标功能权限" in str(exc), exc
        else:
            raise AssertionError("权限墙应抛 LoginError")
    finally:
        _stop(server)


def test_credential_login_failure_carries_page_hint(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    server, base = _serve()
    try:
        profile = _profile(base, LoginConfig(
            mode="credential", login_url=base + "/bad", logged_in_selector="#app",
            steps=[
                {"goto": {"url": base + "/bad"}},
                {"fill": {"selector": 'input[name="user"]', "value_from": "username"}},
                {"fill": {"selector": 'input[name="pass"]', "value_from": "password"}},
                {"click": {"selector": "#go"}},
            ]))
        try:
            _credential_login(profile, {"username": "tester", "password": "bad"},
                              str(tmp_path / "auth.json"), headless=True)
        except LoginError as exc:
            assert "自动登录未成功" in str(exc) and "密码不正确" in str(exc), exc
        else:
            raise AssertionError("登录未成功应抛 LoginError")
    finally:
        _stop(server)


class _RecordingPage:
    """只实现 _run_steps 用到的页面方法,记录调用;selector='missing' 模拟元素不存在。"""

    def __init__(self):
        self.calls: list[tuple] = []

    def goto(self, url, wait_until=None):
        self.calls.append(("goto", url, wait_until))

    def fill(self, selector, value):
        if selector == "missing":
            raise RuntimeError("no such element")
        self.calls.append(("fill", selector, value))

    def click(self, selector, timeout=None):
        self.calls.append(("click", selector, timeout))

    def select_option(self, selector, label=None, value=None):
        self.calls.append(("select", selector, label, value))

    def press(self, selector, key):
        self.calls.append(("press", selector, key))

    def wait_for_selector(self, selector, timeout=None):
        self.calls.append(("wait_for", selector, timeout))

    def wait_for_timeout(self, ms):
        self.calls.append(("wait_ms", ms))


def test_run_steps_covers_every_declared_action():
    page = _RecordingPage()
    shots: list[str] = []
    steps = [
        {"goto": {"url": "http://x/login"}},
        {"fill": {"selector": "#u", "value": "tester"}},
        {"fill": {"selector": "#p", "value_from": "password"}},
        {"fill": {"selector": "missing", "value": "ignored", "optional": True}},
        {"select": {"selector": "#city", "label": "北京"}},
        {"press": {"selector": "#p", "key": "Enter"}},
        {"wait_for": {"selector": ".done", "timeout": 5000}},
        {"wait_ms": 250},
        {"wait_ms": {"ms": 100}},
        {"screenshot": {"name": "login-done"}},
    ]
    _run_steps(page, steps, {"password": "secret"}, shot=shots.append, site="t")
    kinds = [c[0] for c in page.calls]
    assert kinds == ["goto", "fill", "fill", "select", "press", "wait_for", "wait_ms", "wait_ms"], kinds
    assert ("fill", "#p", "secret") in page.calls
    assert ("select", "#city", "北京", None) in page.calls
    assert ("wait_ms", 250) in page.calls and ("wait_ms", 100) in page.calls
    assert shots == ["login-done"], shots


def test_run_steps_rejects_unknown_action_and_accepts_plain_screenshot():
    page = _RecordingPage()
    shots: list[str] = []
    _run_steps(page, [{"screenshot": "step"}], {}, shot=shots.append)
    assert shots == ["step"], shots
    try:
        _run_steps(page, [{"drag": {"selector": "#x"}}], {})
    except LoginError as exc:
        assert "未知步骤" in str(exc), exc
    else:
        raise AssertionError("未知步骤应抛 LoginError")


def test_permission_wall_detects_power_error_url():
    class _Page:
        url = "http://x/powerError?from=a"

        def locator(self, _sel):
            raise RuntimeError("no body")

    wall = _permission_wall(_Page())
    assert wall.startswith("页面跳转到 /powerError"), wall
    assert _permission_wall(_QuietPage()) == ""


class _QuietPage:
    url = "http://x/home"

    class _Body:
        def count(self):
            return 1

        def inner_text(self, timeout=None):
            return "正常页面"

    def locator(self, _sel):
        return self._Body()


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    with tempfile.TemporaryDirectory() as tmp:
        for test in tests:
            if "tmp_path" in test.__code__.co_varnames[:test.__code__.co_argcount]:
                test(Path(tmp) / test.__name__)
            else:
                test()
            print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— login 浏览器分支 {len(tests)} 组")


if __name__ == "__main__":
    main()
