"""Canonical failure taxonomy shared by runners, reports, and acceptance gates."""
from __future__ import annotations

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
