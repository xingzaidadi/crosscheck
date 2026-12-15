"""登录态保活与登录墙分类:无人值守跑批时,登录态过期要能自动恢复或给出可执行兜底。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core.observability import observe_swallowed


# 分类顺序即优先级:权限墙/凭证被拒先说清楚,再看会话过期、二次验证、SSO、验证码。
_WALL_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("permission", ("没有此功能权限", "无权限", "权限不足", "permission denied", "forbidden")),
    ("credential", ("getst", "账号认证成功", "密码错误", "账号或密码", "credential")),
    ("expired", ("登录已过期", "会话过期", "session expired", "会话超时", "请重新登录")),
    ("mfa", ("短信验证", "动态码", "二次验证", "双因子", "authenticator", "two-factor", "mfa", "otp")),
    ("sso", ("单点登录", "统一认证", "统一身份", "sso", "saml", "oauth", "passport",
             "/cas/", "caslogin", "cas-login", " idp")),
    ("captcha", ("captcha", "图形验证", "验证码", "滑块", "人机验证", "geetest", "turnstile")),
)


@dataclass
class KeepaliveResult:
    status: str                       # reused | refreshed | needs_manual | failed
    reason: str = ""
    wall: str = ""
    session_file: str = ""
    remediation: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _host_is_sso(url: str) -> bool:
    """sso./cas./idp./passport./login./auth. 这类主机名本身就是统一登录入口。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == token or host.startswith(token + ".")
               for token in ("sso", "cas", "idp", "passport", "login", "auth"))


def classify_login_wall(*, url: str = "", text: str = "", reason: str = "") -> str:
    """把登录墙归到 permission/credential/expired/mfa/sso/captcha;无法判断返回空串。"""
    blob = f"{url}\n{text}\n{reason}".lower()
    for kind, terms in _WALL_PATTERNS:
        if any(term in blob for term in terms):
            return kind
    return "sso" if _host_is_sso(url) else ""


def remediation_for(profile: Any, wall: str, creds: dict | None = None) -> list[str]:
    """给出可直接执行的兜底路径;只列动作,不打印任何凭据值。"""
    cfg = getattr(profile, "login", None)
    login_url = str(getattr(cfg, "login_url", "") or getattr(profile, "base_url", "") or "<URL>")
    items = [f"运行 crosscheck login --url {login_url} --headed 手动完成一次登录"
             "(含 SSO/验证码/二次验证),登录态会保存并复用"]
    if wall == "sso":
        items.append("企业 SSO:确认 IdP 账号可用;登录后无需重复输入,直接复用 .auth 登录态")
    elif wall == "captcha":
        items.append("图形/滑块验证码无法自动求解:用 --headed + --interactive-login 人工接管一次")
    elif wall == "mfa":
        items.append("二次验证(短信/OTP)需人工完成一次;自动化跑批请改用免 MFA 的测试账号")
    elif wall == "permission":
        items.append("账号无目标功能权限:换有权限的账号,或联系管理员开通该功能")
    elif wall == "credential":
        items.append("核对凭据:设置 VTA_CRED_<SITE>__<KEY> 环境变量,或补齐 credentials.yaml")
    elif wall == "expired":
        items.append("登录态已过期:已尝试自动重登;若仍失败,改为 --headed 人工登录一次")
    try:
        from core.login import login_preflight
        pre = login_preflight(profile, creds)
        items.extend(pre.get("remediation") or [])
    except Exception as exc:  # noqa: BLE001  体检失败不影响主结论
        observe_swallowed("session_keepalive.remediation", exc)
    return list(dict.fromkeys(items))


def keepalive(profile: Any, creds: dict | None = None, *, session_file: str | None = None,
              force: bool = False) -> KeepaliveResult:
    """检活并按需重登。credential 模式可无人值守续期;manual 模式缺态时要求人工登录。"""
    from core.login import ensure_session

    path = Path(str(session_file or profile.session_file))
    mode = str(getattr(getattr(profile, "login", None), "mode", "manual") or "manual")
    existed = path.is_file()
    before = path.stat().st_mtime if existed else None
    if mode != "credential" and not existed and not force:
        return KeepaliveResult("needs_manual", "manual 模式且尚无登录态", "sso", str(path),
                               remediation_for(profile, "sso", creds))
    try:
        ensure_session(profile, creds, force=force, session_file=str(path))
    except Exception as exc:  # noqa: BLE001  LoginError/OSError/ValueError 都收敛成可执行结论
        reason = f"{type(exc).__name__}: {exc}"
        wall = classify_login_wall(reason=reason)
        status = "failed" if mode == "credential" else "needs_manual"
        return KeepaliveResult(status, reason[:300], wall, str(path),
                               remediation_for(profile, wall, creds))
    after = path.stat().st_mtime if path.is_file() else None
    refreshed = force or not existed or after != before
    return KeepaliveResult("refreshed" if refreshed else "reused",
                           "已重登并保存登录态" if refreshed else "登录态仍有效,已复用",
                           "", str(path), [])


def should_retry_auth(status: str, *, concurrent: bool = False,
                      already_retried: bool = False) -> bool:
    """AUTH_REQUIRED 且未并发、未重试过时才允许"重登后重跑一次"。"""
    return str(status or "") == "AUTH_REQUIRED" and not concurrent and not already_retried
