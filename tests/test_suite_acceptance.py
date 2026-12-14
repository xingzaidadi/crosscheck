"""验收自检:一次 case-run 的 summary 是否足以交付。

这层只看"这次运行能不能被当作验收结论",不重复业务断言:
- 所有用例必须 PASS(FAIL/阻断直接拒收);
- 不允许 NEEDS_INPUT / DEFERRED / SKIP 混在结论里;
- 预期必须全部可判定、严格断言占比 100%;
- 请求了跨层就必须真的执行了跨层;
- 运行质量分不得低于阈值。
"""
from __future__ import annotations

from core.suite_acceptance import evaluate_suite_acceptance


def summary(**overrides):
    base = {
        "status": "PASSED",
        "total": 3,
        "pass": 3,
        "fail": 0,
        "needs_input": 0,
        "skip": 0,
        "coverage": {
            "total": 3,
            "strict_oracles": 8,
            "weak_oracles": 0,
            "strict_ratio": 1.0,
            "expectations": {
                "total": 12, "judgeable": 12, "unresolved": 0, "coverage": 1.0,
            },
        },
        "run_quality": {
            "score": 97.5,
            "grade": "A",
            "facts": {"cross_layer_requested": 2, "executed_layers": 2},
        },
        "results": [
            {"case_id": "A", "status": "PASSED"},
            {"case_id": "B", "status": "PASSED"},
            {"case_id": "C", "status": "PASSED"},
        ],
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = {**base[key], **value}
        else:
            base[key] = value
    return base


def test_complete_run_is_accepted():
    verdict = evaluate_suite_acceptance(summary())
    assert verdict["verdict"] == "PASS"
    assert verdict["reasons"] == []
    assert verdict["metrics"]["cases"] == 3
    assert verdict["metrics"]["quality"] == 97.5


def test_failed_case_rejects_run():
    verdict = evaluate_suite_acceptance(summary(**{
        "fail": 1, "pass": 2,
        "results": [{"case_id": "A", "status": "FAILED"},
                    {"case_id": "B", "status": "PASSED"},
                    {"case_id": "C", "status": "PASSED"}]}))
    assert verdict["verdict"] == "FAIL"
    assert any("条用例失败" in reason for reason in verdict["reasons"])


def test_blocked_case_rejects_run_even_without_fail_count():
    verdict = evaluate_suite_acceptance(summary(**{
        "skip": 1, "pass": 2, "results": [{"case_id": "A", "status": "BLOCKED"},
                                 {"case_id": "B", "status": "PASSED"},
                                 {"case_id": "C", "status": "PASSED"}]}))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert any("BLOCKED" in reason for reason in verdict["reasons"])


def test_unrun_cases_make_verdict_inconclusive():
    verdict = evaluate_suite_acceptance(summary(**{"needs_input": 1, "pass": 2}))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert any("NEEDS_INPUT" in reason for reason in verdict["reasons"])


def test_weak_oracles_reject_run():
    verdict = evaluate_suite_acceptance(summary(
        coverage={"weak_oracles": 2, "strict_ratio": 0.8}))
    assert verdict["verdict"] == "FAIL"
    assert any("弱断言" in reason for reason in verdict["reasons"])


def test_unjudgeable_expectations_reject_run():
    verdict = evaluate_suite_acceptance(summary(
        coverage={"expectations": {"total": 12, "judgeable": 10,
                                  "unresolved": 2, "coverage": 0.83}}))
    assert verdict["verdict"] == "FAIL"
    assert any("不可判定" in reason for reason in verdict["reasons"])


def test_unresolved_reason_names_the_offending_lines():
    results = [
        {"case_id": "A", "status": "PASSED",
         "acceptance": {"expectations": {"rows": [
             {"line": "页面分页显示共 228 条", "status": "unmatched"},
             {"line": "正常", "status": "strict"},
         ]}}},
        {"case_id": "B", "status": "PASSED"},
        {"case_id": "C", "status": "PASSED"},
    ]
    verdict = evaluate_suite_acceptance(summary(**{
        "results": results,
        "coverage": {"expectations": {"total": 12, "judgeable": 10,
                                      "unresolved": 2, "coverage": 0.83}},
    }))
    assert verdict["verdict"] == "FAIL"
    assert any("页面分页显示共 228 条" in reason for reason in verdict["reasons"])


def test_requested_cross_layer_must_be_executed():
    verdict = evaluate_suite_acceptance(summary(
        run_quality={"facts": {"cross_layer_requested": 3, "executed_layers": 1}}))
    assert verdict["verdict"] == "FAIL"
    assert any("跨层" in reason for reason in verdict["reasons"])


def test_quality_below_threshold_rejects_run():
    verdict = evaluate_suite_acceptance(
        summary(run_quality={"score": 72.0}), min_quality=90)
    assert verdict["verdict"] == "FAIL"
    assert any("质量分" in reason for reason in verdict["reasons"])


def test_missing_quality_is_inconclusive_not_pass():
    verdict = evaluate_suite_acceptance(summary(run_quality=None))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert any("质量分" in reason for reason in verdict["reasons"])


def test_empty_run_is_inconclusive():
    verdict = evaluate_suite_acceptance({"total": 0, "pass": 0})
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert verdict["metrics"]["cases"] == 0
