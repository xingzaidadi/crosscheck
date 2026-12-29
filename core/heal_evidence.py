"""Phase 3 三.1 heal_evidence:自愈证据判定 —— 自愈成功但行为变化/无证据时不得判 PASS。

规则(方案 §3.11 ④):
  * 没有自愈事件 → 原样返回(verdict / failure_class / details 都不动);
  * 有自愈事件但 verdict 不是 PASS → 原样返回(自愈判定只针对"本该 PASS"的用例);
  * 有自愈事件且 verdict == PASS:
      - 每条自愈事件都带证据 ``evidence`` 且 ``behavior_changed`` 不为真 → 仍判 PASS,
        但在 details 追加一行自愈摘要(如实记录"用了几次备用策略");
      - 任一条没有证据,或自愈后行为发生变化 → 降级 ``Verdict.PARTIAL``,
        ``failure_class="HEALED_SUSPECT"``,details 首行以 ``HEALED_SUSPECT:`` 开头并附
        完整证据 JSON —— "无证据不判 PASS"。
"""
from __future__ import annotations

import json
from typing import Any

from .failure_class import FailureClass
from .interfaces import Verdict


def _is_evidence(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return bool(value)


def _public_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "step": str(event.get("step") or ""),
        "strategy": str(event.get("strategy") or ""),
        "from": str(event.get("from") or ""),
        "to": str(event.get("to") or ""),
        "confidence": float(event.get("confidence") or 0.0),
        "evidence": event.get("evidence"),
        "behavior_changed": bool(event.get("behavior_changed")),
    }


def evaluate_heal(heal_events: Any, *, verdict: Any, details: Any = None,
                  failure_class: str = "") -> dict[str, Any]:
    """结合自愈事件判定最终 verdict;返回 {verdict, failure_class, details, suspected, healed, events}。"""
    events = [_public_event(item) for item in (heal_events or []) if isinstance(item, dict)]
    base_details = [str(item) for item in (details or [])]
    if not events:
        return {"verdict": verdict, "failure_class": str(failure_class or ""),
                "details": base_details, "suspected": False, "healed": False, "events": []}
    try:
        is_pass = Verdict(verdict) is Verdict.PASS
    except ValueError:
        is_pass = str(verdict).lower() == Verdict.PASS.value
    if not is_pass:
        return {"verdict": verdict, "failure_class": str(failure_class or ""),
                "details": base_details, "suspected": False, "healed": False, "events": events}

    no_evidence = [event for event in events if not _is_evidence(event["evidence"])]
    changed = [event for event in events if event["behavior_changed"]]
    if no_evidence or changed:
        reasons = []
        if no_evidence:
            reasons.append(f"自愈无证据({len(no_evidence)}/{len(events)} 条缺 evidence)")
        if changed:
            reasons.append(f"自愈后行为变化({len(changed)} 条 behavior_changed)")
        headline = (f"HEALED_SUSPECT: {'; '.join(reasons)},不判 PASS;"
                    f"证据: {json.dumps(events, ensure_ascii=False, sort_keys=True)}")
        return {"verdict": Verdict.PARTIAL, "failure_class": FailureClass.HEALED_SUSPECT.value,
                "details": [headline] + base_details, "suspected": True, "healed": True,
                "events": events}

    summary = "自愈 " + str(len(events)) + " 次(均有证据,行为一致): " + ", ".join(
        f"{event['step'] or '-'}→{event['strategy'] or '-'}" for event in events)
    return {"verdict": verdict, "failure_class": str(failure_class or ""),
            "details": base_details + [summary], "suspected": False, "healed": True,
            "events": events}
