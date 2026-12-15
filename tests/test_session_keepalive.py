"""登录态保活:能自动续期的续期,需要人工的给出可执行兜底,绝不泄露 cookie/密码。"""
import time
from pathlib import Path
from types import SimpleNamespace

import core.login
from core.session_keepalive import (
    classify_login_wall,
    keepalive,
    remediation_for,
    should_retry_auth,
)


def _profile(tmp_path: Path, mode: str = "credential") -> SimpleNamespace:
    return SimpleNamespace(
        site="demo", credential_site="demo", base_url="https://example.test",
        session_file=str(tmp_path / ".auth" / "demo.json"),
        login=SimpleNamespace(mode=mode, login_url="https://example.test/login",
                              liveness_url="https://example.test", steps=[]),
    )


def test_credential_profile_refreshes_session(monkeypatch, tmp_path: Path):
    profile = _profile(tmp_path)

    def fake_ensure(prof, creds=None, *, force=False, check=True, session_file=None):
        path = Path(session_file or prof.session_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"cookies": []}', encoding="utf-8")
        return str(path)

    monkeypatch.setattr(core.login, "ensure_session", fake_ensure)
    result = keepalive(profile, {"username": "u"})
    assert result.status == "refreshed"
    assert result.wall == ""
    assert Path(result.session_file).is_file()
    # 结果对象只带路径与状态,不带任何 cookie 值。
    assert "cookies" not in str(result.to_dict())


def test_existing_live_session_is_reused(monkeypatch, tmp_path: Path):
    profile = _profile(tmp_path)
    path = Path(profile.session_file)
    path.parent.mkdir(parents=True)
    path.write_text("{}", encoding="utf-8")
    stale = time.time() - 60
    import os
    os.utime(path, (stale, stale))

    monkeypatch.setattr(core.login, "ensure_session", lambda *a, **k: str(path))
    result = keepalive(profile)
    assert result.status == "reused"
    assert result.session_file == str(path)


def test_manual_profile_without_session_needs_human_login(tmp_path: Path):
    profile = _profile(tmp_path, mode="manual")
    result = keepalive(profile)
    assert result.status == "needs_manual"
    assert result.wall == "sso"
    assert any("crosscheck login" in item for item in result.remediation)


def test_login_failure_is_classified_with_remediation(monkeypatch, tmp_path: Path):
    profile = _profile(tmp_path)

    def boom(*args, **kwargs):
        raise core.login.LoginError("登录页提示: 请输入图形验证码")

    monkeypatch.setattr(core.login, "ensure_session", boom)
    result = keepalive(profile)
    assert result.status == "failed"
    assert result.wall == "captcha"
    assert result.reason.startswith("LoginError")
    assert any("验证码" in item or "captcha" in item.lower() for item in result.remediation)


def test_wall_classification_covers_sso_mfa_permission_expired():
    assert classify_login_wall(url="https://cas.example.test/login?service=x") == "sso"
    assert classify_login_wall(text="请完成短信验证后继续") == "mfa"
    assert classify_login_wall(text="当前用户没有此功能权限") == "permission"
    assert classify_login_wall(reason="会话超时,请重新登录") == "expired"
    assert classify_login_wall(url="https://example.test/home") == ""


def test_remediation_never_embeds_credential_values(tmp_path: Path):
    profile = _profile(tmp_path, mode="manual")
    items = remediation_for(profile, "sso", {"password": "top-secret-should-not-appear"})
    assert items
    assert not any("top-secret" in item for item in items)


def test_retry_policy_only_for_serial_auth_required():
    assert should_retry_auth("AUTH_REQUIRED") is True
    assert should_retry_auth("AUTH_REQUIRED", concurrent=True) is False
    assert should_retry_auth("AUTH_REQUIRED", already_retried=True) is False
    assert should_retry_auth("PASSED") is False
    assert should_retry_auth("") is False


def test_case_run_auth_recovery_falls_back_to_manual_for_sso(monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run
    import scripts.ui_run as ui_run

    profile = _profile(tmp_path, mode="manual")
    monkeypatch.setattr(ui_run, "_profile_for_url", lambda ws, url: profile)
    recovery = case_run._auth_recovery(
        SimpleNamespace(session=""), tmp_path, "https://example.test/list",
        reason="login page detected (sso)")
    assert recovery["status"] == "needs_manual"
    assert recovery["wall"] == "sso"
    assert recovery["remediation"]
    assert "session" not in recovery


def test_case_run_auth_recovery_skips_without_profile(monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run
    import scripts.ui_run as ui_run

    monkeypatch.setattr(ui_run, "_profile_for_url", lambda ws, url: None)
    recovery = case_run._auth_recovery(
        SimpleNamespace(session=""), tmp_path, "https://example.test/list")
    assert recovery["status"] == "skipped"
    assert recovery["reason"]


def test_retry_after_auth_reruns_once_with_recovered_session(monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run

    monkeypatch.setattr(case_run, "_auth_recovery",
                        lambda *a, **k: {"status": "refreshed", "session_file": "s.json"})
    seen: list[str] = []

    def rerun(session: str) -> dict:
        seen.append(session)
        return {"status": "PASSED"}

    result = case_run._retry_after_auth(
        {"status": "AUTH_REQUIRED", "reason": "login page detected"},
        SimpleNamespace(session="", no_session_refresh=False), tmp_path,
        "https://example.test/list", concurrent=False, rerun=rerun)
    assert seen == ["s.json"]
    assert result["status"] == "PASSED"
    assert result["auth_recovery"]["retried"] is True


def test_retry_after_auth_keeps_original_when_human_needed(monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run

    monkeypatch.setattr(case_run, "_auth_recovery",
                        lambda *a, **k: {"status": "needs_manual", "wall": "sso",
                                         "remediation": ["人工登录一次"]})
    out = case_run._retry_after_auth(
        {"status": "AUTH_REQUIRED"}, SimpleNamespace(session="", no_session_refresh=False),
        tmp_path, "https://example.test/list", concurrent=False,
        rerun=lambda session: {"status": "SHOULD_NOT_RUN"})
    assert out["status"] == "AUTH_REQUIRED"
    assert out["auth_recovery"]["status"] == "needs_manual"
    assert out["remediation"] == ["人工登录一次"]


def test_retry_after_auth_skips_concurrent_and_no_refresh(tmp_path: Path):
    import scripts.case_run as case_run

    def rerun(session):
        raise AssertionError("并发/no-session-refresh 不应重跑")

    concurrent = case_run._retry_after_auth(
        {"status": "AUTH_REQUIRED"}, SimpleNamespace(session="", no_session_refresh=False),
        tmp_path, "u", concurrent=True, rerun=rerun)
    assert concurrent["status"] == "AUTH_REQUIRED"
    no_refresh = case_run._retry_after_auth(
        {"status": "AUTH_REQUIRED"}, SimpleNamespace(session="", no_session_refresh=True),
        tmp_path, "u", concurrent=False, rerun=rerun)
    assert no_refresh["status"] == "AUTH_REQUIRED"
