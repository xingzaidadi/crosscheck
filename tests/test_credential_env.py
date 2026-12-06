"""凭据解析:环境变量优先、value_from: env:VAR、缺键判定。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.login import credential_value, missing_credential_keys  # noqa: E402


def test_yaml_alias_resolution():
    assert credential_value("account", {"username": "yaml-user"}) == ("username", "yaml-user")
    assert credential_value("password", {"pwd": "p"}) == ("pwd", "p")


def test_env_overrides_yaml(monkeypatch):
    monkeypatch.setenv("VTA_CRED_MYSITE__ACCOUNT", "env-user")
    found, value = credential_value("account", {"account": "yaml-user"}, site="mysite")
    assert found == "account"
    assert value == "env-user"


def test_env_alias_is_considered(monkeypatch):
    monkeypatch.setenv("VTA_CRED_MYSITE__USERNAME", "alias-user")
    assert credential_value("account", {}, site="mysite")[1] == "alias-user"


def test_value_from_env_prefix(monkeypatch):
    monkeypatch.setenv("MY_PLATFORM_PASSWORD", "s3cret")
    assert credential_value("env:MY_PLATFORM_PASSWORD", {}) == ("MY_PLATFORM_PASSWORD", "s3cret")
    assert credential_value("env:MISSING_VAR", {}) == (None, None)


def test_missing_keys_skip_optional_and_honor_env(monkeypatch):
    steps = [
        {"fill": {"value_from": "account"}},
        {"fill": {"value_from": "password", "optional": True}},
    ]
    monkeypatch.delenv("VTA_CRED_MYSITE__ACCOUNT", raising=False)
    assert missing_credential_keys(steps, {}, site="mysite") == ["account"]
    monkeypatch.setenv("VTA_CRED_MYSITE__ACCOUNT", "u")
    assert missing_credential_keys(steps, {}, site="mysite") == []
