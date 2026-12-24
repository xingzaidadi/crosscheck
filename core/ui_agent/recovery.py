"""Bounded recovery strategies for semantic UI actions."""
from __future__ import annotations

import re
from core.observability import observe_swallowed
from core.wait_policy import WAIT, pause
from typing import Callable


_NEXT_PAGE_LABELS = {"下一页", "下页", "后一页", "next", "next page", "nextpage"}
_PREV_PAGE_LABELS = {"上一页", "上页", "前一页", "prev", "previous", "prev page",
                     "previous page"}
_PAGINATION_BOXES = ('[class*="pagination" i]', '[class*="pager" i]', '[class*="paging" i]')


def pagination_direction(label: str) -> str:
    """Return ``next`` / ``prev`` for a pagination step label, else ``""``."""
    value = str(label or "").strip().lower()
    if value in _NEXT_PAGE_LABELS:
        return "next"
    if value in _PREV_PAGE_LABELS:
        return "prev"
    return ""


def _pagination_candidates(page, label: str):
    """Icon-only pagination buttons(no text, no aria-label)need structural locators.

    A component-library pager renders prev/next as ``<button><svg class=
    "…-right-outlined"/></button>``; text/role-name lookups never match.  The
    selector is still scoped to the pagination container and skips disabled
    buttons, so it cannot wander off to unrelated controls.
    """
    direction = pagination_direction(label)
    if not direction:
        return []
    if direction == "next":
        arrow, edge = "right", "last-child"
    else:
        arrow, edge = "left", "first-child"
    icon_selector = ", ".join(
        f'{box} button:has(svg[class*="{arrow}" i]):not([disabled])'
        for box in _PAGINATION_BOXES)
    edge_selector = ", ".join(
        f"{box} li:{edge} button:not([disabled])" for box in _PAGINATION_BOXES)
    return [
        (f"pagination_{direction}_icon", page.locator(icon_selector)),
        (f"pagination_{direction}_edge", page.locator(edge_selector)),
    ]


def locator_candidates(page, label: str):
    escaped = re.compile(re.escape(label), re.I)
    candidates = [
        ("button_exact", page.get_by_role("button", name=label, exact=True)),
        ("link_exact", page.get_by_role("link", name=label, exact=True)),
        ("text_exact", page.get_by_text(label, exact=True)),
        ("button_fuzzy", page.get_by_role("button", name=escaped)),
        ("link_fuzzy", page.get_by_role("link", name=escaped)),
        ("text_fuzzy", page.get_by_text(label, exact=False)),
        ("title_or_aria", page.locator(f'[aria-label*="{label}"], [title*="{label}"]')),
    ]
    # 分页候选紧跟通用候选之后、帧候选之前:recover_and_click 的预算
    # (attempts * 3 = 9)仍容得下它,icon-only 的上一页/下一页才点得到。
    candidates.extend(_pagination_candidates(page, label))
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


def recover_and_click(page, label: str, *, attempts: int = 3,
                      record: Callable[[dict], None] | None = None) -> dict:
    events: list[dict] = []
    for strategy, locator in locator_candidates(page, label):
        if len(events) >= attempts * 3:
            break
        event = {"strategy": strategy, "target": label, "ok": False}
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
                return {"ok": True, "strategy": strategy, "events": events}
        except Exception as exc:
            event["reason"] = str(exc)[:240]
            if "intercepts pointer" in str(exc).lower() or "not visible" in str(exc).lower():
                try:
                    page.keyboard.press("Escape")
                    pause(page, WAIT.micro)
                    event["recovery"] = "dismiss_overlay_with_escape"
                except Exception as exc:
                    observe_swallowed("recovery.recover_and_click", exc)
        events.append(event)
        if record:
            record(event)
    return {"ok": False, "strategy": "exhausted", "events": events,
            "error": f"unable to locate clickable target: {label}"}
