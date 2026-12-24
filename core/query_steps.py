"""Query-input classification shared by step compilers and the replay adapter.

List-page filter boxes are filled before clicking 查询/搜索/筛选, but in a v2
step they are still just ``fill``.  At replay time that produced a plain
``text`` action, which the risk policy correctly treats as a form write and
blocks under ``read_only``.  The compiler already knows the difference
(``core.case_compile`` maps a ``text`` action carrying ``purpose=query`` to a
``filter`` step); this module closes the reverse direction:

  - ``normalize_query_steps``: a ``fill`` step that is a query input becomes a
    ``filter`` step (same target/value; the replay map attaches purpose=query);
  - ``mark_query_actions``: a replay ``text`` action for a query input gets
    ``purpose=query``.

Classification is conservative and deterministic:
  - a field whose name contains a query term (搜索/查询/筛选/过滤/检索/关键词)
    is a query input;
  - a field with no write term (保存/提交/删除…) that is immediately followed
    by a click on a query-submit label (查询/搜索/筛选/过滤/检索/重置/清空) is a
    query input;
  - everything else stays a write.
"""
from __future__ import annotations

from typing import Any

QUERY_FIELD_TERMS = ("搜索", "查询", "筛选", "过滤", "检索", "关键词", "关键字",
                     "search", "query", "filter", "keyword")
QUERY_SUBMIT_LABELS = {"查询", "搜索", "筛选", "过滤", "检索", "重置", "清空", "刷新",
                       "search", "query", "filter", "reset", "refresh"}
_QUERY_SUBMIT_PREFIXES = ("查询", "搜索", "筛选", "过滤", "检索")
_QUERY_PURPOSES = {"query", "filter"}
_INPUT_ACTIONS = {"fill", "filter", "text", "select"}


def _write_terms() -> tuple[str, ...]:
    from core.ui_agent.risk_policy import WRITE_TERMS
    return tuple(str(term).lower() for term in WRITE_TERMS)


def _has_write_term(value: str) -> bool:
    lowered = str(value or "").lower()
    return any(term in lowered for term in _write_terms())


def is_query_submit_label(label: str) -> bool:
    value = str(label or "").strip().lower()
    if not value:
        return False
    if value in QUERY_SUBMIT_LABELS:
        return True
    return (len(value) <= 10
            and any(value.startswith(prefix) for prefix in _QUERY_SUBMIT_PREFIXES))


def _query_named(value: str) -> bool:
    lowered = str(value or "").lower()
    return any(term in lowered for term in QUERY_FIELD_TERMS)


def find_query_submit(steps: list[Any], index: int) -> bool:
    """Whether the step after ``index`` is a click on a query-submit control."""
    for nxt in steps[index + 1:]:
        if not isinstance(nxt, dict):
            continue
        kind = str(nxt.get("action") or "")
        if kind == "click":
            label = str(nxt.get("target") or nxt.get("text") or "")
            return is_query_submit_label(label)
        if kind in {"page", "goto", "switch_tabs", "go_to_page"}:
            return False
    return False


def step_is_query_input(steps: list[Any], index: int) -> bool:
    step = steps[index]
    if not isinstance(step, dict):
        return False
    kind = str(step.get("action") or "")
    if kind not in _INPUT_ACTIONS:
        return False
    purpose = str(step.get("purpose") or "").strip().lower()
    if purpose in _QUERY_PURPOSES:
        return True
    if kind == "filter":
        return True
    if kind not in {"fill", "text"}:
        return False
    target = str(step.get("target") or step.get("label") or "")
    if _has_write_term(target):
        return False
    if _query_named(target):
        return True
    return find_query_submit(steps, index)


def normalize_query_steps(steps: list[Any] | None) -> list[Any]:
    """Copy steps, turning query-input ``fill`` steps into ``filter`` steps."""
    items = [dict(step) if isinstance(step, dict) else step for step in (steps or [])]
    for index, step in enumerate(items):
        if not isinstance(step, dict):
            continue
        if str(step.get("action") or "") != "fill":
            continue
        if not step_is_query_input(items, index):
            continue
        step["action"] = "filter"
    return items


def mark_query_actions(actions: list[Any] | None) -> list[Any]:
    """Copy replay actions, tagging query-input text actions with purpose=query."""
    items = [dict(action) if isinstance(action, dict) else action for action in (actions or [])]
    for index, action in enumerate(items):
        if not isinstance(action, dict):
            continue
        if str(action.get("action") or "") != "text":
            continue
        if str(action.get("purpose") or "").strip().lower() in _QUERY_PURPOSES:
            continue
        if step_is_query_input(items, index):
            action["purpose"] = "query"
    return items
