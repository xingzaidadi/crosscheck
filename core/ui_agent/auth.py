"""Scored login-page detection and one-time human handoff for profile-free runs.

旧实现只要出现隐藏的 password 输入框、或页面正文恰好包含两个登录词,就判"登录页",
把大量带隐藏登录组件的业务页误拦成 AUTH_REQUIRED。这里改为加权评分:

* 可见密码框 +4、可见用户名框 +2、登录 URL 路径 +3、登录标题 +2、
  登录专用短语每项 +1(上限 2)、重定向参数 +1;
* 隐藏密码框只 +1;表行 >=5 -3、退出登录/注销 -2、工作台等导航词 -1(负分合计封顶 -5)。

>=4 → login(确实登录页,走原有人工接管流程)
2~4 → uncertain(疑似,不阻断,继续执行并在报告标注)
<2  → not_login
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from core.observability import observe_swallowed
from core.wait_policy import WAIT, pause


LOGIN_URL = re.compile(
    r"/(?:login|signin|sign-in|sign_in|sso|passport|auth)(?:[/?#;]|$)", re.I)
LOGIN_TITLE = re.compile(r"登录|登陆|sign\s*-?\s*in|log\s*in", re.I)
LOGIN_WORD = re.compile(r"登录|登陆|sign\s*-?\s*in|log\s*in", re.I)
LOGIN_PHRASES = ("忘记密码", "记住我", "验证码", "账号登录", "密码登录",
                 "统一身份认证", "立即登录", "登录/注册", "单点登录")
USERNAME_HINTS = ("user", "account", "email", "phone", "mobile", "login",
                  "账号", "用户名", "工号", "手机", "邮箱", "登录名")
BUSINESS_NAV = ("工作台", "全部应用", "首页")

_LEVEL_LOGIN = "login"
_LEVEL_UNCERTAIN = "uncertain"
_LEVEL_NOT_LOGIN = "not_login"

_FIELD_PROBE = """() => Array.from(document.querySelectorAll('input')).map(el => {
  const style = getComputedStyle(el);
  const box = el.getBoundingClientRect();
  return {
    type: (el.type || '').toLowerCase(),
    visible: style.display !== 'none' && style.visibility !== 'hidden'
             && box.width > 0 && box.height > 0,
    hint: [el.placeholder, el.name, el.id, el.getAttribute('aria-label'),
           el.getAttribute('autocomplete')].filter(Boolean).join(' ').toLowerCase(),
  };
})"""


@dataclass(frozen=True)
class LoginSignal:
    level: str
    score: int
    reasons: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"level": self.level, "score": self.score,
                "reasons": list(self.reasons), "evidence": dict(self.evidence)}


def _probe(page) -> dict[str, Any]:
    probe: dict[str, Any] = {"url": "", "title": "", "body": "", "fields": [], "rows": 0}
    try:
        probe["url"] = str(page.url or "")
    except Exception as exc:  # noqa: BLE001  探针失败按无信号处理
        observe_swallowed("ui_agent.auth.probe_url", exc)
    try:
        probe["title"] = str(page.title() or "")
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_agent.auth.probe_title", exc)
    try:
        probe["body"] = page.locator("body").inner_text(timeout=2000)[:8000]
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_agent.auth.probe_body", exc)
    try:
        probe["fields"] = list(page.evaluate(_FIELD_PROBE) or [])
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_agent.auth.probe_fields", exc)
    try:
        probe["rows"] = int(page.locator("table tbody tr").count())
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_agent.auth.probe_rows", exc)
    return probe


def login_signal(page) -> LoginSignal:
    """对当前页面做加权登录判定;探针失败时返回 not_login(宁放行不误拦)。"""
    probe = _probe(page)
    score = 0
    reasons: list[str] = []
    body = str(probe["body"] or "")
    lowered = body.lower()
    fields = [item for item in probe["fields"] if isinstance(item, dict)]

    def add(points: int, reason: str) -> None:
        nonlocal score
        score += points
        reasons.append(f"{reason}:{points:+d}")

    visible_password = sum(1 for item in fields
                           if item.get("type") == "password" and item.get("visible"))
    hidden_password = sum(1 for item in fields
                          if item.get("type") == "password" and not item.get("visible"))
    if visible_password:
        add(4, "visible_password")
    if hidden_password:
        add(1, "hidden_password")
    if visible_password and any(
            item.get("visible") and item.get("type") != "password"
            and any(hint in str(item.get("hint") or "") for hint in USERNAME_HINTS)
            for item in fields):
        add(2, "username_field")
    if LOGIN_URL.search(probe["url"]):
        add(3, "login_url")
    if LOGIN_TITLE.search(str(probe["title"])):
        add(2, "login_title")
    phrases = [term for term in LOGIN_PHRASES if term in body]
    if phrases:
        add(min(2, len(phrases)), "login_phrases")
    if LOGIN_WORD.search(body):
        add(1, "login_word")
    if re.search(r"(?:redirect|service|returnurl)\s*=", probe["url"], re.I):
        add(1, "redirect_param")

    negatives = 0
    if int(probe["rows"] or 0) >= 5:
        negatives -= 3
        reasons.append("business_table:-3")
    if "退出登录" in body or "注销" in body:
        negatives -= 2
        reasons.append("logout_marker:-2")
    if any(term in body for term in BUSINESS_NAV):
        negatives -= 1
        reasons.append("business_nav:-1")
    negatives = max(negatives, -5)
    score += negatives

    level = (_LEVEL_LOGIN if score >= 4
             else _LEVEL_UNCERTAIN if score >= 2
             else _LEVEL_NOT_LOGIN)
    evidence = {
        "url": probe["url"], "title": probe["title"],
        "visible_password": visible_password, "hidden_password": hidden_password,
        "login_phrases": phrases, "table_rows": int(probe["rows"] or 0),
    }
    return LoginSignal(level=level, score=score, reasons=reasons, evidence=evidence)


def looks_like_login(page) -> bool:
    """兼容旧调用点:只有评分达到 login 才算登录页;uncertain 不阻断。"""
    return login_signal(page).level == _LEVEL_LOGIN


def wait_for_human_login(page, *, timeout_seconds: int = 240) -> bool:
    """等待人工完成登录:直到页面不再是确定的登录页(转为业务页或 uncertain)。"""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if login_signal(page).level != _LEVEL_LOGIN:
            return True
        pause(page, WAIT.page_boot)
    return False
