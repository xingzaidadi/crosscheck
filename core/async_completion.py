"""Phase 2 二.3 async_completion:业务异步完成判定 + 超时二分(零业务、可注入时钟)。

策略 ``STRATEGIES``:
* ``ui_flag``      —— 页面状态位(flag 取值 + pending 集合 + loading/spinner);
* ``api_poll``     —— 接口轮询(calls 里按 path 子串找最后一条,校验 status / json 子集);
* ``event_table``  —— 事件表/消息表(events 按 match 计数);
* ``eventually``   —— 多路聚合(子检查全 COMPLETED 才 COMPLETED)。

判定结果 ``status``:``COMPLETED`` / ``PENDING`` / ``FAILED``(业务期望不满足)/
``INCONCLUSIVE``(环境/加载/数据源异常)。超时后 ``timeout_verdict`` 再二分:
环境未稳 → INCONCLUSIVE;终态观测明确但不满足期望 → FAILED。
"""
from __future__ import annotations

import time
from typing import Any, Callable

STRATEGIES = ("api_poll", "event_table", "ui_flag", "eventually")

COMPLETED = "COMPLETED"
PENDING = "PENDING"
FAILED = "FAILED"
INCONCLUSIVE = "INCONCLUSIVE"


def _is_loading(observed: Any) -> bool:
    return isinstance(observed, dict) and bool(observed.get("loading") or observed.get("spinner"))


def _result(status: str, reason: str, **extra: Any) -> dict[str, Any]:
    out = {"status": status, "reason": reason}
    out.update(extra)
    return out


def _eval_ui_flag(observed: dict[str, Any], expect: dict[str, Any]) -> dict[str, Any]:
    flag = observed.get("flag")
    if flag is None:
        return _result(PENDING, "flag not observed yet")
    if "equals" in expect:
        target = expect["equals"]
        ok = flag == target
    elif "in" in expect:
        target = list(expect.get("in") or [])
        ok = flag in target
    else:
        target = True
        ok = bool(flag)
    if ok:
        return _result(COMPLETED, f"flag={flag!r} matched expectation")
    pending_values = list(expect.get("pending") or [])
    if flag in pending_values:
        return _result(PENDING, f"flag={flag!r} is a pending value")
    return _result(FAILED, f"flag={flag!r} != expected {target!r}")


def _eval_api_poll(observed: dict[str, Any], expect: dict[str, Any]) -> dict[str, Any]:
    calls = observed.get("calls")
    if calls is None:
        calls = observed.get("responses")
    if calls is None:
        return _result(INCONCLUSIVE, "no calls observed")
    if not isinstance(calls, list):
        return _result(INCONCLUSIVE, "calls payload malformed")
    path_filter = str(expect.get("path") or "")
    matched: list[dict[str, Any]] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        call_path = str(call.get("path") or call.get("url") or "")
        if path_filter and path_filter not in call_path:
            continue
        matched.append(call)
    if not matched:
        return _result(PENDING, "no matching call observed yet")
    call = matched[-1]
    raw_status = call.get("status")
    if raw_status is None:
        return _result(PENDING, "call in flight (no status yet)")
    try:
        code = int(raw_status)
    except (TypeError, ValueError):
        return _result(INCONCLUSIVE, f"unparseable status {raw_status!r}")
    if code >= 500:
        return _result(INCONCLUSIVE, f"server error status {code}")
    want_status = expect.get("status")
    if want_status is not None and code != int(want_status):
        return _result(FAILED, f"status {code} != expected {want_status}")
    if want_status is None and code >= 400:
        return _result(FAILED, f"client error status {code}")
    expect_json = expect.get("json")
    if isinstance(expect_json, dict) and expect_json:
        body = call.get("body")
        if body is None:
            body = call.get("json")
        if not isinstance(body, dict):
            return _result(PENDING, "response body not parsed yet")
        for key, value in expect_json.items():
            if body.get(key) != value:
                return _result(FAILED, f"json[{key!r}]={body.get(key)!r} != {value!r}")
    predicate = expect.get("predicate")
    if callable(predicate):
        try:
            ok = bool(predicate(call))
        except Exception as exc:  # noqa: BLE001
            return _result(INCONCLUSIVE, f"predicate raised: {exc}")
        if not ok:
            return _result(FAILED, "predicate returned False")
    return _result(COMPLETED, f"call matched (status={code})")


def _eval_event_table(observed: dict[str, Any], expect: dict[str, Any]) -> dict[str, Any]:
    if observed.get("failed"):
        return _result(FAILED, "event table reported failure")
    events = observed.get("events")
    if events is None:
        return _result(PENDING, "events not observed yet")
    if not isinstance(events, list):
        return _result(INCONCLUSIVE, "events payload malformed")
    match = expect.get("match") if isinstance(expect.get("match"), dict) else {}
    try:
        count = int(expect.get("count", 1) or 1)
    except (TypeError, ValueError):
        count = 1
    matched = [e for e in events
               if isinstance(e, dict) and all(e.get(k) == v for k, v in match.items())]
    if len(matched) >= count:
        return _result(COMPLETED, f"{len(matched)} matching events >= {count}")
    if observed.get("final") is True:
        return _result(FAILED, f"final snapshot has only {len(matched)} matching events")
    return _result(PENDING, f"{len(matched)}/{count} matching events so far")


def _eval_eventually(observed: dict[str, Any], expect: dict[str, Any]) -> dict[str, Any]:
    checks = expect.get("checks") if isinstance(expect.get("checks"), dict) else {}
    if not checks:
        return _result(INCONCLUSIVE, "no sub-checks configured")
    statuses: list[str] = []
    for name, spec in checks.items():
        spec = spec if isinstance(spec, dict) else {}
        strategy = str(spec.get("strategy") or "ui_flag")
        sub_expect = spec.get("expect") if isinstance(spec.get("expect"), dict) else {}
        sub_observed = observed.get(name)
        if sub_observed is None:
            statuses.append(PENDING)
            continue
        statuses.append(evaluate(strategy, sub_observed, sub_expect)["status"])
    if FAILED in statuses:
        return _result(FAILED, f"sub-check failed: {statuses}")
    if all(s == COMPLETED for s in statuses):
        return _result(COMPLETED, "all sub-checks completed")
    if PENDING in statuses:
        return _result(PENDING, f"sub-checks pending: {statuses}")
    return _result(INCONCLUSIVE, f"sub-checks inconclusive: {statuses}")


def evaluate(strategy: str, observed: Any, expect: dict[str, Any] | None = None) -> dict[str, Any]:
    """单次观测判定:返回 ``{"status", "reason"}``。"""
    if strategy not in STRATEGIES:
        return _result(INCONCLUSIVE, f"unknown strategy: {strategy!r}")
    if not isinstance(observed, dict):
        return _result(INCONCLUSIVE, "observation missing")
    if _is_loading(observed):
        return _result(PENDING, "page still loading")
    if observed.get("error"):
        return _result(INCONCLUSIVE, f"observation error: {observed.get('error')}")
    expect = expect if isinstance(expect, dict) else {}
    if strategy == "ui_flag":
        return _eval_ui_flag(observed, expect)
    if strategy == "api_poll":
        return _eval_api_poll(observed, expect)
    if strategy == "event_table":
        return _eval_event_table(observed, expect)
    return _eval_eventually(observed, expect)


def timeout_verdict(strategy: str, observed: Any,
                    expect: dict[str, Any] | None = None) -> dict[str, Any]:
    """超时二分:环境/加载未稳 → INCONCLUSIVE;业务终态不满足 → FAILED。"""
    if not isinstance(observed, dict):
        return _result(INCONCLUSIVE, "no observation at timeout")
    if observed.get("error"):
        return _result(INCONCLUSIVE, f"environment error at timeout: {observed.get('error')}")
    if _is_loading(observed):
        return _result(INCONCLUSIVE, "page still loading at timeout")
    result = evaluate(strategy, observed, expect)
    if result["status"] == FAILED:
        return _result(FAILED, result["reason"])
    if observed.get("complete") is True and result["status"] == PENDING:
        return _result(FAILED, "terminal observation did not meet expectation")
    return _result(INCONCLUSIVE, "timeout without a definitive business signal")


def wait_for_completion(
    probe: Callable[[], Any],
    *,
    strategy: str,
    expect: dict[str, Any] | None = None,
    timeout_s: float = 30.0,
    interval_s: float = 1.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
    max_attempts: int | None = None,
) -> dict[str, Any]:
    """轮询 probe 直到 COMPLETED/FAILED 或超时;时钟与 sleep 可注入便于离线单测。"""
    start = float(clock())
    attempts = 0
    observed: Any = None
    while True:
        observed = probe()
        result = evaluate(strategy, observed, expect)
        attempts += 1
        elapsed = round(float(clock()) - start, 6)
        if result["status"] in (COMPLETED, FAILED):
            return {"status": result["status"], "attempts": attempts, "elapsed_s": elapsed,
                    "timeout": False, "reason": result["reason"], "last": observed}
        if elapsed >= float(timeout_s) or (max_attempts is not None and attempts >= int(max_attempts)):
            verdict = timeout_verdict(strategy, observed, expect)
            return {"status": verdict["status"], "attempts": attempts, "elapsed_s": elapsed,
                    "timeout": True, "reason": verdict["reason"] or "timeout", "last": observed}
        sleep(interval_s)
