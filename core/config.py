"""读取 <workspace>/config/db.yaml、credentials.yaml。真实值不入库(见 .gitignore)。"""
from __future__ import annotations

import os
import re
from typing import Any

import yaml

from core.workspace import config_dir


def _load(name: str) -> dict[str, Any]:
    path = config_dir() / name
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def db_config() -> dict[str, Any]:
    """
    返回 db.yaml 内容。支持两种结构:
      - 老式:{readonly: {dsn}, write: {dsn}}(sqlite 测试)
      - 新式:{databases: {<名>: {host,port,user,password,database}}}(真实多库)
    """
    return _load("db.yaml")


def db_params(name: str) -> dict[str, Any] | None:
    """按库名取显式连接参数(host/port/user/password/database)。没有则 None。
    口令零落盘:环境变量 VTA_CRED_DB_<NAME>__<KEY>(如 VTA_CRED_DB_ORDERS__PASSWORD)逐键覆盖 db.yaml。"""
    cfg = _load("db.yaml")
    dbs = cfg.get("databases") or {}
    p = {**(dbs.get(name) or {}), **_env_credentials(f"db_{name}")}
    if not p:
        return None
    # 挡掉占位
    if any("TODO" in str(v) for v in p.values()):
        return None
    return p


def readonly_dsn() -> str:
    """兼容老式 sqlite 测试:返回 readonly.dsn。"""
    cfg = _load("db.yaml")
    ro = (cfg.get("readonly") or {}).get("dsn", "")
    return ro if ro and "TODO" not in ro else ""


def credentials() -> dict[str, Any]:
    return _load("credentials.yaml")


def _env_site_key(site: str) -> str:
    """站点名 → 环境变量前缀片段:非字母数字转 _,大写。"""
    return re.sub(r"[^0-9A-Za-z]+", "_", str(site or "")).strip("_").upper()


def _env_credentials(site: str) -> dict[str, Any]:
    """从环境变量读某站点凭据(运行时注入、内存持有、绝不落盘)。
    约定:VTA_CRED_<SITE>__<KEY>=值,如 VTA_CRED_SHOP__ACCOUNT=xxx。
    这是凭据口径的代码固化 —— 凭据可运行时传入、用完随进程消失,不写进 credentials.yaml。"""
    prefix = f"VTA_CRED_{_env_site_key(site)}__"
    out: dict[str, Any] = {}
    for env_key, val in os.environ.items():
        if env_key.startswith(prefix) and val != "":
            out[env_key[len(prefix):].lower()] = val
    return out


def site_credentials(site: str) -> dict[str, Any]:
    """取某站点账号。供 B 模式声明式登录用;没有则空。
    优先级:环境变量(VTA_CRED_<SITE>__<KEY>,零落盘)覆盖 credentials.yaml;
    两者都有时逐键合并、env 胜出 —— 保证运行时注入的凭据不必写盘也能登录。"""
    cfg = _load("credentials.yaml")
    merged = dict((cfg.get("sites") or {}).get(site) or {})
    merged.update(_env_credentials(site))   # env 优先,零落盘
    return merged
