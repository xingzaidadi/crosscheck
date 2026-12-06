import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.failure_class import FailureClass, classify_exception, classify_verdict  # noqa: E402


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


if __name__ == "__main__":
    test_gate_categories_map_to_documented_taxonomy()
    test_cleanup_has_priority_over_business_failure()
    test_exception_type_refines_env_error()
    test_classify_exception_stage_hints()
    test_timeout_like_class_names_are_detected()
    print("failure class passed")
