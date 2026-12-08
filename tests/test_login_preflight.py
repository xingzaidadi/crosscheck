"""登录链路离线回归：凭据键别名、缺键前置拦截、登录态判活、profile 路径归属。

对应真实故障：登录墙是 CAS(castest.mioffice.cn)英文页，旧 profile 只认中文
placeholder；且 migou 步骤写 account/third，凭据却按 username/act_as 存放。
这些检查全部不联网、不开浏览器。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import workspace  # noqa: E402
from core.login import (  # noqa: E402
    LoginError,
    _page_logged_in,
    _run_steps,
    ensure_session,
    login_preflight,
    missing_credential_keys,
)
from core.profile import LoginConfig, Profile  # noqa: E402


class FakePage:
    def __init__(self, url="https://migou.test.mioffice.cn/cost/baseline", password_inputs=0,
                 body_text=""):
        self.url = url
        self.password_inputs = password_inputs
        self.body_text = body_text
        self.filled = []
        self.selectors = []

    def fill(self, selector, value):
        self.selectors.append(selector)
        if selector.endswith(">> nth=1") and getattr(self, "fail_second", False):
            raise RuntimeError("no such input")
        self.filled.append(value)

    def wait_for_selector(self, selector, timeout=None):
        return None

    def locator(self, selector):
        page = self

        class Loc:
            def count(self):
                if selector == 'input[type="password"]':
                    return page.password_inputs
                if selector == "body":
                    return 1 if page.body_text else 0
                return 0

            def inner_text(self, timeout=None):
                return page.body_text

        return Loc()


CAS_STEPS = [
    {"wait_for": {"selector": 'input[type="password"]', "timeout": 20000}},
    {"fill": {"selector": "first-text", "value_from": "account"}},
    {"fill": {"selector": 'input[type="password"]', "value_from": "password"}},
    {"fill": {"selector": "second-text >> nth=1", "value_from": "third", "optional": True}},
    {"click": {"selector": 'button:has-text("Login")'}},
]


def test_alias_username_act_as_satisfy_account_third():
    page = FakePage()
    _run_steps(page, CAS_STEPS[:4], {"username": "liusixing", "password": "p", "act_as": "xuzhijun"},
               site="migou")
    assert page.filled == ["liusixing", "p", "xuzhijun"], page.filled
    assert missing_credential_keys(CAS_STEPS, {"username": "u", "password": "p", "act_as": "a"}) == []


def test_optional_third_missing_does_not_block():
    page = FakePage()
    _run_steps(page, CAS_STEPS[:4], {"username": "u", "password": "p"}, site="migou")
    assert page.filled == ["u", "p"], page.filled
    assert missing_credential_keys(CAS_STEPS, {"username": "u", "password": "p"}) == []


def test_missing_password_message_names_exact_env():
    page = FakePage()
    try:
        _run_steps(page, CAS_STEPS[:3], {"username": "SECRETUSER42"}, site="migou")
    except LoginError as exc:
        text = str(exc)
        assert "password" in text and "VTA_CRED_MIGOU__PASSWORD" in text, text
        assert "SECRETUSER42" not in text, f"消息不得回显凭据值: {text}"
    else:
        raise AssertionError("缺 password 时应拒绝登录")


def test_preflight_reports_missing_without_values():
    profile = Profile(site="migou", base_url="https://migou.test.mioffice.cn",
                      login=LoginConfig(mode="credential", login_url="https://x/login",
                                        steps=CAS_STEPS))
    pre = login_preflight(profile, {"username": "u"}, session_file=str(Path(tempfile.mkdtemp()) / "s.json"))
    assert pre["missing_credential_keys"] == ["password"], pre
    assert pre["missing_env"] == ["VTA_CRED_MIGOU__PASSWORD"], pre
    assert pre["credential_keys"] == ["username"], pre["credential_keys"]
    assert "credential_values" not in pre and "password" not in pre, "体检不得携带凭据值"
    assert pre["session"]["exists"] is False
    assert pre["remediation"]


def test_logged_in_false_on_cas_login_wall():
    label = LoginConfig()
    cas = FakePage(url="https://castest.mioffice.cn/login?service=https%3A%2F%2Fmigou")
    assert _page_logged_in(cas, label) is False
    form = FakePage(url="https://migou.test.mioffice.cn/cost/baseline", password_inputs=1)
    assert _page_logged_in(form, label) is False
    ok = FakePage(url="https://migou.test.mioffice.cn/cost/baseline", password_inputs=0)
    assert _page_logged_in(ok, label) is True


def test_ensure_session_precheck_skips_browser_when_creds_missing():
    tmp = Path(tempfile.mkdtemp())
    profile = Profile(site="migou", base_url="https://migou.test.mioffice.cn",
                      login=LoginConfig(mode="credential", login_url="https://x/login",
                                        steps=CAS_STEPS))
    try:
        ensure_session(profile, {"username": "u"}, force=True, check=False,
                       session_file=str(tmp / "migou.json"))
    except LoginError as exc:
        assert "VTA_CRED_MIGOU__PASSWORD" in str(exc), exc
    else:
        raise AssertionError("缺凭据时应在拉起浏览器前失败")


def test_permission_wall_is_not_logged_in():
    denied = FakePage(url="https://migou.test.mioffice.cn/powerError",
                      body_text="抱歉，您没有此功能权限！请联系管理员进行功能开通")
    assert _page_logged_in(denied, LoginConfig()) is False
    ok = FakePage(url="https://migou.test.mioffice.cn/cost/baseline", body_text="成本测算")
    assert _page_logged_in(ok, LoginConfig()) is True


def test_cost_url_resolves_to_migou_profile():
    # 自包含:profile 是业务侧数据(不入库),用临时 workspace 构造同 host 多系统,
    # 验证按 url_paths 最长前缀区分 migou / ebuy,而不是依赖本机 workspace/profiles。
    from scripts.ui_run import _profile_for_url

    tmp = Path(tempfile.mkdtemp())
    (tmp / "profiles").mkdir()

    def _write(name: str, url_paths: list[str]) -> None:
        (tmp / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump({
            "site": name,
            "base_url": "https://migou.test.mioffice.cn",
            "defaults": {"url_paths": url_paths},
        }), encoding="utf-8")

    _write("migou", ["/cost", "/purchase"])
    _write("ebuy", ["/v2"])
    old = workspace.workspace_root()
    workspace.set_workspace(tmp)
    try:
        profile = _profile_for_url(tmp, "https://migou.test.mioffice.cn/cost/baseline?tab=manual")
        assert profile is not None and profile.site == "migou", profile
        ebuy = _profile_for_url(tmp, "https://migou.test.mioffice.cn/v2/#/")
        assert ebuy is not None and ebuy.site == "ebuy", ebuy
    finally:
        workspace.set_workspace(old)


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("ALL PASS")


if __name__ == "__main__":
    main()
