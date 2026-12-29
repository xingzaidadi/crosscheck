"""Phase 3 三.1:HEALED_SUSPECT —— 自愈成功但行为变化/无证据时不得判 PASS,必须附证据。"""
from __future__ import annotations

import json

from core.failure_class import FailureClass
from core.heal_evidence import evaluate_heal
from core.interfaces import Verdict


def _event(**over):
    base = {
        "step": "填写名称", "strategy": "candidate:id",
        "from": "#old-selector", "to": "[name=\"name\"]",
        "confidence": 0.9,
        "evidence": {"before_value": "a", "after_value": "a"},
        "behavior_changed": False,
    }
    base.update(over)
    return base


def test_no_heal_events_keeps_verdict_and_details():
    out = evaluate_heal([], verdict=Verdict.PASS, details=["校验通过"])
    assert out["verdict"] is Verdict.PASS
    assert out["failure_class"] == ""
    assert out["suspected"] is False
    assert out["healed"] is False
    assert out["details"] == ["校验通过"]


def test_healed_with_evidence_and_same_behavior_still_passes_but_is_recorded():
    out = evaluate_heal([_event()], verdict=Verdict.PASS, details=["校验通过"])
    assert out["verdict"] is Verdict.PASS
    assert out["suspected"] is False
    assert out["healed"] is True
    assert out["details"][0] == "校验通过"
    assert any("自愈" in item for item in out["details"])


def test_healed_without_evidence_is_not_pass():
    out = evaluate_heal([_event(evidence=None)], verdict=Verdict.PASS, details=["校验通过"])
    assert out["verdict"] is Verdict.PARTIAL
    assert out["failure_class"] == FailureClass.HEALED_SUSPECT.value == "HEALED_SUSPECT"
    assert out["suspected"] is True
    assert out["details"][0].startswith("HEALED_SUSPECT")
    assert "无证据" in out["details"][0]


def test_healed_with_behavior_change_is_suspect_with_evidence():
    out = evaluate_heal([_event(behavior_changed=True, evidence={"diff": "多了 1 行"})],
                        verdict=Verdict.PASS, details=["校验通过"])
    assert out["verdict"] is Verdict.PARTIAL
    assert out["failure_class"] == "HEALED_SUSPECT"
    assert out["suspected"] is True
    joined = "\n".join(out["details"])
    assert "行为变化" in joined
    assert "多了 1 行" in joined


def test_non_pass_verdict_is_untouched_even_with_suspect_heals():
    out = evaluate_heal([_event(evidence=None, behavior_changed=True)], verdict=Verdict.FAIL,
                        details=["断言失败"], failure_class="TARGET_FAIL")
    assert out["verdict"] is Verdict.FAIL
    assert out["failure_class"] == "TARGET_FAIL"
    assert out["suspected"] is False
    assert out["details"] == ["断言失败"]


def test_mixed_events_one_suspect_is_enough():
    out = evaluate_heal([_event(), _event(evidence="")], verdict=Verdict.PASS)
    assert out["suspected"] is True
    assert out["verdict"] is Verdict.PARTIAL


def test_multiple_clean_heals_all_pass_and_summarize():
    out = evaluate_heal([_event(), _event(strategy="candidate:name")], verdict=Verdict.PASS)
    assert out["verdict"] is Verdict.PASS
    assert out["suspected"] is False
    assert "2" in out["details"][-1]


def test_none_or_malformed_inputs_are_tolerated():
    out = evaluate_heal(None, verdict=Verdict.PASS, details=None)
    assert out["verdict"] is Verdict.PASS
    assert out["details"] == []
    out = evaluate_heal(["not-a-dict", _event(evidence={"k": 1})], verdict=Verdict.PASS)
    assert out["verdict"] is Verdict.PASS
    assert json.dumps(out, ensure_ascii=False)
