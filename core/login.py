"""
登录态获取。两种模式(由 profile 的 login.mode 决定):

  A  manual     —— 开有头浏览器,人工登一次(含 2FA/验证码/SSO/两段式),回车后保存 storageState。
                   换账号 = 换 session 文件;最省心,能过一切登录墙(含企业 SSO/两段式)。
  B  credential —— 声明式自动登录:按 login.steps 填账密、点登录,保存 storageState。
                   只适合简单账密页。账密从 config/credentials.yaml 的 sites.<site> 取。

无论哪种,结果都是一份 .auth/<site>.json;之后 probe/回放复用它,失效才重登。
存活性校验:打开 liveness_url,看 logged_in_selector 是否在、或是否被打回 /login。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import json
import os
import re
import time

from core import registry
from core.browser_session import SessionOptions, open_session
from core.observability import notify, observe_swallowed
from core.profile import Profile
from core.wait_policy import WAIT, pause


class LoginError(RuntimeError):
    pass


class LoginPageNotReady(LoginError):
    """登录页没按预期出现(选择器超时)。换 locale/选择器候选后值得再试一次。"""


# profile 的 value_from 与 credentials.yaml/env 的键名历史口径不一致:
# 有的步骤写 account/third,有的写 username/act_as。登录前统一按别名解析,
# 不要求用户为了对齐某个 profile 而改凭据键名。
CREDENTIAL_ALIASES: dict[str, tuple[str, ...]] = {
    "account": ("account", "username", "user"),
    "username": ("username", "account", "user"),
    "user": ("user", "username", "account"),
    "third": ("third", "act_as", "as"),
    "act_as": ("act_as", "third", "as"),
    "as": ("as", "act_as", "third"),
    "password": ("password", "passwd", "pwd"),
}


def credential_value(key: str, creds: dict | None, site: str = "") -> tuple[str | None, Any]:
    """按 value_from 取凭据值,容忍 account/username、third/act_as 等同义键。

    取值优先级:profile 显式 ``value_from: env:VAR`` → 环境变量
    ``VTA_CRED_<SITE>__<KEY>``(零落盘)→ credentials.yaml 同义键。
    环境变量优先于 YAML,便于 CI/临时排障时不改文件、也避免明文口令落盘。
    """
    if isinstance(key, str) and key.lower().startswith("env:"):
        var = key[4:]
        value = os.environ.get(var)
        return (var, value) if value not in (None, "") else (None, None)
    for name in CREDENTIAL_ALIASES.get(str(key), (str(key),)):
        if site:
            env_value = os.environ.get(credential_env_name(site, name))
            if env_value not in (None, ""):
                return name, env_value
        value = (creds or {}).get(name)
        if value not in (None, ""):
            return name, value
    return None, None


def credential_env_name(site: str, key: str) -> str:
    """凭据键 → 环境变量名:VTA_CRED_<SITE>__<KEY>。"""
    site_part = re.sub(r"[^0-9A-Za-z]+", "_", str(site or "")).strip("_").upper()
    return f"VTA_CRED_{site_part}__{str(key).upper()}"


def _missing_credential_message(keys: list[str], site: str = "") -> str:
    names = "、".join(sorted({str(k) for k in keys}))
    envs = "、".join(credential_env_name(site, k) for k in sorted({str(k) for k in keys}))
    site_part = f"站点 {site} 的" if site else ""
    return (f"{site_part}自动登录缺少凭据: {names}。"
            f"可设置环境变量 {envs}(零落盘),"
            f"或在 config/credentials.yaml 对应 sites 下补齐;"
            f"也可运行 crosscheck login --url <URL> --headed 手动登录一次并复用登录态。")


def _selectors(spec: dict) -> list[str]:
    """步骤里的 selector 支持单字符串,也支持候选列表(多语言 placeholder 等)。"""
    raw = spec.get("selector")
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw if item]
    return [str(raw)] if raw else []


def _resolve_selector(page: Any, spec: dict, default_timeout: int = 15000) -> str:
    """返回第一个可见的候选选择器;单候选直接返回,不做额外等待。"""
    selectors = _selectors(spec)
    if not selectors:
        raise LoginError(f"步骤缺少 selector: {spec!r}")
    if len(selectors) == 1:
        return selectors[0]
    deadline = time.time() + default_timeout / 1000
    while time.time() < deadline:
        for selector in selectors:
            try:
                if page.locator(selector).first.is_visible():
                    return selector
            except Exception as exc:  # noqa: BLE001  单个候选不合法就试下一个
                observe_swallowed("login._resolve_selector", exc)
        pause(page, WAIT.micro)
    raise LoginPageNotReady(f"登录页元素都不匹配,候选: {selectors}")


def _run_steps(page: Any, steps: list[dict], creds: dict | None, shot=None,
               site: str = "") -> None:
    """
    跑声明式步骤:登录(B 模式)和检索操作共用同一套。
    page 只需支持 goto/fill/click/press/select_option/wait_*,故可脱离浏览器单测。
    shot(name): 可选截图回调,遇到 {screenshot: 名} 步骤时调用。
    site: 出错时用于拼出准确的环境变量名。
    """
    creds = creds or {}
    for step in steps:
        if not isinstance(step, dict) or len(step) != 1:
            raise LoginError(f"每个步骤必须是单键字典,如 {{fill: {{...}}}};得到: {step!r}")
        action, spec = next(iter(step.items()))
        if action == "goto":
            page.goto(spec["url"], wait_until="domcontentloaded")
        elif action == "fill":
            val = spec.get("value")
            if val is None and "value_from" in spec:
                key = spec["value_from"]
                _found, val = credential_value(key, creds, site=site)
                if val is None:
                    if spec.get("optional"):
                        continue
                    raise LoginError(_missing_credential_message([key], site))
            if val is None:
                if spec.get("optional"):
                    continue
                raise LoginError(f"fill 步骤缺少 value / value_from: {spec!r}")
            if spec.get("optional"):
                try:
                    page.fill(_resolve_selector(page, spec), str(val))
                except Exception as exc:  # noqa: BLE001  可选字段(如代测他人账号)页面上不存在
                    observe_swallowed("login._run_steps", exc)
                    continue
            else:
                page.fill(_resolve_selector(page, spec), str(val))
        elif action == "click":
            page.click(_resolve_selector(page, spec), timeout=spec.get("timeout", 10000))
        elif action == "select":  # 原生 <select> 下拉;自定义下拉用 click 序列
            page.select_option(_resolve_selector(page, spec),
                               label=spec.get("label"), value=spec.get("value"))
        elif action == "press":
            page.press(_resolve_selector(page, spec), spec["key"])
        elif action == "wait_for":
            page.wait_for_selector(_resolve_selector(page, spec), timeout=spec.get("timeout", 15000))
        elif action == "wait_ms":
            ms = spec.get("ms", 1000) if isinstance(spec, dict) else spec
            page.wait_for_timeout(int(ms))
        elif action == "screenshot":
            name = spec if isinstance(spec, str) else spec.get("name", "step")
            if shot:
                shot(name)
        else:
            raise LoginError(
                f"未知步骤: {action!r}"
                "(支持 goto/fill/click/select/press/wait_for/wait_ms/screenshot)")


def missing_credential_keys(steps: list[dict], creds: dict | None, site: str = "") -> list[str]:
    """登录步骤要用(value_from)但凭据里没有的键。纯函数:登录前先判,缺了就不去撞登录页。

    别名口径与运行时一致:profile 写 account,凭据里叫 username 也算命中;
    标了 optional 的步骤(如"代测他人账号")缺值不阻塞登录。
    """
    missing: set[str] = set()
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        for spec in step.values():
            if not isinstance(spec, dict) or not spec.get("value_from") or spec.get("optional"):
                continue
            _found, value = credential_value(spec["value_from"], creds, site=site)
            if value in (None, ""):
                missing.add(str(spec["value_from"]))
    return sorted(missing)


def _page_logged_in(page, cfg) -> bool:
    """当前 page 是否处于已登录。

    判定顺序:
      1. 配了 logged_in_selector → 看它在不在;
      2. 否则 URL 还停在 /login、/signin 或 CAS 认证页(castest .../login?service=)→ 未登录;
      3. 页面上仍可见密码输入框 → 未登录(防止"URL 变了但表单还在");
      4. 跳到 /powerError 等无权限页 → 视为不可用;
      5. 其余视为已登录。
    """
    if cfg.logged_in_selector:
        try:
            return page.locator(cfg.logged_in_selector).count() > 0
        except Exception:  # noqa: BLE001
            return False
    url = str(getattr(page, "url", "") or "").lower()
    if "/login" in url or "/signin" in url or "/auth" in url:
        return False
    if _permission_wall(page):
        return False
    try:
        if page.locator('input[type="password"]').count() > 0:
            return False
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("login._page_logged_in", exc)
    return True


def _permission_wall(page) -> str:
    """登录成功但账号没有目标功能权限时返回页面提示,否则空串。

    真实系统会跳到 /powerError 并显示"抱歉,您没有此功能权限";若当成已登录,
    后续用例会全部 FAIL,看起来像产品缺陷,实际是账号权限问题。
    """
    url = str(getattr(page, "url", "") or "").lower()
    body = ""
    try:
        if page.locator("body").count() > 0:
            body = (page.locator("body").inner_text(timeout=1000) or "").strip()
    except Exception:  # noqa: BLE001
        body = ""
    if "/powererror" in url or "没有此功能权限" in body:
        return (body or "页面跳转到 /powerError")[:200]
    return ""


def _check_live(profile: Profile, session_file: str) -> bool:
    """用保存的登录态打开 liveness_url,判断是否仍登录。"""
    cfg = profile.login
    url = cfg.liveness_url or profile.base_url
    if not url:
        return True  # 没给判活地址,无法校验,乐观放行(probe 阶段抓不到再暴露)
    with open_session(SessionOptions(headless=True, storage_state=session_file)) as session:
        page = session.page
        live = False
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            pause(page, WAIT.list)
            live = _page_logged_in(page, cfg)
        except Exception:  # noqa: BLE001
            live = False
    return live


def session_metadata(session_file: str) -> dict[str, Any]:
    """Return non-secret storage-state metadata for diagnostics."""
    path = Path(session_file)
    if not path.is_file():
        return {"exists": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"exists": True, "valid_json": False}
    return {"exists": True, "valid_json": True, "origins": len(data.get("origins") or []),
            "cookies": len(data.get("cookies") or []), "mtime": path.stat().st_mtime,
            "age_seconds": max(0, time.time() - path.stat().st_mtime)}


def _manual_login(profile: Profile, session_file: str, poll_seconds: int = 240) -> None:
    """
    A 模式:开有头浏览器,人工登一次。
      - 交互式终端(TTY):等你按回车。
      - 非 TTY(经 Bash 工具跑,拿不到你的键入):浏览器弹出你登,我轮询登录状态直到成功/超时。
    """
    import sys as _sys

    cfg = profile.login
    Path(session_file).parent.mkdir(parents=True, exist_ok=True)
    with open_session(SessionOptions(headless=False)) as session:
        page = session.page
        page.goto(cfg.login_url or profile.base_url, wait_until="domcontentloaded")
        notify(f"【手动登录 · {profile.site}】浏览器已打开: {cfg.login_url or profile.base_url}")
        notify("  请在浏览器里完成登录(含 2FA/验证码/SSO/两段式)。")

        if _sys.stdin and _sys.stdin.isatty():
            notify("  完成后回到终端按回车…")
            try:
                input()
            except EOFError:
                page.wait_for_timeout(poll_seconds * 1000)
        else:
            notify(f"  我在 {poll_seconds}s 内轮询登录状态,登录成功即自动保存…")
            import time
            deadline = time.time() + poll_seconds
            ok = False
            while time.time() < deadline:
                pause(page, WAIT.login)
                try:
                    if _page_logged_in(page, cfg):
                        ok = True
                        break
                except Exception as exc:  # noqa: BLE001
                    observe_swallowed("login.manual_poll", exc)
            notify("  检测到已登录。" if ok else "  ⚠ 轮询超时,仍按当前状态保存(可能未登录)。")

        pause(page, WAIT.settle)
        session.context.storage_state(path=session_file)
    notify(f"  ✓ 登录态已保存 → {session_file}")


def _login_locales(cfg: Any) -> list[str | None]:
    """登录页语言尝试顺序:显式配置优先,否则 system → en-US → zh-CN。"""
    explicit = str(getattr(cfg, "locale", "") or "").strip()
    if explicit:
        return [explicit]
    return [None, "en-US", "zh-CN"]


def _credential_login(profile: Profile, creds: dict | None, session_file: str,
                      headless: bool = False) -> None:
    cfg = profile.login
    if not cfg.steps:
        raise LoginError("mode=credential 但 profile 未配置 login.steps")
    missing = missing_credential_keys(cfg.steps, creds, site=profile.credential_site)
    if missing:
        raise LoginError(_missing_credential_message(missing, profile.credential_site))
    Path(session_file).parent.mkdir(parents=True, exist_ok=True)
    # 同一份 profile 在英文/中文登录页上的 placeholder 不同:元素没出现就换语言重试,
    # 凭据被拒/无权限这类"页面已经出来了"的失败不重试,直接报。
    tried: list[str] = []
    for locale in _login_locales(cfg):
        try:
            _credential_login_once(profile, creds, session_file, headless=headless, locale=locale)
            return
        except LoginPageNotReady as exc:
            reason = str(exc).splitlines()[0][:160]
            tried.append(f"{locale or 'system'}: {reason}")
            notify(f"  登录页在当前语言({locale or 'system'})下未就绪,换语言重试…({reason})")
    raise LoginPageNotReady(
        "自动登录找不到登录页元素(已尝试语言: " + "、".join(tried) + ")。"
        "请核对 profile login.steps 的选择器,或显式设置 login.locale。")


def _credential_login_once(profile: Profile, creds: dict | None, session_file: str, *,
                           headless: bool = False, locale: str | None = None) -> None:
    cfg = profile.login
    api_denials: list[dict[str, Any]] = []

    def _capture_denial(response) -> None:
        """CAS 登录成功但下发 service ticket 被拒时,把服务端原因带出来。"""
        try:
            if "getST" not in str(response.url):
                return
            if int(response.status) < 400:
                return
            message = ""
            try:
                payload = response.json()
                message = str(payload.get("message") or payload.get("enMessage") or "")
                status = payload.get("status")
                if status is not None:
                    message = f"[{status}] {message}"
            except Exception as exc:  # noqa: BLE001
                observe_swallowed("login._capture_denial", exc)
            api_denials.append({"status": int(response.status), "message": message[:300]})
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("login._capture_denial", exc)
            return

    options = SessionOptions(headless=headless)
    if locale:
        options = SessionOptions(headless=headless, extra_context={"locale": locale})
    with open_session(options) as session:
        page = session.page
        page.on("response", _capture_denial)
        page.goto(cfg.login_url or profile.base_url, wait_until="domcontentloaded")
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        try:
            _run_steps(page, cfg.steps, creds, site=profile.credential_site)
        except PlaywrightTimeoutError as exc:
            raise LoginPageNotReady(
                f"登录步骤超时: {str(exc).splitlines()[0][:160]}") from exc
        pause(page, WAIT.page_boot)
        wall = _permission_wall(page)
        if wall:
            raise LoginError(
                f"账号已登录,但没有目标功能权限: {wall}。"
                "请使用有权限的账号,或联系管理员开通该功能/加入特权测试账号。")
        if api_denials:
            reason = "；".join(
                f"HTTP {item['status']} {item['message']}".strip() for item in api_denials[:2])
            raise LoginError(
                f"账号认证成功,但访问目标系统被拒绝(getST): {reason}。"
                "这通常是账号权限/特权测试身份问题,不是密码错误;"
                "请换有权限的账号或联系管理员处理。")
        if not _page_logged_in(page, cfg):
            detail = ""
            try:
                body = page.locator("body").inner_text(timeout=2000)
                lines = [line.strip() for line in body.splitlines() if line.strip()]
                detail = " | ".join(lines[-8:])[:300]
            except Exception as exc:  # noqa: BLE001
                observe_swallowed("login.read_body_detail", exc)
            raise LoginError(
                "自动登录未成功:提交后仍停留在登录页"
                + (f",页面提示: {detail}" if detail else "")
                + "。请核对账号/密码,或运行 crosscheck login --url <URL> --headed 手动登录。")
        session.context.storage_state(path=session_file)
    notify(f"  ✓ 自动登录完成,登录态已保存 → {session_file}")


def login_preflight(profile: Profile, creds: dict | None = None,
                    session_file: str | None = None) -> dict[str, Any]:
    """登录前体检:站点、凭据键是否齐全、登录态是否落盘/新鲜,以及可执行的补救动作。

    只报告键名与状态,**绝不返回值**。供 AUTH_REQUIRED 报告和 `crosscheck login` 共用。
    """
    creds = dict(creds or {})
    session_file = str(session_file or profile.session_file)
    credential_site = profile.credential_site
    metadata = session_metadata(session_file)
    missing = missing_credential_keys(profile.login.steps, creds, site=credential_site)
    envs = [credential_env_name(credential_site, key) for key in missing]
    actions: list[str] = []
    if missing:
        actions.append(f"设置环境变量 {'、'.join(envs)}(零落盘)")
        actions.append(f"或在 workspace/config/credentials.yaml 的 sites.{credential_site} 下补齐 "
                       + "、".join(missing))
    actions.append("或运行 crosscheck login --url <URL> --headed 手动登录一次(保存登录态)")
    return {
        "site": profile.site,
        "credential_site": credential_site,
        "mode": profile.login.mode,
        "base_url": profile.base_url,
        "login_url": profile.login.login_url or profile.base_url,
        "liveness_url": profile.login.liveness_url or profile.base_url,
        "session_file": session_file,
        "session": {key: value for key, value in metadata.items() if key != "mtime"},
        "credential_keys": sorted(creds),
        "missing_credential_keys": missing,
        "missing_env": envs,
        "can_credential_login": not missing,
        "remediation": actions,
    }


def login_manually(profile: Profile, session_file: str | None = None,
                   timeout_seconds: int = 240) -> str:
    """开有头浏览器人工登录一次,并验证保存下来的登录态确实可用。"""
    session_file = str(session_file or profile.session_file)
    _manual_login(profile, session_file, poll_seconds=timeout_seconds)
    if not _check_live(profile, session_file):
        raise LoginError("人工登录后登录态校验未通过:确认浏览器里已完成登录,"
                         "并检查 profile 的 liveness_url / logged_in_selector。")
    return session_file


def ensure_session(profile: Profile, creds: dict | None = None, *,
                   force: bool = False, check: bool = True,
                   session_file: str | None = None,
                   headless: bool = False) -> str:
    """
    确保有可用登录态,返回 session 文件路径。
      - 已有且存活 → 直接复用;
      - force 或已失效 → 按 mode 重登(A 人工 / B 声明式);
    session_file 可指定(多角色:每角色一份登录态);默认用 profile.session_file。
    headless=True 时凭据登录不开可见窗口(自动化跑批不应弹浏览器)。
    """
    session_file = session_file or profile.session_file
    metadata = session_metadata(session_file)
    ttl = profile.login.session_ttl_minutes
    expired = bool(ttl and metadata.get("age_seconds", 0) > int(ttl) * 60)
    if not force and not expired and Path(session_file).exists():
        if not check or _check_live(profile, session_file):
            notify(f"  复用已有登录态: {session_file}")
            return session_file
        notify("  已有登录态已失效,重新登录。")

    mode = profile.login.mode
    fn = registry.get("login_mode", mode)
    if fn is None:
        raise LoginError(f"未知 login.mode: {mode!r}(支持 {' / '.join(registry.keys('login_mode'))})")
    # 凭据模式:在拉起浏览器之前就判缺键,直接给出可执行补救,不白撞一次登录页。
    if mode == "credential":
        missing = missing_credential_keys(profile.login.steps, creds, site=profile.credential_site)
        if missing:
            raise LoginError(_missing_credential_message(missing, profile.credential_site))
        # 凭据登录可以无头执行:自动化跑批不让浏览器窗口弹出/抢占焦点。
        _credential_login(profile, creds, session_file, headless=headless)
    else:
        fn(profile, creds, session_file)

    if check and not _check_live(profile, session_file):
        raise LoginError("登录后存活性校验未通过:确认 login_url / liveness_url / "
                         "logged_in_selector 是否正确。")
    return session_file


# 登录模式收口到通用注册表的 "login_mode" kind,统一 (profile, creds, session_file) 签名;
# 加模式(如 token/oidc)只需 registry.register("login_mode", "token", fn),或 workspace/plugins 追加。
registry.register("login_mode", "manual", lambda profile, creds, session_file: _manual_login(profile, session_file))
registry.register("login_mode", "credential", _credential_login)
