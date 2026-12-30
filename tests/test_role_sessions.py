"""多角色会话注册与切换：act_as 登录态命名、CLI role=账号 解析、逐角色登录与失败隔离。"""
from __future__ import annotations

import json

import pytest

from core.role_sessions import (
    actor_session_path,
    ensure_role_sessions,
    parse_role_actors,
)
from scripts import role_switch as role_cli


class _FakeProfile:
    def __init__(self, site: str = "site-a") -> None:
        self.site = site


def test_actor_session_path_names_and_rejects_unsafe_actors(tmp_path):
    path = actor_session_path("migou", "alice@example.com", auth_root=tmp_path)
    assert path == tmp_path / "migou__act_alice@example.com.json"
    for bad in ("", "../x", "a/b", "a\\b", "a b", "a" * 65):
        with pytest.raises(ValueError):
            actor_session_path("migou", bad, auth_root=tmp_path)
    with pytest.raises(ValueError):
        actor_session_path("", "alice", auth_root=tmp_path)


def test_parse_role_actors_pairs_and_errors():
    assert parse_role_actors(["operator=alice", "approver=bob@example.com"]) == {
        "operator": "alice",
        "approver": "bob@example.com",
    }
    with pytest.raises(ValueError):
        parse_role_actors([])
    with pytest.raises(ValueError):
        parse_role_actors(["operator"])
    with pytest.raises(ValueError):
        parse_role_actors(["operator="])
    with pytest.raises(ValueError):
        parse_role_actors(["operator=alice", "operator=bob"])


def test_ensure_role_sessions_builds_act_as_credentials_per_role(tmp_path):
    calls = []

    def fake_ensure(profile, creds, *, session_file, headless):
        calls.append({"profile": profile, "creds": dict(creds), "session_file": session_file,
                      "headless": headless})
        return session_file

    profile = _FakeProfile()
    result = ensure_role_sessions(
        profile,
        {"operator": "alice", "approver": "bob"},
        ensure_fn=fake_ensure,
        credentials={"username": "base-user", "password": "secret-value"},
        auth_root=tmp_path,
    )
    assert result["ok"] is True
    assert result["failed"] == []
    assert [row["role"] for row in result["roles"]] == ["operator", "approver"]
    assert [row["act_as"] for row in result["roles"]] == ["alice", "bob"]
    assert all(row["ok"] and row["error"] == "" for row in result["roles"])
    assert [call["creds"]["act_as"] for call in calls] == ["alice", "bob"]
    assert all(call["creds"]["username"] == "base-user" for call in calls)
    assert all(call["creds"]["password"] == "secret-value" for call in calls)
    assert all(call["headless"] is True for call in calls)
    assert calls[0]["session_file"] == str(tmp_path / "site-a__act_alice.json")
    assert calls[1]["session_file"] == str(tmp_path / "site-a__act_bob.json")
    # 角色会话与基础会话分开：基础会话文件 <auth>/<site>.json 不在结果里
    assert all("site-a.json" not in row["session"] for row in result["roles"])
    # 结果只回显角色键、act_as 账号与会话路径，不回显任何凭据值
    assert "secret-value" not in json.dumps(result, ensure_ascii=False)
    assert "base-user" not in json.dumps(result["roles"], ensure_ascii=False)


def test_ensure_role_sessions_uses_profile_credential_site(tmp_path, monkeypatch):
    """profile.credential_site 指向另一站点时，默认凭据要从该站点取（不能从 profile.site）。"""
    import core.config as config_mod

    asked = []

    def fake_site_credentials(site):
        asked.append(site)
        return {"username": "base-user", "password": "secret-value"}

    monkeypatch.setattr(config_mod, "site_credentials", fake_site_credentials)

    class _CredSiteProfile(_FakeProfile):
        credential_site = "creds-site"

    seen = []

    def fake_ensure(profile, creds, *, session_file, headless):
        seen.append(dict(creds))
        return session_file

    result = ensure_role_sessions(_CredSiteProfile("migou"), {"operator": "alice"},
                                  ensure_fn=fake_ensure, auth_root=tmp_path)
    assert result["ok"] is True
    assert asked == ["creds-site"]
    assert seen[0]["username"] == "base-user"
    assert seen[0]["password"] == "secret-value"
    assert seen[0]["act_as"] == "alice"


def test_ensure_role_sessions_isolates_failures(tmp_path):
    def flaky_ensure(profile, creds, *, session_file, headless):
        if creds["act_as"] == "bob":
            raise RuntimeError("act-as 登录失败(模拟他人账号无权限)")
        return session_file

    result = ensure_role_sessions(
        _FakeProfile(), {"operator": "alice", "approver": "bob"},
        ensure_fn=flaky_ensure, credentials={"username": "u"}, auth_root=tmp_path,
    )
    assert result["ok"] is False
    assert result["failed"] == ["approver"]
    rows = {row["role"]: row for row in result["roles"]}
    assert rows["operator"]["ok"] is True
    assert rows["approver"]["ok"] is False
    assert "模拟他人账号无权限" in rows["approver"]["error"]
    assert rows["approver"]["session"] == str(tmp_path / "site-a__act_bob.json")


def test_ensure_role_sessions_rejects_unsafe_actor_per_role(tmp_path):
    called = []

    def fake_ensure(profile, creds, *, session_file, headless):
        called.append(creds["act_as"])
        return session_file

    result = ensure_role_sessions(
        _FakeProfile(), {"operator": "alice", "bad": "../escape"},
        ensure_fn=fake_ensure, credentials={"username": "u"}, auth_root=tmp_path,
    )
    assert result["ok"] is False
    assert result["failed"] == ["bad"]
    assert called == ["alice"]
    rows = {row["role"]: row for row in result["roles"]}
    assert rows["bad"]["ok"] is False
    assert rows["bad"]["session"] == ""
    assert "不合法" in rows["bad"]["error"]


def test_role_switch_cli_dry_run_prints_plan_without_login(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("VTA_WORKSPACE", str(tmp_path))
    code = role_cli.main(["--site", "migou", "--role", "operator=alice", "--role", "approver=bob",
                          "--dry-run"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["site"] == "migou"
    assert [row["act_as"] for row in payload["plan"]] == ["alice", "bob"]
    assert payload["plan"][0]["session"].endswith("migou__act_alice.json")
    assert all(not row["ok"] for row in payload["plan"])


def test_role_switch_cli_invalid_arguments_return_2(capsys):
    assert role_cli.main(["--site", "migou", "--role", "bad"]) == 2
    assert role_cli.main(["--site", "migou"]) == 2
    assert role_cli.main(["--site", "../x", "--role", "operator=alice", "--dry-run"]) == 2
    capsys.readouterr()


def test_role_switch_cli_real_run_ensures_and_writes_accounts(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("VTA_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(role_cli, "load_profile", lambda site: _FakeProfile(site))
    captured = {}

    def fake_ensure(profile, role_actors, **kwargs):
        captured["site"] = profile.site
        captured["role_actors"] = dict(role_actors)
        return {"site": profile.site, "ok": True, "failed": [],
                "roles": [{"role": r, "act_as": a, "session": f"/auth/{profile.site}__act_{a}.json",
                           "ok": True, "error": ""} for r, a in role_actors.items()]}

    written = {}

    def fake_write_accounts(site, roles):
        written[site] = dict(roles)
        return tmp_path / "accounts" / f"{site}.yaml"

    monkeypatch.setattr(role_cli, "ensure_role_sessions", fake_ensure)
    monkeypatch.setattr(role_cli, "write_accounts", fake_write_accounts)
    code = role_cli.main(["--site", "migou", "--role", "operator=alice", "--role", "approver=bob"])
    assert code == 0
    assert captured == {"site": "migou", "role_actors": {"operator": "alice", "approver": "bob"}}
    assert written == {"migou": {"operator": "/auth/migou__act_alice.json",
                                 "approver": "/auth/migou__act_bob.json"}}
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["accounts_written"] is True


def test_role_switch_cli_failure_returns_4_and_skips_accounts(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("VTA_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(role_cli, "load_profile", lambda site: _FakeProfile(site))
    monkeypatch.setattr(role_cli, "ensure_role_sessions", lambda profile, role_actors, **kw: {
        "site": profile.site, "ok": False, "failed": ["approver"],
        "roles": [
            {"role": "operator", "act_as": "alice", "session": "/auth/migou__act_alice.json",
             "ok": True, "error": ""},
            {"role": "approver", "act_as": "bob", "session": "/auth/migou__act_bob.json",
             "ok": False, "error": "登录后存活性校验未通过"},
        ]})
    written = []
    monkeypatch.setattr(role_cli, "write_accounts", lambda site, roles: written.append(site))
    code = role_cli.main(["--site", "migou", "--role", "operator=alice", "--role", "approver=bob"])
    assert code == 4
    assert written == []
    out = capsys.readouterr().out
    assert "approver" in out and "登录后存活性校验未通过" in out
