"""PR3 回归:登录探测加权评分(LoginSignal)与 AUTH_UNCERTAIN 口径。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.ui_agent.auth import (
    login_signal,
    looks_like_login,
    wait_for_human_login,
)


@pytest.fixture()
def page():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        pg = browser.new_page()
        try:
            yield pg
        finally:
            browser.close()


def load(page, tmp_path, body: str, *, title: str = "", name: str = "index.html"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>",
        encoding="utf-8")
    page.goto(path.as_uri())
    return path


def test_genuine_login_page_is_login(page, tmp_path):
    load(page, tmp_path,
         "<form><input placeholder='用户名'><input type='password'>"
         "<button>登录</button><a>忘记密码</a></form>",
         title="登录")
    signal = login_signal(page)
    assert signal.level == "login"
    assert signal.score >= 4
    assert "visible_password:+4" in signal.reasons
    assert looks_like_login(page) is True


def test_hidden_password_on_business_page_is_not_login(page, tmp_path):
    rows = "".join(f"<tr><td>订单{i}</td></tr>" for i in range(6))
    load(page, tmp_path,
         f"<h1>订单列表</h1><div style='display:none'><input type='password'></div>"
         f"<table><tbody>{rows}</tbody></table><button>退出登录</button>",
         title="订单管理")
    signal = login_signal(page)
    assert signal.level == "not_login"
    assert looks_like_login(page) is False
    assert signal.evidence["hidden_password"] == 1
    assert signal.evidence["visible_password"] == 0


def test_ambiguous_sso_page_is_uncertain(page, tmp_path):
    load(page, tmp_path,
         "<h1>统一身份认证</h1><p>请使用统一身份认证登录</p><a>立即登录</a>",
         title="统一认证中心")
    signal = login_signal(page)
    assert signal.level == "uncertain"
    assert 2 <= signal.score < 4
    # uncertain 不得触发旧的"登录页"拦截口径。
    assert looks_like_login(page) is False


def test_login_title_alone_is_uncertain_not_login(page, tmp_path):
    load(page, tmp_path, "<h1>欢迎</h1>", title="登录")
    signal = login_signal(page)
    assert signal.level == "uncertain"
    assert "login_title:+2" in signal.reasons


def test_visible_password_alone_is_login(page, tmp_path):
    load(page, tmp_path, "<input type='password'>")
    assert login_signal(page).level == "login"


def test_login_url_path_is_only_a_weak_signal(page, tmp_path):
    load(page, tmp_path, "<h1>欢迎</h1>", name="login/index.html")
    signal = login_signal(page)
    assert "login_url:+3" in signal.reasons
    assert signal.level == "uncertain"


def test_login_url_plus_title_becomes_login(page, tmp_path):
    load(page, tmp_path, "<h1>欢迎</h1>", title="登录", name="login/index.html")
    assert login_signal(page).level == "login"


def test_login_log_url_is_not_treated_as_login_path(page, tmp_path):
    rows = "".join(f"<tr><td>2026-12-{i:02d}</td></tr>" for i in range(5))
    load(page, tmp_path, f"<h1>登录日志</h1><table><tbody>{rows}</tbody></table>",
         name="login-log/index.html")
    signal = login_signal(page)
    assert "login_url:+3" not in signal.reasons
    assert signal.level == "not_login"


def test_signal_to_dict_is_report_ready(page, tmp_path):
    load(page, tmp_path, "<h1>欢迎</h1>", title="登录")
    payload = login_signal(page).to_dict()
    assert set(payload) == {"level", "score", "reasons", "evidence"}
    assert payload["level"] == "uncertain"


def test_wait_for_human_login_passes_non_login_page(page, tmp_path):
    load(page, tmp_path, "<h1>订单列表</h1>")
    assert wait_for_human_login(page, timeout_seconds=5) is True


def test_wait_for_human_login_times_out_on_login_page(page, tmp_path, monkeypatch):
    import core.ui_agent.auth as auth_mod
    monkeypatch.setattr(auth_mod, "pause", lambda *_args, **_kwargs: None)
    load(page, tmp_path, "<input type='password'><button>登录</button>", title="登录")
    assert wait_for_human_login(page, timeout_seconds=0.2) is False


def test_mark_auth_uncertain_only_overrides_unjudged_non_definitive_results():
    from scripts.agent_test import _mark_auth_uncertain
    blocked = {"status": "BLOCKED", "assertions": []}
    _mark_auth_uncertain(blocked, "uncertain")
    assert blocked["status"] == "AUTH_UNCERTAIN"
    assert "authentication" in blocked["error"]
    assert _mark_auth_uncertain({"status": "PASSED", "assertions": []},
                                "uncertain")["status"] == "PASSED"
    assert _mark_auth_uncertain({"status": "FAILED", "assertions": []},
                                "uncertain")["status"] == "FAILED"
    judged = {"status": "INCONCLUSIVE", "assertions": [{"kind": "equals"}]}
    assert _mark_auth_uncertain(judged, "uncertain")["status"] == "INCONCLUSIVE"
    assert _mark_auth_uncertain({"status": "BLOCKED", "assertions": []},
                                "not_login")["status"] == "BLOCKED"


def test_auth_uncertain_maps_to_blocked_in_verdict_tables():
    from core.acceptance_gate import _TECHNICAL_VERDICT
    from core.case_execution import _VERDICT
    from core.case_orchestration import _VERDICT as _ORCH_VERDICT
    assert _TECHNICAL_VERDICT["AUTH_UNCERTAIN"] == "BLOCKED"
    assert _VERDICT["AUTH_UNCERTAIN"] == "BLOCKED"
    assert _ORCH_VERDICT["AUTH_UNCERTAIN"] == "BLOCKED"


def test_business_page_with_hidden_password_runs_instead_of_auth_required(tmp_path):
    from scripts.agent_test import run
    page_file = tmp_path / "orders.html"
    page_file.write_text(
        "<!doctype html><html><head><title>订单管理</title></head><body>"
        "<h1>订单列表</h1><div style='display:none'><input type='password'></div>"
        "<p>登录后查看更多订单</p>"
        "</body></html>", encoding="utf-8")
    args = SimpleNamespace(
        url=page_file.as_uri(), instruction="确认“订单列表”显示",
        workspace=str(tmp_path / "workspace"), role="default", session="",
        risk_policy="read_only", allow_write=False, write_scope="",
        allow_destructive=False, run_id="login-signal-run", max_steps=6,
        headed=False, no_persist=True, no_session_refresh=True,
        interactive_login=True,
    )
    report = run(args)
    # 业务页没有被误拦成 AUTH_REQUIRED,而是正常执行完。
    assert report["status"] not in {"AUTH_REQUIRED", "AUTH_UNCERTAIN"}
    assert report["login_signal"]["level"] == "uncertain"
    assert report["login_signal"]["evidence"]["hidden_password"] == 1
    # "确认某某显示"是弱可见性断言,按既定口径不得单独判绿(见弱断言不门禁),
    # 因此这里只会是"执行完成但无法判定"的 INCONCLUSIVE。
    assert report["status"] == "INCONCLUSIVE"
