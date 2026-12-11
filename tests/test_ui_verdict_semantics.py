"""UI 用例裁决语义:缺值/不可量测不能冒充产品失败(WS-144 TC02/TC05/TC06/TC07)。

纯函数回归,零浏览器:断言 `_decide_verdict` 的三态优先级与超时降级。
"""
from __future__ import annotations

from scripts.ui_test import _decide_verdict, _unresolved_on_timeout


def _oracle(passed):
    return {"kind": "visibility", "value": "x", "passed": passed}


def _verdict(**overrides):
    facts = {"technical": "PASS", "missing_inputs": [], "action_unresolved": False,
             "oracle_results": [_oracle(True)], "total": 1, "coverage": 1.0}
    facts.update(overrides)
    return _decide_verdict(**facts)


def test_page_level_failure_stays_fail():
    assert _verdict(technical="FAIL", missing_inputs=["输入 X"]) == "FAIL"


def test_missing_input_value_is_needs_input_not_product_fail():
    assert _verdict(missing_inputs=["在查询条件输入估算名称/成本测算编号"],
                    action_unresolved=True,
                    oracle_results=[_oracle(False)]) == "NEEDS_INPUT"


def test_unresolved_precondition_action_is_inconclusive_not_fail():
    assert _verdict(action_unresolved=True, oracle_results=[_oracle(False)]) == "INCONCLUSIVE"


def test_unmeasurable_oracle_is_inconclusive():
    assert _verdict(oracle_results=[_oracle(None)]) == "INCONCLUSIVE"


def test_measured_failure_still_fails():
    assert _verdict(oracle_results=[_oracle(False)]) == "FAIL"


def test_fully_measured_pass():
    assert _verdict() == "PASS"


def test_partial_coverage_is_inconclusive():
    assert _verdict(total=2, coverage=0.5) == "INCONCLUSIVE"


def test_locator_timeout_downgrades_to_unresolved():
    timed_out = _unresolved_on_timeout({
        "action": "go_to_page", "ok": False,
        "error": "Locator.click: Timeout 3000ms exceeded.",
    })
    assert timed_out["ok"] is None
    assert "无法量测" in timed_out["error"]


def test_non_timeout_failure_is_kept():
    assert _unresolved_on_timeout({"action": "go_to_page", "ok": False,
                                   "error": "boom"})["ok"] is False
    assert _unresolved_on_timeout({"action": "switch_tabs", "ok": None,
                                   "error": ""})["ok"] is None
