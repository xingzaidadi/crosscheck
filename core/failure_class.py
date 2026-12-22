"""Canonical failure taxonomy shared by runners, reports, and acceptance gates."""
from __future__ import annotations

import re
from enum import Enum


class FailureClass(str, Enum):
    SPEC_ERROR = "SPEC_ERROR"
    PLAN_ERROR = "PLAN_ERROR"
    SAFETY_BLOCKED = "SAFETY_BLOCKED"
    PREREQUISITE_FAILED = "PREREQUISITE_FAILED"
    ENV_ERROR = "ENV_ERROR"
    AUTH_FAILED = "AUTH_FAILED"
    TIMEOUT = "TIMEOUT"
    ASSET_MISSING = "ASSET_MISSING"
    CAPABILITY_DRIFT = "CAPABILITY_DRIFT"
    TARGET_FAIL = "TARGET_FAIL"
    UNKNOWN = "UNKNOWN"
    CLEANUP_FAILED = "CLEANUP_FAILED"


def classify_verdict(verdict: str, *, blocked_category: str = "", cleanup_ok: bool = True,
                     target_assertion_failed: bool = False,
                     exc: BaseException | None = None) -> FailureClass | None:
    """Map legacy verdicts and gate categories without changing verdict semantics.

    When ``exc`` is supplied for an ``env_error`` verdict, the exception type is used to
    split generic environment errors into AUTH_FAILED / TIMEOUT / ASSET_MISSING / ... so
    reports point at the real cause instead of a catch-all ENV_ERROR.
    """
    if not cleanup_ok:
        return FailureClass.CLEANUP_FAILED
    if target_assertion_failed or verdict == "fail":
        return FailureClass.TARGET_FAIL
    if verdict == "invalid_spec":
        return FailureClass.SPEC_ERROR
    if verdict == "aborted":
        return FailureClass.SAFETY_BLOCKED
    if verdict == "blocked":
        return {
            "DATA_NOT_READY": FailureClass.PREREQUISITE_FAILED,
            "AUTH_NOT_READY": FailureClass.AUTH_FAILED,
            "ENV_NOT_READY": FailureClass.ENV_ERROR,
            "TOOL_POLICY": FailureClass.SAFETY_BLOCKED,
            "SPEC_NOT_READY": FailureClass.SPEC_ERROR,
        }.get(blocked_category, FailureClass.PREREQUISITE_FAILED)
    if verdict == "env_error":
        return classify_exception(exc) if exc is not None else FailureClass.ENV_ERROR
    if verdict in {"partial", "skip"}:
        return FailureClass.UNKNOWN
    return None


def classify_exception(exc: BaseException, *, stage: str = "") -> FailureClass:
    """Classify an exception by type first, then by execution stage.

    Type wins because it is the most reliable signal; ``stage`` only disambiguates
    generic OSError/ValueError that can mean different things per phase.
    """
    name = type(exc).__name__.lower()
    module = type(exc).__module__.lower()
    stage = (stage or "").lower()

    if issubclass(type(exc), TimeoutError) or "timeout" in name:
        return FailureClass.TIMEOUT
    if "permission" in name or "auth" in name or "login" in name:
        return FailureClass.AUTH_FAILED
    if issubclass(type(exc), (ConnectionError, OSError)) and "playwright" not in module:
        return FailureClass.ENV_ERROR
    if "playwright" in module and any(token in name for token in ("targetclosed", "browserclosed", "connectionclosed")):
        return FailureClass.ENV_ERROR
    if "selector" in name or "locator" in name or "binding" in name or "asset" in name:
        return FailureClass.ASSET_MISSING
    if stage in {"login", "auth", "session"}:
        return FailureClass.AUTH_FAILED
    if stage in {"asset", "selector", "binding", "replay"}:
        return FailureClass.ASSET_MISSING
    if stage in {"fixture", "data", "prep", "cleanup"}:
        return FailureClass.PREREQUISITE_FAILED
    if stage in {"spec", "compile", "plan"}:
        return FailureClass.SPEC_ERROR
    if isinstance(exc, (KeyError, TypeError, AttributeError, IndexError)):
        return FailureClass.PLAN_ERROR
    if isinstance(exc, ValueError):
        return FailureClass.SPEC_ERROR
    return FailureClass.UNKNOWN


# 真实执行里异常常被序列化成文本(报告行只有 reason/execution.error,没有异常对象)。
# 这些正则只做"拿不到异常类型时"的兜底,顺序与 classify_exception 的类型优先一致。
_TIMEOUT_TEXT = re.compile(r"(?i)(timeout|timed out|超时|\d+\s*ms exceeded)")
_ENV_TEXT = re.compile(
    r"(?i)(err_[a-z]+|econn[a-z]*|enotfound|net::|connection refused|"
    r"connect(?:ion)? error|dns )")
_AUTH_TEXT = re.compile(r"(?i)(auth|login|登录|会话)")
_LOCATOR_TEXT = re.compile(
    r"(点击失败|定位|selector|locator|not found|元素不存在|ASSET_MISSING|no safe semantic path)")
_BLOCKED_STATUSES = {"BLOCKED", "AUTH_REQUIRED", "AUTH_UNCERTAIN", "ENV_ERROR"}

# canonical FailureClass -> 报告里的中文归因桶(run_quality/HTML 报告的下游键)。
_ATTRIBUTION_BUCKETS = {
    FailureClass.CLEANUP_FAILED: "cleanup",
    FailureClass.AUTH_FAILED: "auth",
    FailureClass.ENV_ERROR: "environment",
    FailureClass.TIMEOUT: "environment",
    FailureClass.ASSET_MISSING: "locator",
    FailureClass.TARGET_FAIL: "assertion",
}


def classify_error_text(text: str, *, assertion_failed: bool = False) -> FailureClass:
    """把序列化后的错误文本归到 canonical 类别(异常对象拿不到时的兜底)。"""
    value = str(text or "")
    if _TIMEOUT_TEXT.search(value):
        return FailureClass.TIMEOUT
    if _AUTH_TEXT.search(value):
        return FailureClass.AUTH_FAILED
    if _ENV_TEXT.search(value):
        return FailureClass.ENV_ERROR
    if _LOCATOR_TEXT.search(value):
        return FailureClass.ASSET_MISSING
    if assertion_failed:
        return FailureClass.TARGET_FAIL
    return FailureClass.UNKNOWN


def _has_failed_gating_assertion(case: dict) -> bool:
    execution = case.get("execution") if isinstance(case.get("execution"), dict) else {}
    acceptance = case.get("acceptance") if isinstance(case.get("acceptance"), dict) else {}
    rows = list(execution.get("assertions") or []) + list(acceptance.get("results") or [])
    return any(isinstance(row, dict) and row.get("gating", True)
               and row.get("passed") is False for row in rows)


def canonical_failure(case: dict) -> str:
    """一条 case-run 报告行 → 统一失败归因桶:清理 > 登录/权限 > 环境 > 定位 > 断言 > 其他。

    run_quality、HTML 报告都从这里取归因,和 executor 的 FailureClass 同源;
    结构化状态(cleanup/AUTH_*/ENV_ERROR/TIMEOUT/失败断言)优先,文本正则只兜底。
    """
    case = case if isinstance(case, dict) else {}
    status = str(case.get("status") or "").upper()
    verdict = str(case.get("verdict") or "").upper()
    cleanup = case.get("cleanup")
    if isinstance(cleanup, dict) and str(cleanup.get("status") or "").upper() == "FAILED":
        return "cleanup"
    execution = case.get("execution") if isinstance(case.get("execution"), dict) else {}
    text = " ".join(str(value) for value in
                    (case.get("reason"), execution.get("error")) if value)
    if status.startswith("AUTH") or (status in _BLOCKED_STATUSES and _AUTH_TEXT.search(text)):
        return "auth"
    if (status in {"ENV_ERROR", "TIMEOUT"} or _TIMEOUT_TEXT.search(text)
            or _ENV_TEXT.search(text)):
        return "environment"
    if _LOCATOR_TEXT.search(text):
        return "locator"
    if verdict == "FAIL" or _has_failed_gating_assertion(case):
        return "assertion"
    return "other"


def failure_bucket(failure_class: FailureClass | None) -> str:
    """canonical FailureClass → 归因桶;未识别类别统一落 other。"""
    return _ATTRIBUTION_BUCKETS.get(failure_class, "other") if failure_class else "other"
