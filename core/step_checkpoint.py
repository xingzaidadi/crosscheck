"""Per-step checkpoints for Case v2 steps.

A step may carry an optional ``checkpoint`` object:

- ``oracles``: a subset of the case-level oracle ids (strings) and/or inline
  oracle objects, evaluated with ``core.oracle.poll`` (``wait.until /
  timeout_s / interval_s``).
- ``checks``: lightweight post-action checks, defaulting to
  ``["page_health", "url", "dialog"]``.
- ``url`` / ``dialog``: optional expectations for the lightweight checks.

Missing evidence is INCONCLUSIVE, never PASSED. Steps without a checkpoint are
untouched: evaluation reports SKIPPED and callers keep their old behaviour.
"""
from __future__ import annotations

import copy
import re
from typing import Any

from core.case_v2 import ORACLE_OPERATORS, ORACLE_PROOFS
from core.oracle import has_path, poll

CHECKPOINT_KEYS = {"oracles", "wait", "checks", "url", "dialog"}
WAIT_KEYS = {"until", "timeout_s", "interval_s"}
CHECK_NAMES = ("page_health", "url", "dialog")
DEFAULT_CHECKS = CHECK_NAMES
URL_KEYS = {"equals", "contains", "matches"}
DIALOG_KEYS = {"open", "expected_open", "expected"}

PASSED = "PASSED"
FAILED = "FAILED"
INCONCLUSIVE = "INCONCLUSIVE"
SKIPPED = "SKIPPED"


def has_checkpoints(case: Any) -> bool:
    steps = case.get("steps") if isinstance(case, dict) else None
    return isinstance(steps, list) and any(
        isinstance(step, dict) and "checkpoint" in step for step in steps)


def checkpoint_errors(step: Any, *, oracle_ids: Any = None) -> list[str]:
    """Validate the optional ``checkpoint`` of one v2 step (returns error texts)."""
    if not isinstance(step, dict) or "checkpoint" not in step:
        return []
    raw = step.get("checkpoint")
    if not isinstance(raw, dict):
        return ["checkpoint 必须是对象"]
    errors: list[str] = []
    for key in raw:
        if key not in CHECKPOINT_KEYS:
            errors.append(f"checkpoint 含未知字段: {key}")

    checks = raw.get("checks", list(DEFAULT_CHECKS)) if "checks" in raw else list(DEFAULT_CHECKS)
    if not isinstance(checks, list):
        errors.append("checkpoint.checks 必须是列表")
        checks = None
    else:
        seen_checks: set[str] = set()
        for name in checks:
            if not isinstance(name, str) or name not in CHECK_NAMES:
                errors.append(f"checkpoint.checks 含不支持项: {name}")
            elif name in seen_checks:
                errors.append(f"checkpoint.checks 含重复项: {name}")
            else:
                seen_checks.add(name)

    oracles_raw = raw.get("oracles", [])
    if not isinstance(oracles_raw, list):
        errors.append("checkpoint.oracles 必须是列表")
        oracles_raw = []
    known = None if oracle_ids is None else {str(item) for item in oracle_ids}
    resolved_ids: list[str] = []
    for index, item in enumerate(oracles_raw):
        if isinstance(item, str):
            if known is not None and item not in known:
                errors.append(f"checkpoint.oracles 引用了不存在的 oracle id: {item}")
            else:
                resolved_ids.append(item)
        elif isinstance(item, dict):
            oid = str(item.get("id") or "")
            if not oid:
                errors.append(f"checkpoint.oracles[{index}] (inline) 缺少 id")
            elif known is not None and oid in known:
                errors.append(
                    f"checkpoint.oracles[{index}] (inline) 的 id 与 case oracle 冲突: {oid}")
            else:
                resolved_ids.append(oid)
            if not item.get("subject"):
                errors.append(f"checkpoint.oracles[{index}] (inline) 缺少 subject")
            if item.get("operator") not in ORACLE_OPERATORS:
                errors.append(
                    f"checkpoint.oracles[{index}] (inline) operator 不支持: {item.get('operator')}")
            if "proof" in item and item.get("proof") not in ORACLE_PROOFS:
                errors.append(
                    f"checkpoint.oracles[{index}] (inline) proof 不支持: {item.get('proof')}")
        else:
            errors.append(f"checkpoint.oracles[{index}] 必须是 oracle id 或 inline oracle 对象")
    if len(resolved_ids) != len(set(resolved_ids)):
        errors.append("checkpoint.oracles 含重复的 oracle id")
    if checks == [] and not oracles_raw:
        errors.append("checkpoint 至少需要一项检查(oracles 或 checks)")

    if "wait" in raw:
        wait = raw.get("wait")
        if not isinstance(wait, dict):
            errors.append("checkpoint.wait 必须是对象")
        else:
            for key in wait:
                if key not in WAIT_KEYS:
                    errors.append(f"checkpoint.wait 含未知字段: {key}")
            for key in ("timeout_s", "interval_s"):
                if key not in wait:
                    continue
                try:
                    value = float(wait[key])
                except (TypeError, ValueError):
                    errors.append(f"checkpoint.wait.{key} 必须是正数")
                else:
                    if value <= 0:
                        errors.append(f"checkpoint.wait.{key} 必须大于 0")
            until = wait.get("until")
            if until not in (None, ""):
                if not isinstance(until, str) or until not in resolved_ids:
                    errors.append(
                        f"checkpoint.wait.until 引用了不在 checkpoint.oracles 中的 oracle id: {until}")

    if "url" in raw:
        url = raw.get("url")
        if isinstance(url, str):
            if not url.strip():
                errors.append("checkpoint.url 不能为空字符串")
        elif isinstance(url, dict):
            if not url:
                errors.append("checkpoint.url 期望对象不能为空")
            for key, value in url.items():
                if key not in URL_KEYS:
                    errors.append(f"checkpoint.url 含未知字段: {key}")
                elif not isinstance(value, str) or not value:
                    errors.append(f"checkpoint.url.{key} 必须是非空字符串")
        else:
            errors.append("checkpoint.url 必须是字符串或期望对象")

    if "dialog" in raw:
        dialog = raw.get("dialog")
        if isinstance(dialog, bool):
            pass
        elif isinstance(dialog, dict):
            if not dialog:
                errors.append("checkpoint.dialog 期望对象不能为空")
            for key, value in dialog.items():
                if key not in DIALOG_KEYS:
                    errors.append(f"checkpoint.dialog 含未知字段: {key}")
                elif not isinstance(value, bool):
                    errors.append(f"checkpoint.dialog.{key} 必须是布尔值")
        else:
            errors.append("checkpoint.dialog 必须是布尔值或期望对象")
    return errors


# ───────────────────────── 评估 ─────────────────────────


def _namespace(evidence: Any, key: str) -> Any:
    """Read ``evidence[key]`` or fall back to the ``ui`` namespace (ui_evidence)."""
    if not isinstance(evidence, dict):
        return None
    value = evidence.get(key)
    if value is not None:
        return value
    ui = evidence.get("ui")
    if isinstance(ui, dict) and ui.get(key) is not None:
        return ui.get(key)
    return None


def _url_evidence(evidence: Any) -> str | None:
    health = _namespace(evidence, "page_health")
    if isinstance(health, dict) and isinstance(health.get("url"), str):
        return health["url"]
    if isinstance(evidence, dict):
        if isinstance(evidence.get("url"), str):
            return evidence["url"]
        ui = evidence.get("ui")
        if isinstance(ui, dict) and isinstance(ui.get("url"), str):
            return ui["url"]
    return None


def _page_health_check(evidence: Any) -> dict[str, Any]:
    health = _namespace(evidence, "page_health")
    if health is None:
        return {"kind": "page_health", "status": INCONCLUSIVE, "detail": "缺少 page_health 证据"}
    if not isinstance(health, dict):
        return {"kind": "page_health", "status": INCONCLUSIVE, "detail": "page_health 证据必须是对象"}
    missing = [key for key in ("url", "body_length", "has_error")
               if key not in health or health.get(key) is None]
    if missing:
        return {"kind": "page_health", "status": INCONCLUSIVE,
                "detail": f"page_health 证据字段不完整: {', '.join(missing)}"}
    url = health.get("url")
    body_length = health.get("body_length")
    has_error = health.get("has_error")
    if (not isinstance(url, str) or isinstance(body_length, bool)
            or not isinstance(body_length, (int, float)) or not isinstance(has_error, bool)):
        return {"kind": "page_health", "status": INCONCLUSIVE, "detail": "page_health 证据字段类型非法"}
    problems = []
    if not url.strip():
        problems.append("url 为空")
    if body_length <= 0:
        problems.append("body_length 为 0")
    if has_error:
        problems.append("页面含错误标记")
    if problems:
        return {"kind": "page_health", "status": FAILED, "detail": "; ".join(problems),
                "actual": dict(health)}
    return {"kind": "page_health", "status": PASSED, "detail": "", "actual": dict(health)}


def _url_check(expectation: Any, evidence: Any) -> dict[str, Any]:
    url = _url_evidence(evidence)
    if url is None:
        return {"kind": "url", "status": INCONCLUSIVE, "detail": "缺少 url 证据"}
    if expectation is None:
        ok = bool(url.strip())
        detail = "" if ok else "url 为空"
        return {"kind": "url", "status": PASSED if ok else FAILED, "detail": detail,
                "actual": url, "expected": None}
    if isinstance(expectation, str):
        ok = expectation in url
        detail = "" if ok else f"url 不含 {expectation!r}"
        return {"kind": "url", "status": PASSED if ok else FAILED, "detail": detail,
                "actual": url, "expected": expectation}
    if isinstance(expectation, dict) and expectation:
        failures: list[str] = []
        for key, value in expectation.items():
            if key == "equals":
                ok = url == value
            elif key == "contains":
                ok = value in url
            elif key == "matches":
                try:
                    ok = re.search(value, url) is not None
                except re.error as exc:
                    return {"kind": "url", "status": INCONCLUSIVE,
                            "detail": f"url matches 正则非法: {exc}", "actual": url,
                            "expected": expectation}
            else:
                ok = False
            if not ok:
                failures.append(f"url {key} {value!r} 不满足")
        return {"kind": "url", "status": FAILED if failures else PASSED,
                "detail": "; ".join(failures), "actual": url, "expected": expectation}
    return {"kind": "url", "status": INCONCLUSIVE, "detail": "checkpoint.url 期望格式非法",
            "actual": url, "expected": expectation}


def _dialog_open(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, dict):
        if isinstance(raw.get("open"), bool):
            return raw["open"]
        count = raw.get("count")
        if isinstance(count, int) and not isinstance(count, bool):
            return count > 0
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw > 0
    if isinstance(raw, list):
        return len(raw) > 0
    return None


def _expected_dialog_open(expectation: Any) -> bool | None:
    if isinstance(expectation, bool):
        return expectation
    if isinstance(expectation, dict):
        for key in ("open", "expected_open", "expected"):
            if isinstance(expectation.get(key), bool):
                return expectation[key]
    return None


def _dialog_check(expectation: Any, evidence: Any) -> dict[str, Any]:
    raw = _namespace(evidence, "dialog")
    if raw is None:
        return {"kind": "dialog", "status": INCONCLUSIVE, "detail": "缺少 dialog 证据",
                "expected": expectation}
    open_state = _dialog_open(raw)
    if open_state is None:
        return {"kind": "dialog", "status": INCONCLUSIVE, "detail": "dialog 证据无法判定开合",
                "actual": raw, "expected": expectation}
    if expectation is None:
        return {"kind": "dialog", "status": PASSED, "detail": "",
                "actual": {"open": open_state}, "expected": None}
    expected_open = _expected_dialog_open(expectation)
    if expected_open is None:
        return {"kind": "dialog", "status": INCONCLUSIVE, "detail": "checkpoint.dialog 期望格式非法",
                "actual": {"open": open_state}, "expected": expectation}
    ok = open_state is expected_open
    detail = "" if ok else f"dialog open={open_state}, 期望 {expected_open}"
    return {"kind": "dialog", "status": PASSED if ok else FAILED, "detail": detail,
            "actual": {"open": open_state}, "expected": {"open": expected_open}}


def _resolve_oracles(checkpoint: dict[str, Any], lookup: dict[str, dict[str, Any]]) -> tuple[list[dict], list[dict]]:
    resolved: list[dict] = []
    unresolved: list[dict] = []
    raw = checkpoint.get("oracles")
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            oracle = lookup.get(item)
            if oracle is None:
                unresolved.append({"kind": "oracle", "id": item, "status": INCONCLUSIVE,
                                   "detail": f"引用的 oracle 不存在: {item}"})
            else:
                resolved.append(copy.deepcopy(oracle))
        elif isinstance(item, dict):
            resolved.append(copy.deepcopy(item))
        else:
            unresolved.append({"kind": "oracle", "id": "", "status": INCONCLUSIVE,
                               "detail": "oracle 引用格式非法"})
    return resolved, unresolved


def _evaluate_step(step: dict[str, Any], lookup: dict[str, dict[str, Any]],
                   supplier) -> dict[str, Any]:
    checkpoint = step.get("checkpoint") if isinstance(step.get("checkpoint"), dict) else {}
    checks: list[dict[str, Any]] = []
    oracles, unresolved = _resolve_oracles(checkpoint, lookup)
    checks.extend(unresolved)
    timed_out = False
    until = ""
    until_passed: Any = None
    evidence_now: dict[str, Any] = {}
    if oracles:
        wait = checkpoint.get("wait") if isinstance(checkpoint.get("wait"), dict) else {}
        until = str(wait.get("until") or "")
        try:
            timeout_s = float(wait.get("timeout_s") or 0)
        except (TypeError, ValueError):
            timeout_s = 0.0
        try:
            interval_s = float(wait.get("interval_s") or 1)
        except (TypeError, ValueError):
            interval_s = 1.0
        holder: dict[str, Any] = {}

        def _supplier() -> dict[str, Any]:
            evidence = supplier() or {}
            holder["evidence"] = evidence if isinstance(evidence, dict) else {}
            return holder["evidence"]

        outcome = poll(oracles, _supplier, until=until, timeout_s=timeout_s,
                       interval_s=interval_s)
        evidence_now = holder.get("evidence") or {}
        timed_out = bool(outcome.get("timed_out"))
        if until:
            until_passed = bool(outcome.get("until_passed"))
        for item in outcome.get("results") or []:
            subject = str(item.get("subject") or "")
            missing = not has_path(evidence_now, subject)
            if missing:
                status = INCONCLUSIVE
                detail = f"证据缺失: {subject}"
            elif item.get("passed"):
                status = PASSED
                detail = ""
            else:
                status = FAILED
                detail = (f"{subject} ({item.get('operator')}) 期望 "
                          f"{item.get('expected')!r}, 实际 {item.get('actual')!r}")
            checks.append({
                "kind": "oracle", "id": item.get("id"), "status": status, "detail": detail,
                "subject": subject, "operator": item.get("operator"),
                "expected": item.get("expected"), "actual": item.get("actual"),
                "passed": bool(item.get("passed")), "proof": item.get("proof"),
            })

    raw_checks = checkpoint.get("checks") if isinstance(checkpoint.get("checks"), list) else list(DEFAULT_CHECKS)
    names: list[str] = []
    for name in raw_checks:
        if isinstance(name, str) and name in CHECK_NAMES and name not in names:
            names.append(name)
    if not oracles:
        collected = supplier() or {}
        evidence_now = collected if isinstance(collected, dict) else {}
    for name in names:
        if name == "page_health":
            checks.append(_page_health_check(evidence_now))
        elif name == "url":
            checks.append(_url_check(checkpoint.get("url"), evidence_now))
        elif name == "dialog":
            checks.append(_dialog_check(checkpoint.get("dialog"), evidence_now))

    statuses = [item.get("status") for item in checks]
    if not statuses:
        status = INCONCLUSIVE
    elif FAILED in statuses:
        status = FAILED
    elif INCONCLUSIVE in statuses:
        status = INCONCLUSIVE
    else:
        status = PASSED
    result: dict[str, Any] = {
        "step_index": step.get("_checkpoint_index", 0),
        "action": str(step.get("action") or ""),
        "status": status,
        "checks": checks,
        "timed_out": timed_out,
    }
    if until:
        result["until"] = until
        result["until_passed"] = until_passed
    return result


def evaluate_checkpoints(case: Any, *, evidence_supplier: Any) -> dict[str, Any]:
    """Evaluate every step that declares a checkpoint; others are ignored."""
    steps = case.get("steps") if isinstance(case, dict) else None
    lookup = {str(item.get("id")): item for item in (case.get("oracles") or [])
              if isinstance(item, dict)} if isinstance(case, dict) else {}
    if callable(evidence_supplier):
        supplier = evidence_supplier
    else:
        static = evidence_supplier if isinstance(evidence_supplier, dict) else {}
        supplier = lambda: static  # noqa: E731
    evaluated: list[dict[str, Any]] = []
    if isinstance(steps, list):
        for index, step in enumerate(steps):
            if not isinstance(step, dict) or "checkpoint" not in step:
                continue
            snapshot = dict(step)
            snapshot["_checkpoint_index"] = index
            evaluated.append(_evaluate_step(snapshot, lookup, supplier))
    failed = [item["step_index"] for item in evaluated if item["status"] == FAILED]
    inconclusive = [item["step_index"] for item in evaluated if item["status"] == INCONCLUSIVE]
    if not evaluated:
        status = SKIPPED
    elif failed:
        status = FAILED
    elif inconclusive:
        status = INCONCLUSIVE
    else:
        status = PASSED
    return {
        "schema_version": 1,
        "evaluated": len(evaluated),
        "status": status,
        "passed": status in {PASSED, SKIPPED},
        "failed": failed,
        "inconclusive": inconclusive,
        "steps": evaluated,
    }
