"""
凭据运行时注入(零落盘)验证:账密可经环境变量 VTA_CRED_<SITE>__<KEY> 注入,
内存持有、绝不写进 credentials.yaml;env 优先于 yaml、逐键合并。
这是冲 9.5「无人值守自动登录」的安全口径固化 —— 凭据运行时传入、用完随进程消失。

跑:python tests/test_credentials_env.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import workspace, config  # noqa: E402


def _empty_workspace():
    """指向一个无 credentials.yaml 的空 workspace,证明纯 env 也能拿到凭据。"""
    d = tempfile.mkdtemp(prefix="vta_cred_env_")
    workspace.set_workspace(d)
    return Path(d)


def _clear_env():
    for k in list(os.environ):
        if k.startswith("VTA_CRED_"):
            del os.environ[k]


def test_env_only_no_file():
    _empty_workspace()
    _clear_env()
    os.environ["VTA_CRED_MIGOU__ACCOUNT"] = "liusixing"
    os.environ["VTA_CRED_MIGOU__PASSWORD"] = "secret"
    creds = config.site_credentials("migou")
    assert creds == {"account": "liusixing", "password": "secret"}, creds
    # 空值不注入
    os.environ["VTA_CRED_MIGOU__THIRD"] = ""
    assert "third" not in config.site_credentials("migou")


def test_site_name_normalization():
    _empty_workspace()
    _clear_env()
    # 站点名含点/横线 → 规整为 _ 再大写
    os.environ["VTA_CRED_MIGOU_TEST_MIOFFICE_CN__ACCOUNT"] = "u"
    creds = config.site_credentials("migou.test.mioffice.cn")
    assert creds.get("account") == "u", creds


def test_env_overrides_yaml():
    d = _empty_workspace()
    _clear_env()
    cfgdir = d / "config"
    cfgdir.mkdir(parents=True, exist_ok=True)
    (cfgdir / "credentials.yaml").write_text(
        "sites:\n  migou:\n    account: fileacct\n    password: filepwd\n", encoding="utf-8")
    # 只覆盖 password,account 仍从 yaml 合并进来
    os.environ["VTA_CRED_MIGOU__PASSWORD"] = "envpwd"
    creds = config.site_credentials("migou")
    assert creds == {"account": "fileacct", "password": "envpwd"}, creds


def test_no_env_falls_back_to_yaml():
    d = _empty_workspace()
    _clear_env()
    cfgdir = d / "config"
    cfgdir.mkdir(parents=True, exist_ok=True)
    (cfgdir / "credentials.yaml").write_text(
        "sites:\n  migou:\n    account: only_file\n", encoding="utf-8")
    assert config.site_credentials("migou") == {"account": "only_file"}


def test_credentials_never_written_to_disk():
    # 零落盘铁律:注入 env 凭据并取用后,workspace 下不得出现任何含该密码的新文件。
    d = _empty_workspace()
    _clear_env()
    os.environ["VTA_CRED_MIGOU__PASSWORD"] = "ZZ_must_not_persist_42"
    config.site_credentials("migou")
    leaked = []
    for root, _dirs, files in os.walk(d):
        for f in files:
            p = Path(root) / f
            try:
                if "ZZ_must_not_persist_42" in p.read_text(encoding="utf-8", errors="ignore"):
                    leaked.append(str(p))
            except Exception:
                pass
    assert leaked == [], f"凭据泄漏到磁盘: {leaked}"


def test_db_password_from_env():
    # 库口令同样零落盘:db.yaml 只写连接,口令经 VTA_CRED_DB_<NAME>__PASSWORD 注入、逐键覆盖。
    d = _empty_workspace()
    _clear_env()
    (d / "config").mkdir(parents=True, exist_ok=True)
    (d / "config" / "db.yaml").write_text(
        "databases:\n  orders:\n    host: h\n    user: u\n    database: orders\n", encoding="utf-8")
    assert "password" not in config.db_params("orders")
    os.environ["VTA_CRED_DB_ORDERS__PASSWORD"] = "dbpwd"
    assert config.db_params("orders") == {"host": "h", "user": "u", "database": "orders", "password": "dbpwd"}
    assert config.db_params("missing") is None


def main():
    try:
        test_env_only_no_file()
        test_site_name_normalization()
        test_env_overrides_yaml()
        test_no_env_falls_back_to_yaml()
        test_credentials_never_written_to_disk()
        test_db_password_from_env()
        print("test_credentials_env: ALL PASS")
    finally:
        _clear_env()
        workspace.set_workspace(workspace.REPO_ROOT)  # 还原,别影响别的用例


if __name__ == "__main__":
    main()
