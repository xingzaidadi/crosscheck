import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.failure_class import (FailureClass, canonical_failure, classify_error_text,  # noqa: E402
                                classify_exception, classify_verdict)


def test_gate_categories_map_to_documented_taxonomy():
    assert classify_verdict("blocked", blocked_category="DATA_NOT_READY") is FailureClass.PREREQUISITE_FAILED
    assert classify_verdict("blocked", blocked_category="TOOL_POLICY") is FailureClass.SAFETY_BLOCKED
    assert classify_verdict("blocked", blocked_category="AUTH_NOT_READY") is FailureClass.AUTH_FAILED
    assert classify_verdict("fail") is FailureClass.TARGET_FAIL
    assert classify_verdict("pass") is None


def test_cleanup_has_priority_over_business_failure():
    assert classify_verdict("fail", cleanup_ok=False) is FailureClass.CLEANUP_FAILED


def test_exception_type_refines_env_error():
    assert classify_verdict("env_error") is FailureClass.ENV_ERROR
    assert classify_verdict("env_error", exc=TimeoutError("slow")) is FailureClass.TIMEOUT
    assert classify_verdict("env_error", exc=ConnectionError("refused")) is FailureClass.ENV_ERROR
    assert classify_verdict("env_error", exc=PermissionError("denied")) is FailureClass.AUTH_FAILED


def test_classify_exception_stage_hints():
    assert classify_exception(RuntimeError("x"), stage="login") is FailureClass.AUTH_FAILED
    assert classify_exception(RuntimeError("x"), stage="selector") is FailureClass.ASSET_MISSING
    assert classify_exception(RuntimeError("x"), stage="fixture") is FailureClass.PREREQUISITE_FAILED
    assert classify_exception(KeyError("k")) is FailureClass.PLAN_ERROR
    assert classify_exception(ValueError("v")) is FailureClass.SPEC_ERROR
    assert classify_exception(RuntimeError("x")) is FailureClass.UNKNOWN


def test_timeout_like_class_names_are_detected():
    class TimeoutException(RuntimeError):
        pass

    assert classify_exception(TimeoutException("playwright timeout")) is FailureClass.TIMEOUT


def test_classify_timeout_text_maps_to_timeout_not_unknown():
    """真实框架报错是文本(PwTimeoutError / Timeout ...ms exceeded),要能归到 TIMEOUT。"""
    assert classify_error_text("TimeoutError: Timeout 20000ms exceeded") is FailureClass.TIMEOUT
    assert classify_error_text("PwTimeoutError: waiting for locator") is FailureClass.TIMEOUT
    assert classify_error_text("Page.wait_for_selector: 30000ms exceeded") is FailureClass.TIMEOUT


def test_classify_error_text_auth_and_env():
    assert classify_error_text("login page detected") is FailureClass.AUTH_FAILED
    assert classify_error_text("401 Unauthorized") is FailureClass.AUTH_FAILED
    assert classify_error_text("net::ERR_CONNECTION_REFUSED") is FailureClass.ENV_ERROR
    assert classify_error_text("ENOTFOUND example.test") is FailureClass.ENV_ERROR
    assert classify_error_text("") is FailureClass.UNKNOWN


def test_classify_error_text_locator_and_assertion():
    assert classify_error_text("点击失败(所有定位策略落空)") is FailureClass.ASSET_MISSING
    assert classify_error_text("locator resolved to 0 elements") is FailureClass.ASSET_MISSING
    assert classify_error_text("断言失败: 期望 A 实际 B", assertion_failed=True) is FailureClass.TARGET_FAIL


def test_timeout_wins_over_assertion_flag():
    """有失败断言行 + 超时文本时,超时优先,不能被算成断言失败。"""
    assert classify_error_text(
        "Timeout 20000ms exceeded", assertion_failed=True) is FailureClass.TIMEOUT


def test_canonical_failure_attribution_uses_failure_class():
    assert canonical_failure({"status": "FAILED", "verdict": "FAIL", "reason": "Timeout 30000ms exceeded"}) == "environment"
    assert canonical_failure({"status": "AUTH_REQUIRED", "verdict": "BLOCKED", "reason": "login"}) == "auth"
    assert canonical_failure({"status": "FAILED", "verdict": "FAIL", "reason": "点击失败(所有定位策略落空)"}) == "locator"
    assert canonical_failure({"status": "FAILED", "verdict": "FAIL",
                              "reason": "x", "acceptance": {"results": [{"gating": True, "passed": False}]}}) == "assertion"
    assert canonical_failure({"status": "FAILED", "verdict": "FAIL",
                              "cleanup": {"status": "FAILED"}}) == "cleanup"
    assert canonical_failure({"status": "BLOCKED", "verdict": "BLOCKED", "reason": "莫名其妙"}) == "other"


if __name__ == "__main__":
    test_gate_categories_map_to_documented_taxonomy()
    test_cleanup_has_priority_over_business_failure()
    test_exception_type_refines_env_error()
    test_classify_exception_stage_hints()
    test_timeout_like_class_names_are_detected()
    test_classify_timeout_text_maps_to_timeout_not_unknown()
    test_classify_error_text_auth_and_env()
    test_classify_error_text_locator_and_assertion()
    test_timeout_wins_over_assertion_flag()
    test_canonical_failure_attribution_uses_failure_class()
    print("failure class passed")
