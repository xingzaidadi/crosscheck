"""声明式「动作后置条件」等待(P0-2):用可声明、可审计的条件替代固定时长。

背景:旧回放靠「点击后等渲染 + 固定 settle」,不同接口快慢不同,写死时长要么慢、
要么抖。这里把等待语义化,每个动作可带 ``post_conditions``:

  text_present    : 页面出现指定文案(写操作成功提示)
  text_absent     : 指定文案消失
  dialog_visible  : 弹窗/抽屉出现
  dialog_closed   : 弹窗/抽屉关闭(点「确定」后)
  element_visible : 指定选择器可见
  url_change      : URL 发生变化(需给 from)
  dom_idle        : DOM 静默(mutation idle,无新变化持续 quiet_ms)

推断规则(编译器从步骤语义推断):
  点「保存/提交/创建/发布/删除…」→ dom_idle + 期望提示文案(text_present)
  点「确定/确认/关闭」           → dialog_closed
  点「编辑/查看/详情/打开…」      → dom_idle
  结构化动作(选行/翻页/切页签/进详情)→ dom_idle

等待原语只做「等」不做断言:超时返回 ok=False,绝不抛异常改变用例裁决。
固定等待仍走 ``core/wait_policy.pause``,本模块不出现裸等待。
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable

from core.observability import observe_swallowed
from core.wait_policy import WAIT, pause

# 写操作提交类点击:成功后接口/提示通常是异步的。
_SUBMIT_TOKENS = ("保存", "提交", "创建", "发布", "删除", "作废", "撤回", "确认提交", "确认创建")
# 二次确认类点击:主要信号是弹窗关闭。
_CONFIRM_TEXTS = {"确定", "确认", "关闭", "取消"}
# 导航/打开类点击:主要信号是区域/路由重渲染。
_NAV_TOKENS = ("编辑", "查看", "详情", "明细", "进入", "打开", "跳转", "配置", "新增")
# 结构化动作:选行/翻页/切页签/进详情后都要等页面稳定。
_STRUCTURED_KINDS = {"open_first_record", "select_row", "select_first_row",
                     "go_to_page", "switch_tabs", "check_row", "row_button",
                     "row_menu", "reload", "back", "prepare_filter"}

_DEFAULT_DIALOG_SELECTOR = ("[role=dialog],dialog,.modal,.hi-v5-modal,"
                            ".hi-v5-drawer,.hi-v5-drawer-content")
_QUOTED = re.compile(r"[“‘\"《【]([^”’\"》】]{2,60})[”’\"》】]")
_SUCCESS_HINT = ("成功", "已完成", "已保存", "已提交", "已创建", "已删除",
                 "失败", "错误", "必填", "不能为空", "已确认")


def _expected_messages(expected_text: str) -> list[str]:
    """从预期文本里取「提示成功/失败」类文案,作为写操作后的等待目标。"""
    messages: list[str] = []
    for match in _QUOTED.finditer(str(expected_text or "")):
        value = match.group(1).strip()
        if value and any(token in value for token in _SUCCESS_HINT) and value not in messages:
            messages.append(value)
    return messages


def infer_action_post_conditions(action: dict[str, Any], expected_text: str = "") -> list[dict[str, Any]]:
    """按动作语义推断后置条件;显式 ``post_conditions`` 优先于推断。"""
    explicit = action.get("post_conditions")
    if explicit:
        return [dict(item) for item in explicit]
    kind = str(action.get("action") or "")
    text = str(action.get("text") or action.get("name") or "").strip()
    conditions: list[dict[str, Any]] = []
    if kind in _STRUCTURED_KINDS:
        conditions.append({"kind": "dom_idle"})
    elif kind == "click":
        if text in _CONFIRM_TEXTS:
            conditions.append({"kind": "dialog_closed"})
        elif any(token in text for token in _SUBMIT_TOKENS):
            conditions.append({"kind": "dom_idle"})
            messages = _expected_messages(expected_text)
            if messages:
                conditions.append({"kind": "text_present", "text": messages[0]})
        elif any(token in text for token in _NAV_TOKENS):
            conditions.append({"kind": "dom_idle"})
    # 去重(保序)。
    seen: set[str] = set()
    unique = []
    for item in conditions:
        key = f"{item.get('kind')}|{item.get('text')}|{item.get('selector')}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _normalize(value: str) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _body_text(page: Any) -> str:
    try:
        body = page.locator("body")
        if body.count():
            return body.first.inner_text(timeout=3000)
    except Exception as exc:  # noqa: BLE001  读正文失败按空处理,继续轮询
        observe_swallowed("ui_post_conditions.body_text", exc)
    return ""


def _any_visible(page: Any, selector: str) -> bool:
    try:
        locator = page.locator(selector)
        for index in range(min(locator.count(), 6)):
            if locator.nth(index).is_visible():
                return True
    except Exception as exc:  # noqa: BLE001  探测失败按不可见处理,继续轮询
        observe_swallowed("ui_post_conditions.any_visible", exc)
    return False


def _dom_idle_js() -> str:
    """返回一个在「DOM 静默 quiet_ms」或「到达 timeout_ms」时 resolve 的 Promise。

    用 MutationObserver 观察 body 子树;没有新变更持续 quiet_ms 即视为稳定。
    """
    return r"""
({quiet_ms, timeout_ms}) => new Promise((resolve) => {
  const started = Date.now();
  let last = Date.now();
  let observer = null;
  try {
    observer = new MutationObserver(() => { last = Date.now(); });
    observer.observe(document.body, {subtree: true, childList: true,
                                      attributes: true, characterData: true});
  } catch (err) { resolve(0); return; }
  const timer = setInterval(() => {
    const now = Date.now();
    if (now - last >= quiet_ms || now - started >= timeout_ms) {
      clearInterval(timer);
      try { observer.disconnect(); } catch (err) { /* ignore */ }
      resolve(now - started);
    }
  }, 40);
});
"""


def _poll(page: Any, check: Callable[[], bool], deadline: float) -> bool:
    while True:
        if check():
            return True
        if time.time() >= deadline:
            return False
        pause(page, WAIT.micro)


def _wait_one(page: Any, condition: dict[str, Any], deadline: float) -> dict[str, Any]:
    kind = str(condition.get("kind") or "")
    started = time.time()
    remaining_ms = max(200, int((deadline - started) * 1000))
    result: dict[str, Any] = {"kind": kind}
    if condition.get("text"):
        result["text"] = condition.get("text")
    if condition.get("selector"):
        result["selector"] = condition.get("selector")
    try:
        if kind == "text_present":
            needle = _normalize(condition.get("text") or "")
            ok = bool(needle) and _poll(page, lambda: needle in _normalize(_body_text(page)), deadline)
        elif kind == "text_absent":
            needle = _normalize(condition.get("text") or "")
            ok = bool(needle) and _poll(page, lambda: needle not in _normalize(_body_text(page)), deadline)
        elif kind == "dialog_visible":
            selector = str(condition.get("selector") or _DEFAULT_DIALOG_SELECTOR)
            ok = _poll(page, lambda: _any_visible(page, selector), deadline)
        elif kind == "dialog_closed":
            selector = str(condition.get("selector") or _DEFAULT_DIALOG_SELECTOR)
            ok = _poll(page, lambda: not _any_visible(page, selector), deadline)
        elif kind == "element_visible":
            selector = str(condition.get("selector") or "")
            if selector:
                ok = _poll(page, lambda: _any_visible(page, selector), deadline)
            else:
                needle = _normalize(condition.get("text") or "")
                ok = bool(needle) and _poll(
                    page, lambda: needle in _normalize(_body_text(page)), deadline)
        elif kind == "element_hidden":
            selector = str(condition.get("selector") or "")
            ok = bool(selector) and _poll(page, lambda: not _any_visible(page, selector), deadline)
        elif kind == "url_change":
            source = str(condition.get("from") or "")
            if not source:
                result.update({"ok": True, "skipped": True,
                               "error": "url_change 需要 from,未提供则跳过"})
                return result
            ok = _poll(page, lambda: page.url != source, deadline)
        elif kind == "dom_idle":
            quiet = int(condition.get("quiet_ms") or 300)
            page.evaluate(_dom_idle_js(), {"quiet_ms": quiet, "timeout_ms": remaining_ms})
            ok = True
        else:
            result.update({"ok": False, "skipped": True,
                           "error": f"未知后置条件 {kind}"})
            return result
        result["ok"] = bool(ok)
        result["elapsed_ms"] = int((time.time() - started) * 1000)
        if not ok:
            result["error"] = f"后置条件超时：{kind}"
        return result
    except Exception as exc:  # noqa: BLE001  等待失败不改变用例裁决,只记账
        observe_swallowed(f"ui_post_conditions.{kind}", exc)
        result.update({"ok": False, "elapsed_ms": int((time.time() - started) * 1000),
                       "error": str(exc)[:160]})
        return result


def wait_post_conditions(page: Any, conditions: list[dict[str, Any]],
                         timeout_ms: int) -> list[dict[str, Any]]:
    """按顺序等待一组后置条件,共享一个总超时。返回每个条件的等待结果。"""
    if not conditions:
        return []
    deadline = time.time() + max(0.2, int(timeout_ms) / 1000)
    return [_wait_one(page, condition, deadline) for condition in conditions]
