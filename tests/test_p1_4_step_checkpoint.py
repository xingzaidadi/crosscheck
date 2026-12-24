"""P1-4: 每步 checkpoint —— v2 step 可选挂 oracle 子集与 page_health / url / dialog 轻量检查。"""
from __future__ import annotations

import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import case_v2  # noqa: E402
from core.case_v2 import validate_v2  # noqa: E402
from core.interfaces import CaseResult, Verdict  # noqa: E402
from core.spec import ExecSpec  # noqa: E402


def _case(*, oracles=None, steps=None, extra=None) -> dict:
    case = {
        "schema_version": 2, "case_id": "cp-1", "title": "每步 checkpoint", "suite_id": "s1",
        "traceability": {},
        "intent": {"under_test": "demo"},
        "preconditions": [],
        "action": {"capability": "list.query"},
        "oracles": oracles if oracles is not None else [
            {"id": "O-API", "subject": "api.code", "operator": "equals",
             "expected": 0, "proof": "api"},
            {"id": "O-UI", "subject": "ui.rows", "operator": "gte",
             "expected": 1, "proof": "ui"},
        ],
        "wait": {},
        "open_questions": [],
        "steps": steps if steps is not None else [
            {"action": "page", "value": "/orders"},
            {"action": "click", "target": "查询"},
        ],
    }
    if extra:
        case.update(extra)
    return case


def _healthy_evidence() -> dict:
    return {
        "api": {"code": 0},
        "ui": {"rows": 3,
               "page_health": {"url": "https://x.test/orders", "title": "订单",
                               "body_length": 120, "has_error": False},
               "dialog": {"open": False}},
    }


# ───────────────────────── 校验 ─────────────────────────


def test_step_without_checkpoint_is_untouched():
    from core.step_checkpoint import has_checkpoints

    case = _case()
    assert has_checkpoints(case) is False
    assert validate_v2(case) == []


def test_valid_checkpoint_passes_validation():
    from core.step_checkpoint import has_checkpoints

    case = _case(steps=[
        {"action": "page", "value": "/orders"},
        {"action": "click", "target": "查询", "checkpoint": {
            "oracles": ["O-API", {"id": "inline-1", "subject": "ui.rows",
                                  "operator": "gte", "expected": 1}],
            "wait": {"until": "O-API", "timeout_s": 2, "interval_s": 0.1},
            "checks": ["page_health", "url", "dialog"],
            "url": {"contains": "/orders"},
            "dialog": False,
        }},
    ])
    assert has_checkpoints(case) is True
    assert validate_v2(case) == []


def test_checkpoint_must_be_object():
    case = _case(steps=[{"action": "page", "value": "/x", "checkpoint": ["bad"]}])
    errors = validate_v2(case)
    assert any("checkpoint" in e and "对象" in e for e in errors), errors


def test_checkpoint_rejects_unknown_keys():
    case = _case(steps=[{"action": "page", "value": "/x",
                         "checkpoint": {"checks": ["url"], "unexpected": 1}}])
    errors = validate_v2(case)
    assert any("checkpoint" in e and "unexpected" in e for e in errors), errors


@pytest.mark.parametrize("checks,needle", [
    (["page_health", "bogus"], "bogus"),
    ("page_health", "列表"),
    (["url", "url"], "重复"),
])
def test_checkpoint_checks_validation(checks, needle):
    case = _case(steps=[{"action": "page", "value": "/x", "checkpoint": {"checks": checks}}])
    errors = validate_v2(case)
    assert any("checks" in e and needle in e for e in errors), errors


def test_checkpoint_empty_checks_without_oracles_rejected():
    case = _case(steps=[{"action": "page", "value": "/x",
                         "checkpoint": {"checks": []}}])
    errors = validate_v2(case)
    assert any("checkpoint" in e and "至少" in e for e in errors), errors


def test_checkpoint_oracles_must_reference_existing_case_oracle():
    case = _case(steps=[{"action": "page", "value": "/x",
                         "checkpoint": {"oracles": ["NOPE"], "checks": []}}])
    errors = validate_v2(case)
    assert any("NOPE" in e and "不存在" in e for e in errors), errors


@pytest.mark.parametrize("oracle,needle", [
    ({"subject": "a", "operator": "equals", "expected": 1}, "id"),
    ({"id": "i1", "operator": "equals", "expected": 1}, "subject"),
    ({"id": "i1", "subject": "a", "operator": "nope", "expected": 1}, "operator"),
    ({"id": "i1", "subject": "a", "operator": "equals", "expected": 1, "proof": "nope"}, "proof"),
])
def test_checkpoint_inline_oracle_shape(oracle, needle):
    case = _case(steps=[{"action": "page", "value": "/x",
                         "checkpoint": {"oracles": [oracle], "checks": []}}])
    errors = validate_v2(case)
    assert any("inline" in e and needle in e for e in errors), errors


def test_checkpoint_inline_oracle_id_cannot_shadow_case_oracle():
    case = _case(steps=[{"action": "page", "value": "/x", "checkpoint": {
        "oracles": [{"id": "O-API", "subject": "a", "operator": "equals", "expected": 1}],
        "checks": []}}])
    errors = validate_v2(case)
    assert any("O-API" in e and "冲突" in e for e in errors), errors


@pytest.mark.parametrize("wait,needle", [
    ({"timeout_s": 0}, "timeout_s"),
    ({"interval_s": -1}, "interval_s"),
    ({"until": "MISSING"}, "until"),
    ({"bogus": 1}, "bogus"),
    ("soon", "对象"),
])
def test_checkpoint_wait_validation(wait, needle):
    step = {"action": "page", "value": "/x", "checkpoint": {
        "oracles": ["O-API"], "checks": [], "wait": wait}}
    errors = validate_v2(_case(steps=[step]))
    assert any("wait" in e and needle in e for e in errors), errors


@pytest.mark.parametrize("url,needle", [
    ("", "url"),
    ({}, "url"),
    ({"regex": "x"}, "regex"),
    ({"contains": 1}, "contains"),
    (123, "url"),
])
def test_checkpoint_url_expectation_validation(url, needle):
    case = _case(steps=[{"action": "page", "value": "/x",
                         "checkpoint": {"checks": ["url"], "url": url}}])
    errors = validate_v2(case)
    assert any("url" in e and needle in e for e in errors), errors


@pytest.mark.parametrize("dialog,needle", [
    ("open", "dialog"),
    ({"open": "yes"}, "dialog"),
    ({"unexpected": True}, "unexpected"),
])
def test_checkpoint_dialog_expectation_validation(dialog, needle):
    case = _case(steps=[{"action": "page", "value": "/x",
                         "checkpoint": {"checks": ["dialog"], "dialog": dialog}}])
    errors = validate_v2(case)
    assert any("dialog" in e and needle in e for e in errors), errors


def test_checkpoint_validation_error_is_prefixed_with_step_index():
    case = _case(steps=[
        {"action": "page", "value": "/x"},
        {"action": "click", "target": "查询", "checkpoint": {"unknown": 1}},
    ])
    errors = validate_v2(case)
    assert any(e.startswith("step 1 checkpoint") for e in errors), errors


# ───────────────────────── 评估：oracle 子集 ─────────────────────────


def test_no_checkpoints_skips_evaluation():
    from core.step_checkpoint import evaluate_checkpoints

    summary = evaluate_checkpoints(_case(), evidence_supplier={})
    assert summary["status"] == "SKIPPED"
    assert summary["evaluated"] == 0
    assert summary["steps"] == []
    assert summary["passed"] is True


def test_oracle_subset_reference_passes_with_evidence():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[
        {"action": "page", "value": "/orders"},
        {"action": "click", "target": "查询",
         "checkpoint": {"oracles": ["O-API"], "checks": []}},
    ])
    summary = evaluate_checkpoints(case, evidence_supplier={"api": {"code": 0}})
    assert summary["status"] == "PASSED"
    assert summary["passed"] is True
    assert summary["evaluated"] == 1
    step = summary["steps"][0]
    assert step["step_index"] == 1
    assert step["action"] == "click"
    assert step["status"] == "PASSED"
    assert [c["kind"] for c in step["checks"]] == ["oracle"]
    assert step["checks"][0]["id"] == "O-API"
    assert step["checks"][0]["passed"] is True


def test_oracle_subset_mismatch_fails():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[
        {"action": "click", "target": "查询",
         "checkpoint": {"oracles": ["O-API"], "checks": []}},
    ])
    summary = evaluate_checkpoints(case, evidence_supplier={"api": {"code": 5}})
    assert summary["status"] == "FAILED"
    assert summary["passed"] is False
    assert summary["failed"] == [0]
    check = summary["steps"][0]["checks"][0]
    assert check["status"] == "FAILED"
    assert check["actual"] == 5


def test_oracle_subset_missing_evidence_is_inconclusive_not_fail():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[
        {"action": "click", "target": "查询",
         "checkpoint": {"oracles": ["O-API"], "checks": []}},
    ])
    summary = evaluate_checkpoints(case, evidence_supplier={})
    assert summary["status"] == "INCONCLUSIVE"
    assert summary["passed"] is False
    assert summary["inconclusive"] == [0]
    assert summary["failed"] == []
    assert summary["steps"][0]["checks"][0]["status"] == "INCONCLUSIVE"


def test_oracle_not_equals_on_missing_evidence_is_still_inconclusive():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(
        oracles=[{"id": "O-NE", "subject": "api.err", "operator": "not_equals",
                  "expected": "boom", "proof": "api"}],
        steps=[{"action": "click", "target": "查询",
                "checkpoint": {"oracles": ["O-NE"], "checks": []}}])
    summary = evaluate_checkpoints(case, evidence_supplier={"api": {}})
    assert summary["status"] == "INCONCLUSIVE"
    assert summary["steps"][0]["checks"][0]["status"] == "INCONCLUSIVE"


def test_inline_oracle_is_evaluated():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询", "checkpoint": {
        "oracles": [{"id": "inline-1", "subject": "api.code", "operator": "equals",
                     "expected": 0}],
        "checks": []}}])
    summary = evaluate_checkpoints(case, evidence_supplier={"api": {"code": 0}})
    assert summary["status"] == "PASSED"
    assert summary["steps"][0]["checks"][0]["id"] == "inline-1"


def test_poll_waits_for_until_with_timeout_and_interval():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询", "checkpoint": {
        "oracles": ["O-API"],
        "checks": [],
        "wait": {"until": "O-API", "timeout_s": 1.0, "interval_s": 0.01},
    }}])
    calls = {"n": 0}

    def supplier():
        calls["n"] += 1
        return {"api": {"code": 0 if calls["n"] >= 3 else 1}}

    summary = evaluate_checkpoints(case, evidence_supplier=supplier)
    assert calls["n"] >= 3
    assert summary["status"] == "PASSED"
    assert summary["steps"][0]["timed_out"] is False
    assert summary["steps"][0]["until"] == "O-API"
    assert summary["steps"][0]["until_passed"] is True


def test_poll_timeout_marks_timed_out_when_evidence_present_but_wrong():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询", "checkpoint": {
        "oracles": ["O-API"],
        "checks": [],
        "wait": {"timeout_s": 0.03, "interval_s": 0.01},
    }}])
    calls = {"n": 0}

    def supplier():
        calls["n"] += 1
        return {"api": {"code": 9}}

    summary = evaluate_checkpoints(case, evidence_supplier=supplier)
    step = summary["steps"][0]
    assert calls["n"] >= 2
    assert summary["status"] == "FAILED"
    assert step["timed_out"] is True


def test_poll_timeout_missing_evidence_stays_inconclusive_and_timed_out():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询", "checkpoint": {
        "oracles": ["O-API"],
        "checks": [],
        "wait": {"timeout_s": 0.02, "interval_s": 0.01},
    }}])
    summary = evaluate_checkpoints(case, evidence_supplier={})
    step = summary["steps"][0]
    assert summary["status"] == "INCONCLUSIVE"
    assert step["timed_out"] is True


def test_dict_evidence_supplier_is_accepted():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询",
                         "checkpoint": {"oracles": ["O-API"], "checks": []}}])
    assert evaluate_checkpoints(case, evidence_supplier={"api": {"code": 0}})["status"] == "PASSED"


# ───────────────────────── 评估：轻量检查 ─────────────────────────


def test_default_lightweight_checks_run_when_checks_omitted():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询",
                         "checkpoint": {"oracles": ["O-API"]}}])
    summary = evaluate_checkpoints(case, evidence_supplier=_healthy_evidence())
    step = summary["steps"][0]
    assert step["status"] == "PASSED"
    assert [c["kind"] for c in step["checks"]] == [
        "oracle", "page_health", "url", "dialog"]
    assert summary["status"] == "PASSED"


def test_default_checks_without_page_evidence_are_inconclusive():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询",
                         "checkpoint": {"oracles": ["O-API"]}}])
    summary = evaluate_checkpoints(case, evidence_supplier={"api": {"code": 0}})
    step = summary["steps"][0]
    assert step["status"] == "INCONCLUSIVE"
    assert summary["status"] == "INCONCLUSIVE"
    kinds = {c["kind"]: c["status"] for c in step["checks"]}
    assert kinds["oracle"] == "PASSED"
    assert kinds["page_health"] == "INCONCLUSIVE"
    assert kinds["url"] == "INCONCLUSIVE"
    assert kinds["dialog"] == "INCONCLUSIVE"


def test_page_health_fails_on_error_marker_or_empty_body():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询",
                         "checkpoint": {"checks": ["page_health"]}}])
    for health, expected_status in [
        ({"url": "https://x.test/a", "title": "t", "body_length": 10, "has_error": False}, "PASSED"),
        ({"url": "https://x.test/a", "title": "t", "body_length": 10, "has_error": True}, "FAILED"),
        ({"url": "https://x.test/a", "title": "t", "body_length": 0, "has_error": False}, "FAILED"),
        ({"url": "", "title": "t", "body_length": 10, "has_error": False}, "FAILED"),
        ({"url": "https://x.test/a", "title": "t", "has_error": False}, "INCONCLUSIVE"),
    ]:
        summary = evaluate_checkpoints(case, evidence_supplier={"page_health": health})
        assert summary["steps"][0]["checks"][0]["status"] == expected_status, health


def test_page_health_evidence_read_from_ui_namespace():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询",
                         "checkpoint": {"checks": ["page_health"]}}])
    evidence = {"ui": {"page_health": {"url": "https://x.test/a", "title": "t",
                                       "body_length": 10, "has_error": False}}}
    summary = evaluate_checkpoints(case, evidence_supplier=evidence)
    assert summary["status"] == "PASSED"


def test_url_check_contains_equals_matches_and_default_non_empty():
    from core.step_checkpoint import evaluate_checkpoints

    base = {"page_health": {"url": "https://x.test/orders/42", "title": "t",
                            "body_length": 10, "has_error": False}}
    cases = [
        (None, "PASSED"),
        ("/orders", "PASSED"),
        ("/missing", "FAILED"),
        ({"contains": "/orders", "matches": r"/orders/\d+$"}, "PASSED"),
        ({"equals": "https://x.test/other"}, "FAILED"),
    ]
    for expectation, expected_status in cases:
        checkpoint = {"checks": ["url"]}
        if expectation is not None:
            checkpoint["url"] = expectation
        case = _case(steps=[{"action": "click", "target": "查询", "checkpoint": checkpoint}])
        summary = evaluate_checkpoints(case, evidence_supplier=base)
        assert summary["steps"][0]["checks"][0]["status"] == expected_status, expectation


def test_url_check_inconclusive_without_url_evidence():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询",
                         "checkpoint": {"checks": ["url"], "url": "/orders"}}])
    summary = evaluate_checkpoints(case, evidence_supplier={})
    assert summary["status"] == "INCONCLUSIVE"


def test_dialog_check_boolean_and_dict_expectations():
    from core.step_checkpoint import evaluate_checkpoints

    cases = [
        (False, {"open": False}, "PASSED"),
        (False, {"open": True}, "FAILED"),
        (True, {"open": True}, "PASSED"),
        (True, {"open": False}, "FAILED"),
        ({"expected_open": True}, {"count": 2}, "PASSED"),
        ({"expected": False}, False, "PASSED"),
        (None, {"open": True}, "PASSED"),
        ({"open": True}, None, "INCONCLUSIVE"),
    ]
    for expectation, dialog_evidence, expected_status in cases:
        checkpoint = {"checks": ["dialog"]}
        if expectation is not None:
            checkpoint["dialog"] = expectation
        evidence = {} if dialog_evidence is None else {"dialog": dialog_evidence}
        case = _case(steps=[{"action": "click", "target": "查询", "checkpoint": checkpoint}])
        summary = evaluate_checkpoints(case, evidence_supplier=evidence)
        assert summary["steps"][0]["checks"][0]["status"] == expected_status, (
            expectation, dialog_evidence)


def test_dialog_evidence_read_from_ui_namespace():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[{"action": "click", "target": "查询",
                         "checkpoint": {"checks": ["dialog"], "dialog": False}}])
    summary = evaluate_checkpoints(case, evidence_supplier={"ui": {"dialog": {"open": False}}})
    assert summary["status"] == "PASSED"


# ───────────────────────── 聚合与优先级 ─────────────────────────


def test_multiple_steps_aggregate_and_priority():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[
        {"action": "click", "target": "查询",
         "checkpoint": {"checks": ["url"], "url": "/orders"}},
        {"action": "click", "target": "详情",
         "checkpoint": {"checks": ["url"], "url": "/detail"}},
        {"action": "hover", "target": "x", "checkpoint": {"checks": ["dialog"]}},
    ])
    evidence = dict(_healthy_evidence())
    evidence["ui"] = {k: v for k, v in evidence["ui"].items() if k != "dialog"}
    summary = evaluate_checkpoints(case, evidence_supplier=evidence)
    assert summary["evaluated"] == 3
    assert summary["failed"] == [1]
    assert summary["inconclusive"] == [2]
    assert summary["status"] == "FAILED"
    assert [s["step_index"] for s in summary["steps"]] == [0, 1, 2]
    assert [s["status"] for s in summary["steps"]] == ["PASSED", "FAILED", "INCONCLUSIVE"]


def test_inconclusive_only_when_no_failures():
    from core.step_checkpoint import evaluate_checkpoints

    case = _case(steps=[
        {"action": "click", "target": "详情",
         "checkpoint": {"checks": ["url"], "url": "/detail"}},
    ])
    summary = evaluate_checkpoints(case, evidence_supplier={})
    assert summary["status"] == "INCONCLUSIVE"
    assert summary["passed"] is False
    assert summary["inconclusive"] == [0]


# ───────────────────────── run_batch / ui_check 接入 ─────────────────────────


def _spec(case: dict) -> ExecSpec:
    return ExecSpec(case_id=case["case_id"], title=case["title"], level="", category="",
                    kind="query", mode="ui", act_via="auto", verify_status="human_verified",
                    feature="demo", db="", base_url="https://x.test", session="", request={},
                    ui={"page_url": "/orders"}, assertions={}, data_prep=[], steps=[], cleanup=[],
                    allowed_tables=[], mapping="", sample="", marker_field="", code_path="",
                    approve={}, verify_poll={}, prepare_state="", blocked="", needs_review=[],
                    raw={"raw_v2": case})


def test_finalize_runs_step_checkpoints_and_fails_on_failure():
    from run_batch import finalize_result

    case = _case(oracles=[], steps=[
        {"action": "click", "target": "查询",
         "checkpoint": {"checks": ["url"], "url": "/orders"}},
    ])
    result = finalize_result(_spec(case), CaseResult(
        case_id="cp-1", verdict=Verdict.PASS, details=[],
        report={"ui_evidence": {"page_health": {"url": "https://x.test/other", "title": "t",
                                                "body_length": 10, "has_error": False}}}))
    assert result.verdict is Verdict.FAIL
    assert result.report["step_checkpoints"]["status"] == "FAILED"
    assert any("step checkpoint" in d for d in result.details)


def test_finalize_marks_partial_when_step_checkpoint_inconclusive():
    from run_batch import finalize_result

    case = _case(oracles=[], steps=[{"action": "click", "target": "查询",
                                     "checkpoint": {"checks": ["url"], "url": "/orders"}}])
    result = finalize_result(_spec(case), CaseResult(
        case_id="cp-1", verdict=Verdict.PASS, details=[], report={}))
    assert result.verdict is Verdict.PARTIAL
    assert result.report["step_checkpoints"]["status"] == "INCONCLUSIVE"


def test_finalize_skips_when_no_checkpoints_and_no_case_oracles():
    from run_batch import finalize_result

    case = _case(steps=[{"action": "click", "target": "查询"}])
    case["oracles"] = []
    result = finalize_result(_spec(case), CaseResult(
        case_id="cp-1", verdict=Verdict.PASS, details=[], report={}))
    assert result.verdict is Verdict.PASS
    assert "step_checkpoints" not in result.report


def test_finalize_runs_step_checkpoint_even_without_case_oracles():
    from run_batch import finalize_result

    case = _case(oracles=[], steps=[
        {"action": "click", "target": "查询",
         "checkpoint": {"checks": ["page_health"]}},
    ])
    result = finalize_result(_spec(case), CaseResult(
        case_id="cp-1", verdict=Verdict.PASS, details=[],
        report={"ui_evidence": {"page_health": {"url": "https://x.test/orders", "title": "t",
                                                "body_length": 10, "has_error": False}}}))
    assert result.verdict is Verdict.PASS
    assert result.report["step_checkpoints"]["status"] == "PASSED"


def test_finalize_uses_step_evidence_override():
    from run_batch import finalize_result

    case = _case(oracles=[], steps=[
        {"action": "click", "target": "查询",
         "checkpoint": {"checks": ["url"], "url": "/orders"}},
    ])
    result = finalize_result(_spec(case), CaseResult(
        case_id="cp-1", verdict=Verdict.PASS, details=[],
        report={"ui_evidence": {"page_health": {"url": "https://x.test/other",
                                                "body_length": 10, "has_error": False}},
                "step_evidence": {"page_health": {"url": "https://x.test/orders",
                                                  "body_length": 10, "has_error": False}}}))
    assert result.verdict is Verdict.PASS
    assert result.report["step_checkpoints"]["status"] == "PASSED"


def test_validate_v2_still_accepts_plain_steps_after_change():
    plain = copy.deepcopy(_case())
    assert case_v2.validate_v2(plain) == []


def test_ui_check_report_exposes_page_health_and_dialog(monkeypatch, tmp_path):
    import core.ui_check as ui_check
    from types import SimpleNamespace

    class FakeProber:
        def __init__(self, **kwargs):
            self.captures = [SimpleNamespace(url="https://x.test/api/list", status=200,
                                             response_json={"code": 0}, request_body={},
                                             method="GET")]
            self.screenshots = []
            self.video_path = ""
            self.rendered_rows = {}
            self.value_reads = {}
            self.visibility_check = None
            self.replay_results = []
            self.page_health = {"url": "https://x.test/orders", "title": "t",
                                "body_length": 10, "has_error": False}
            self.dialog_state = {"open": False}

        def probe(self, url, **kwargs):
            return None

    monkeypatch.setattr(ui_check, "Prober", FakeProber)
    spec = _spec(_case())
    result = ui_check.run_ui_spec(spec, run_dir=tmp_path)
    assert result.report["ui_evidence"]["page_health"]["url"] == "https://x.test/orders"
    assert result.report["ui_evidence"]["dialog"] == {"open": False}
