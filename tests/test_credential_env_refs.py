"""阶段 D:凭据只写引用 ``${ENV:VAR}`` + 发布包明文凭据检查。

配置里保留引用、真实口令运行时注入;发布包构建时扫描配置类文件里的明文凭据,
占位符与 ``${ENV:VAR}`` 引用放行。
"""
from __future__ import annotations

import json
from pathlib import Path

from core import config, workspace
from scripts.build_release import content_secret_reason


def _use_empty_workspace(tmp_path: Path) -> Path:
    workspace.set_workspace(str(tmp_path))
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    return tmp_path


def test_env_ref_resolves_and_unset_ref_drops_key(monkeypatch):
    monkeypatch.setenv("VTA_TEST_DB_PASSWORD", "runtime-secret")
    assert config.resolve_env_refs({"password": "${ENV:VTA_TEST_DB_PASSWORD}", "user": "u"}) == {
        "password": "runtime-secret", "user": "u"}
    assert config.resolve_env_refs({"password": "${ENV:VTA_TEST_UNSET_VAR}"}) == {}
    assert config.resolve_env_refs(["${ENV:VTA_TEST_DB_PASSWORD}", "plain"]) == [
        "runtime-secret", "plain"]


def test_db_params_resolve_env_reference(tmp_path, monkeypatch):
    root = _use_empty_workspace(tmp_path)
    (root / "config" / "db.yaml").write_text(
        "databases:\n  orders:\n    host: h\n    user: u\n    database: orders\n"
        "    password: ${ENV:VTA_TEST_DB_PASSWORD}\n", encoding="utf-8")
    monkeypatch.setenv("VTA_TEST_DB_PASSWORD", "runtime-secret")
    for key in ("VTA_CRED_DB_ORDERS__PASSWORD",):
        monkeypatch.delenv(key, raising=False)
    params = config.db_params("orders")
    assert params["password"] == "runtime-secret"
    monkeypatch.delenv("VTA_TEST_DB_PASSWORD")
    # 引用解析不到时丢掉该键,而不是把 "${ENV:...}" 当口令用
    assert "password" not in config.db_params("orders")


def test_site_credentials_resolve_env_reference(tmp_path, monkeypatch):
    root = _use_empty_workspace(tmp_path)
    (root / "config" / "credentials.yaml").write_text(
        "sites:\n  shop:\n    account: '${ENV:VTA_TEST_ACCOUNT}'\n", encoding="utf-8")
    monkeypatch.setenv("VTA_TEST_ACCOUNT", "alice")
    for key in ("VTA_CRED_SHOP__ACCOUNT",):
        monkeypatch.delenv(key, raising=False)
    assert config.site_credentials("shop") == {"account": "alice"}


def _config_file(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_release_scan_allows_placeholder_and_env_ref(tmp_path):
    assert content_secret_reason(_config_file(
        tmp_path, "a.yaml", "db:\n  password: ${ENV:DB_PASSWORD}\n")) is None
    assert content_secret_reason(_config_file(
        tmp_path, "b.yaml", "db:\n  password: TODO\n")) is None
    assert content_secret_reason(_config_file(
        tmp_path, "c.json", json.dumps({"token": "<fill-me>"}))) is None


def test_release_scan_rejects_plaintext_credential(tmp_path):
    reason = content_secret_reason(_config_file(
        tmp_path, "d.yaml", "db:\n  password: hunter2plain\n"))
    assert reason and "plaintext credential" in reason
    reason = content_secret_reason(_config_file(
        tmp_path, "e.json", json.dumps({"api_key": "abcdef123456"})))
    assert reason and "api_key" in reason
    # 非配置类文件不在扫描范围(代码里的变量名/函数参数不误报)
    assert content_secret_reason(_config_file(
        tmp_path, "f.txt", "password: whatever")) is None
