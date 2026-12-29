"""Phase 3 三.1:core/drift_drill —— 模拟 20 种元素变更演练(适配成功率≥80%、错误 PASS 0、召回≥90%)。"""
from __future__ import annotations

import json

from core import drift_drill as drill


def test_drill_runs_20_mutations_and_meets_thresholds():
    report = drill.run_drift_drill()
    summary = report["summary"]
    assert summary["total"] == 20
    assert len(report["mutations"]) == 20
    assert summary["adapt_rate"] >= 0.8, json.dumps(summary, ensure_ascii=False)
    assert summary["false_pass"] == 0, [row for row in report["mutations"] if row["false_pass"]]
    assert summary["recall"] >= 0.9
    assert summary["passed"] is True


def test_drill_covers_all_change_types():
    report = drill.run_drift_drill()
    types = {kind for row in report["mutations"] for kind in row["change_types"]}
    assert {"selector_changed", "text_changed", "structure_moved", "style_changed",
            "removed", "added", "route_changed"} <= types
    names = [row["name"] for row in report["mutations"]]
    assert len(set(names)) == 20


def test_drill_report_is_json_serializable_and_readable():
    report = drill.run_drift_drill()
    payload = json.dumps(report, ensure_ascii=False)
    assert "selector_changed" in payload
    text = drill.render_drill(report)
    assert "适配成功率" in text and "错误 PASS" in text and "召回" in text
    assert "通过" in text


def test_missed_impact_is_scored_as_false_pass():
    entries = [{
        "name": "missed", "expected_impacted": ["fixture:a"], "expect_change": True,
        "expected_repair": None, "expected_change_type": None,
        "report": {"impacted_assets": [], "changes": [{"type": "removed"}],
                   "repair_candidates": []},
    }, {
        "name": "wrong_repair", "expected_impacted": ["fixture:b"], "expect_change": True,
        "expected_repair": {"asset": "fixture:b", "change": "selector_replace",
                            "from": "#b", "to": "#b2"},
        "expected_change_type": None,
        "report": {"impacted_assets": ["fixture:b"], "changes": [{"type": "selector_changed"}],
                   "repair_candidates": [{"asset": "fixture:b", "change": "selector_replace",
                                          "from": "#b", "to": "#wrong", "confidence": 0.9,
                                          "status": "draft"}]},
    }]
    scored = drill.evaluate_drift_drill(entries)
    rows = {row["name"]: row for row in scored["mutations"]}
    assert rows["missed"]["false_pass"] is True
    assert rows["missed"]["adapted"] is False
    assert rows["wrong_repair"]["false_pass"] is False
    assert rows["wrong_repair"]["repair_ok"] is False
    assert rows["wrong_repair"]["adapted"] is False
    assert scored["summary"]["passed"] is False


def test_repair_candidate_must_be_draft_not_auto_activated():
    entry = {
        "name": "active_repair", "expected_impacted": ["fixture:c"], "expect_change": True,
        "expected_repair": {"asset": "fixture:c", "change": "selector_replace",
                            "from": "#c", "to": "#c2"},
        "expected_change_type": None,
        "report": {"impacted_assets": ["fixture:c"], "changes": [{"type": "selector_changed"}],
                   "repair_candidates": [{"asset": "fixture:c", "change": "selector_replace",
                                          "from": "#c", "to": "#c2", "confidence": 0.95,
                                          "status": "approved"}]},
    }
    scored = drill.evaluate_drift_drill([entry])
    assert scored["mutations"][0]["repair_ok"] is False
    assert scored["mutations"][0]["adapted"] is False
