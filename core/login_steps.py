"""Generate declarative ``login.steps`` drafts from a login page DOM inventory.

The output is a *candidate*: selectors and credential keys only, never values.
It never performs a login, never touches MFA/CAPTCHA, and always marks the
draft as needing review. Credential keys reuse the existing ``value_from``
contract (username / password / act_as), so generated steps run unchanged
through ``core.login._run_steps``.
"""
from __future__ import annotations

import re
from typing import Any

from core.login import CREDENTIAL_ALIASES

_USERNAME_TOKENS = ("用户名", "账号", "帐户", "帐号", "邮箱", "手机", "工号", "用户",
                    "username", "user name", "account", "email", "phone", "login")
_PASSWORD_TOKENS = ("密码", "password", "passwd", "pwd")
_ACT_AS_TOKENS = ("他人", "其他", "代测", "other", "act_as", "act as", "impersonat")
_SUBMIT_TOKENS = ("登录", "登入", "登陆", "login", "signin", "sign in", "submit", "提交")


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _match_tokens(value: str, tokens: tuple[str, ...]) -> bool:
    low = _text(value).lower()
    compact = low.replace(" ", "")
    return any(token in low or token.replace(" ", "") in compact for token in tokens)


def _css_quote(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _input_selector(item: dict, *, fallback_type: str = "") -> str:
    placeholder = _text(item.get("placeholder"))
    if placeholder:
        return f'input[placeholder="{_css_quote(placeholder)}"]'
    name = _text(item.get("name"))
    if name:
        return f'input[name="{_css_quote(name)}"]'
    ident = _text(item.get("id"))
    if ident:
        return f'input[id="{_css_quote(ident)}"]'
    aria = _text(item.get("aria_label") or item.get("aria"))
    if aria:
        return f'input[aria-label="{_css_quote(aria)}"]'
    kind = _text(item.get("type")) or fallback_type
    return f'input[type="{_css_quote(kind)}"]' if kind else "input"


def _button_selector(item: dict) -> str:
    text = _text(item.get("text"))
    if _text(item.get("tag")).upper() == "INPUT":
        return 'input[type="submit"]'
    return f'button:has-text("{_css_quote(text)}")'


def _visible(item: dict) -> bool:
    return item.get("visible", True) is not False


def _pick_username(inputs: list[dict], used: set[int]) -> tuple[int | None, list[str]]:
    warnings: list[str] = []
    candidates = [(i, item) for i, item in enumerate(inputs)
                  if i not in used and _text(item.get("type")).lower() not in {"password", "hidden"}
                  and _match_tokens(" ".join(_text(item.get(k)) for k in
                                             ("placeholder", "name", "id", "aria_label", "label")),
                                    _USERNAME_TOKENS)]
    if not candidates:
        remaining = [(i, item) for i, item in enumerate(inputs)
                     if i not in used and _text(item.get("type")).lower() not in {"password", "hidden"}]
        if len(remaining) == 1:
            warnings.append("未识别到用户名标识，按页面上唯一的文本输入框推断，请人工核对")
            return remaining[0][0], warnings
        warnings.append("未识别到用户名输入框，请人工补充 selector")
        return None, warnings
    if len(candidates) > 1:
        warnings.append(f"识别到 {len(candidates)} 个可能的用户名输入框，仅采用第一个，请人工核对")
    return candidates[0][0], warnings


def build_login_draft(url: str, inventory: dict | None, *, site: str = "",
                      liveness_url: str = "", wait_for_timeout: int = 15000,
                      settle_ms: int = 6000) -> dict[str, Any]:
    """Turn a DOM inventory into a reviewable login draft (no secrets)."""
    inventory = inventory or {}
    inputs = [dict(item) for item in inventory.get("inputs") or []
              if isinstance(item, dict) and _visible(item)]
    buttons = [dict(item) for item in inventory.get("buttons") or []
               if isinstance(item, dict) and _visible(item)]
    warnings: list[str] = []
    used: set[int] = set()
    fields: dict[str, str | None] = {"username": None, "password": None,
                                     "act_as": None, "submit": None}

    # act_as 先于 username 判定:两者都包含"用户名"字样。
    act_as = [(i, item) for i, item in enumerate(inputs)
              if _text(item.get("type")).lower() != "password"
              and _match_tokens(" ".join(_text(item.get(k)) for k in
                                         ("placeholder", "name", "id", "aria_label", "label")),
                                _ACT_AS_TOKENS)]
    if act_as:
        index, item = act_as[0]
        used.add(index)
        fields["act_as"] = _input_selector(item)
        if len(act_as) > 1:
            warnings.append(f"识别到 {len(act_as)} 个代测/他人账号输入框，仅采用第一个，请人工核对")

    password = [(i, item) for i, item in enumerate(inputs)
                if _text(item.get("type")).lower() == "password"]
    if password:
        index, item = password[0]
        used.add(index)
        # 只有一个密码框时优先 type 选择器:不受页面语言/文案变化影响。
        fields["password"] = ('input[type="password"]' if len(password) == 1
                              else _input_selector(item))
        if len(password) > 1:
            warnings.append(f"识别到 {len(password)} 个密码输入框，仅采用第一个，请人工核对")
    else:
        warnings.append("未识别到密码输入框（password），请人工补充 selector")

    index, name_warnings = _pick_username(inputs, used)
    warnings.extend(name_warnings)
    if index is not None:
        used.add(index)
        fields["username"] = _input_selector(inputs[index])

    submit: list[tuple[int, dict]] = []
    for i, item in enumerate(buttons):
        label = _text(item.get("text"))
        if not label or label.isdigit():
            continue
        if _match_tokens(label, _SUBMIT_TOKENS) and "forget" not in label.lower() \
                and "忘记" not in label:
            submit.append((i, item))
    exact = [(i, item) for i, item in submit
             if _text(item.get("text")).replace(" ", "").lower()
             in {token.replace(" ", "") for token in _SUBMIT_TOKENS}]
    if exact:
        submit = exact
    if submit:
        fields["submit"] = _button_selector(submit[0][1])
        if len(submit) > 1:
            warnings.append(f"识别到 {len(submit)} 个可能的登录按钮，仅采用第一个，请人工核对")
    else:
        warnings.append("未识别到登录按钮（Login/登录/提交），请人工补充 selector")

    steps: list[dict[str, Any]] = []
    if fields["username"]:
        steps.append({"wait_for": {"selector": fields["username"], "timeout": wait_for_timeout}})
        steps.append({"fill": {"selector": fields["username"], "value_from": "username"}})
    if fields["password"]:
        steps.append({"fill": {"selector": fields["password"], "value_from": "password"}})
    if fields["act_as"]:
        steps.append({"fill": {"selector": fields["act_as"], "value_from": "act_as",
                               "optional": True}})
    if fields["submit"]:
        steps.append({"click": {"selector": fields["submit"], "timeout": 10000}})
        steps.append({"wait_ms": {"ms": settle_ms}})

    complete = all(fields[key] for key in ("username", "password", "submit"))
    if not complete:
        warnings.append("草稿不完整：缺少关键输入框，不能直接启用")
    return {
        "site": site,
        "url": url,
        "complete": complete,
        "needs_review": True,
        "fields": fields,
        "steps": steps,
        "warnings": warnings,
        "credential_keys": sorted({str(step["fill"]["value_from"])
                                   for step in steps if "fill" in step}),
        "notes": [
            "由登录页 DOM 自动生成，仅包含 selector 与凭据键名，不含任何凭据值",
            "启用前请人工确认 selector、跳转等待时间和 liveness_url",
            f"credential 键名别名: {', '.join(sorted(CREDENTIAL_ALIASES))}",
        ],
        "liveness_url": liveness_url,
    }


def render_profile_login_yaml(draft: dict, *, site: str = "") -> str:
    """Render a draft as a paste-ready ``login:`` section."""
    import yaml

    payload = {
        "login": {
            "mode": "credential",
            "login_url": draft.get("url") or "",
            "liveness_url": draft.get("liveness_url") or "",
            "logged_in_selector": None,
            "steps": draft.get("steps") or [],
            "needs_review": True,
            "warnings": draft.get("warnings") or [],
        }
    }
    header = [
        "# 声明式登录草稿（scripts/login_steps.py 生成）",
        f"# site: {site or draft.get('site') or '<未命名>'}",
        "# 仅含 selector 与凭据键名；凭据请写入 config/credentials.yaml 或 VTA_CRED_<SITE>__<KEY> 环境变量。",
        "# 必须人工复核后再合并到 profile；本工具不处理 MFA/CAPTCHA。",
    ]
    return "\n".join(header) + "\n" + yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)


_INVENTORY_JS = """
() => {
  const visible = (el) => {
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  const labelOf = (el) => {
    const id = el.id;
    if (id) {
      const lab = document.querySelector(`label[for="${CSS.escape(id)}"]`);
      if (lab) return (lab.innerText || '').trim();
    }
    const parent = el.closest('label');
    return parent ? (parent.innerText || '').trim() : '';
  };
  const inputs = [...document.querySelectorAll('input')].filter(visible).map((el) => ({
    tag: el.tagName, type: el.type, placeholder: el.placeholder || '',
    name: el.name || '', id: el.id || '',
    aria_label: el.getAttribute('aria-label') || '', label: labelOf(el),
    visible: true,
  }));
  const buttons = [...document.querySelectorAll('button, input[type=submit]')]
    .filter(visible).map((el) => ({
      tag: el.tagName, type: el.type || '',
      text: (el.innerText || el.value || '').trim(),
      disabled: !!el.disabled, visible: true,
    }));
  return {inputs, buttons};
}
"""


def inventory_from_page(page: Any) -> dict:
    """Collect a compact, credential-free inventory from a Playwright page."""
    result = page.evaluate(_INVENTORY_JS)
    if isinstance(result, dict):
        return {"inputs": result.get("inputs") or [], "buttons": result.get("buttons") or []}
    # 容错:某些测试替身只返回平铺元素列表。
    items = [item for item in (result or []) if isinstance(item, dict)]
    return {
        "inputs": [item for item in items if "text" not in item],
        "buttons": [item for item in items if "text" in item],
    }
