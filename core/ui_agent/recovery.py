"""Bounded recovery strategies for semantic UI actions."""
from __future__ import annotations

import re
from core.observability import observe_swallowed
from core.ui_exec import CLICK_SYNONYMS
from core.wait_policy import WAIT, pause
from typing import Callable


def locator_candidates(page, label: str):
    escaped = re.compile(re.escape(label), re.I)
    candidates = [
        ("button_exact", page.get_by_role("button", name=label, exact=True)),
        ("link_exact", page.get_by_role("link", name=label, exact=True)),
        ("text_exact", page.get_by_text(label, exact=True)),
        # HiUI 语义定位:图标按钮只有 aria-label 契约,文案按钮常把文字包进 span,
        # 组件库类名是比裸文本更稳的一层锚点(放在模糊文本之前)。
        ("hi_aria", page.locator(
            f'[class*="hi-v5"] [aria-label="{label}"], '
            f'[class*="hi-v5-btn"][aria-label="{label}"], '
            f'[class*="hi-v5-link"][aria-label="{label}"]')),
        ("hi_text", page.locator(
            '[class*="hi-v5-btn"], [class*="hi-v5-link"]').filter(has_text=label)),
        ("button_fuzzy", page.get_by_role("button", name=escaped)),
        ("link_fuzzy", page.get_by_role("link", name=escaped)),
        ("text_fuzzy", page.get_by_text(label, exact=False)),
        ("title_or_aria", page.locator(f'[aria-label*="{label}"], [title*="{label}"]')),
    ]
    for index, frame in enumerate(getattr(page, "frames", [])[1:], start=1):
        try:
            candidates.extend([
                (f"frame_{index}_button", frame.get_by_role("button", name=escaped)),
                (f"frame_{index}_link", frame.get_by_role("link", name=escaped)),
                (f"frame_{index}_text", frame.get_by_text(label, exact=False)),
            ])
        except Exception as exc:
            observe_swallowed("recovery.locator_candidates", exc)
            continue
    return candidates


def _try_click(page, label: str, *, budget: int,
               record: Callable[[dict], None] | None,
               events: list[dict], healed_from: str | None = None):
    """在候选定位器里逐个尝试点击;命中返回 (strategy, True),否则 (最后策略, False)。"""
    tried = 0
    for strategy, locator in locator_candidates(page, label):
        if tried >= budget:
            break
        tried += 1
        event = {"strategy": strategy, "target": label, "ok": False}
        if healed_from:
            event["healed_from"] = healed_from
        try:
            candidate = locator.first
            if candidate.count() == 0:
                event["reason"] = "not_found"
            else:
                candidate.scroll_into_view_if_needed(timeout=1200)
                candidate.click(timeout=3000)
                event["ok"] = True
                events.append(event)
                if record:
                    record(event)
                return strategy, True
        except Exception as exc:
            event["reason"] = str(exc)[:240]
            if "intercepts pointer" in str(exc).lower() or "not visible" in str(exc).lower():
                try:
                    page.keyboard.press("Escape")
                    pause(page, WAIT.micro)
                    event["recovery"] = "dismiss_overlay_with_escape"
                except Exception as exc2:  # noqa: BLE001
                    observe_swallowed("recovery.recover_and_click", exc2)
        events.append(event)
        if record:
            record(event)
    return "exhausted", False


def recover_and_click(page, label: str, *, attempts: int = 3,
                      record: Callable[[dict], None] | None = None) -> dict:
    """按候选定位器点击;原文找不到时按只读同义词自愈一次,并在结果里标记 healed。

    同义自愈只覆盖 CLICK_SYNONYMS 里的只读操作(搜索/查询、重置/清空等),
    报告用 ``healed={"from": 原词, "to": 命中词}`` 记录漂移,便于回写用例。
    """
    events: list[dict] = []
    plans = [(label, None)]
    plans.extend((synonym, label) for synonym in CLICK_SYNONYMS.get(label, ()))
    budget = attempts * 4
    for candidate_label, healed_from in plans:
        strategy, ok = _try_click(page, candidate_label, budget=budget, record=record,
                                  events=events, healed_from=healed_from)
        if ok:
            result = {"ok": True, "strategy": strategy, "events": events}
            if healed_from:
                result["strategy"] = "synonym"
                result["healed"] = {"from": healed_from, "to": candidate_label}
            return result
    return {"ok": False, "strategy": "exhausted", "events": events,
            "error": f"unable to locate clickable target: {label}"}
