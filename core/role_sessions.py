"""多角色会话注册与切换（通用、零业务）。

系统的登录页若有「模拟他人账号」输入框（profile 里 ``value_from: act_as``），
同一基础账号 + 不同 act_as = 不同登录身份。本模块只做通用的多角色会话管理：

  * ``actor_session_path(site, actor)``：每个角色一份独立登录态
    ``<auth>/<site>__act_<actor>.json``（与 core.engine 的 login_as 步骤同一命名），
    从不改基础会话 ``<auth>/<site>.json`` —— 所以"切回原账号"就是继续用基础会话；
  * ``parse_role_actors(items)``：解析 CLI 的 ``role=账号`` 列表；
  * ``ensure_role_sessions(profile, role_actors)``：逐角色用
    ``{**站点凭据, act_as: actor}`` 调 ``ensure_session``（credential 模式，
    headless），逐角色捕获失败不中断；结果只回显角色键、act_as 账号与会话路径，
    不回显任何凭据值。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from core.workspace import auth_dir

# 模拟账号走登录页输入框填进去的"他人用户名或邮箱账号"，只允许安全字符避免路径穿越
_ACTOR_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
_SITE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def actor_session_path(site: str, actor: str, *, auth_root: Path | None = None) -> Path:
    site_name = str(site or "").strip()
    actor_name = str(actor or "").strip()
    if not _SITE_RE.match(site_name):
        raise ValueError(f"站点名不合法: {site!r}")
    if not _ACTOR_RE.match(actor_name):
        raise ValueError(f"模拟账号不合法(只允许字母/数字/_.@-): {actor!r}")
    root = Path(auth_root) if auth_root is not None else auth_dir()
    return root / f"{site_name}__act_{actor_name}.json"


def parse_role_actors(items: list[str] | tuple[str, ...] | None) -> dict[str, str]:
    roles: dict[str, str] = {}
    for raw in items or []:
        text = str(raw or "").strip()
        if "=" not in text:
            raise ValueError(f"角色映射必须写成 role=账号: {text!r}")
        role, _, actor = text.partition("=")
        role, actor = role.strip(), actor.strip()
        if not role or not actor:
            raise ValueError(f"角色或账号为空: {text!r}")
        if role in roles:
            raise ValueError(f"角色重复: {role}")
        roles[role] = actor
    if not roles:
        raise ValueError("至少需要一个 --role role=账号")
    return roles


def ensure_role_sessions(profile: Any, role_actors: dict[str, str], *,
                         ensure_fn: Callable[..., Any] | None = None,
                         credentials: dict | None = None,
                         auth_root: Path | None = None,
                         headless: bool = True) -> dict:
    """逐角色确保登录态；一个角色失败不拖垮其余角色。不打印/不回显凭据值。"""
    if ensure_fn is None:
        from core.login import ensure_session
        ensure_fn = ensure_session
    site = profile.site
    if credentials is None:
        from core.config import site_credentials
        cred_site = getattr(profile, "credential_site", None) or site
        credentials = site_credentials(cred_site) or {}
    rows: list[dict] = []
    failed: list[str] = []
    for role, actor in role_actors.items():
        session = ""
        try:
            session = str(actor_session_path(site, actor, auth_root=auth_root))
            creds = {**credentials, "act_as": actor}
            ensure_fn(profile, creds, session_file=session, headless=headless)
        except Exception as exc:  # noqa: BLE001  单个角色失败记入结果，继续其余角色
            rows.append({"role": role, "act_as": actor, "session": session, "ok": False,
                         "error": str(exc)[:200]})
            failed.append(role)
            continue
        rows.append({"role": role, "act_as": actor, "session": session, "ok": True, "error": ""})
    return {"site": site, "ok": not failed, "roles": rows, "failed": failed}
