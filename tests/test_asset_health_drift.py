"""Phase 3 三.1:资产健康接入页面差异率(drift_rate)+ 维护成本指标(人工修复/平均修复时间/自动修复成功率/替代工时)。"""
from __future__ import annotations

import json

import pytest
import yaml

from core.asset_health import (
    aggregate_asset_health, aggregate_maintenance_cost, update_approved_asset_health,
)


def _summary(root, run_id, verdict="pass", failure_class=""):
    path = root / run_id
    path.mkdir(parents=True)
    (path / "summary.json").write_text(json.dumps({
        "run_id": run_id,
        "cases": [{
            "case_id": "suite/TC1", "verdict": verdict, "failure_class": failure_class,
            "cleanup_ok": True,
            "asset_usage": {"fixture": {"asset_id": "fixture:one"},
                             "oracle": {"asset_id": "oracle:one"}},
        }],
    }), encoding="utf-8")


def _drift_report():
    return {
        "page": "list", "route": "/orders/list", "severity": "major", "drift_rate": 0.25,
        "impacted_assets": ["fixture:one"], "changes": [], "repair_candidates": [],
    }


def _events():
    return [
        {"asset": "fixture:one", "kind": "manual_fix", "minutes": 30},
        {"asset": "fixture:one", "kind": "manual_fix", "minutes": 10},
        {"asset": "fixture:one", "kind": "auto_heal", "success": True, "minutes": 2},
        {"asset": "fixture:one", "kind": "auto_heal", "success": False, "minutes": 4},
        {"asset": "fixture:one", "kind": "stable_substitution", "minutes_saved": 45},
        {"asset": "fixture:two", "kind": "auto_heal", "success": True, "minutes": 1},
    ]


def test_drift_rate_comes_from_page_drift_reports(tmp_path):
    runs = tmp_path / "runs"
    _summary(runs, "r1", "pass")
    report = aggregate_asset_health(runs, drift_reports=[_drift_report()])
    fixture = next(item for item in report["assets"] if item["asset_id"] == "fixture:one")
    oracle = next(item for item in report["assets"] if item["asset_id"] == "oracle:one")
    assert fixture["drift_rate"] == pytest.approx(0.25)
    assert fixture["drift_events"] == 1
    assert oracle["drift_rate"] == 0.0
    assert oracle["drift_events"] == 0


def test_aggregate_maintenance_cost_reports_four_metrics():
    cost = aggregate_maintenance_cost(_events())
    one = cost["assets"]["fixture:one"]
    assert one["manual_fixes"] == 2
    assert one["auto_heals"] == 2
    assert one["auto_heal_success_rate"] == pytest.approx(0.5)
    assert one["avg_repair_minutes"] == pytest.approx(11.5)
    assert one["total_repair_minutes"] == pytest.approx(46.0)
    assert one["stable_substitution_minutes_saved"] == pytest.approx(45.0)
    assert one["stable_substitutions"] == 1
    totals = cost["totals"]
    assert totals["manual_fixes"] == 2
    assert totals["auto_heals"] == 3
    assert totals["auto_heal_success_rate"] == pytest.approx(round(2 / 3, 4))
    assert totals["avg_repair_minutes"] == pytest.approx((30 + 10 + 2 + 4 + 1) / 5)
    assert totals["stable_substitution_minutes_saved"] == pytest.approx(45.0)


def test_aggregate_maintenance_cost_handles_empty_and_bad_events():
    cost = aggregate_maintenance_cost([])
    assert cost["totals"]["manual_fixes"] == 0
    assert cost["totals"]["auto_heal_success_rate"] is None
    assert cost["totals"]["avg_repair_minutes"] is None
    assert cost["assets"] == {}
    cost = aggregate_maintenance_cost([{"kind": "manual_fix", "minutes": "not-a-number"},
                                       "bad", {"asset": "a", "kind": "unknown_kind"}])
    assert cost["totals"]["manual_fixes"] == 1
    assert cost["totals"]["avg_repair_minutes"] is None


def test_aggregate_asset_health_merges_maintenance_events(tmp_path):
    runs = tmp_path / "runs"
    _summary(runs, "r1", "pass")
    report = aggregate_asset_health(runs, drift_reports=[_drift_report()],
                                    maintenance_events=_events())
    fixture = next(item for item in report["assets"] if item["asset_id"] == "fixture:one")
    assert fixture["maintenance"]["manual_fixes"] == 2
    assert fixture["maintenance"]["auto_heal_success_rate"] == pytest.approx(0.5)
    assert fixture["maintenance"]["stable_substitution_minutes_saved"] == pytest.approx(45.0)
    assert fixture["health"] == "healthy"
    assert report["maintenance_totals"]["manual_fixes"] == 2


def test_update_health_persists_drift_rate_and_maintenance(tmp_path):
    runs = tmp_path / "runs"
    _summary(runs, "r1", "pass")
    suite = tmp_path / "suite"
    path = suite / "approved_assets" / "fixtures" / "fixture_one.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump({"fixture_id": "fixture:one", "status": "approved",
                                    "approved_by": "qa", "content_hash": "original"}),
                    encoding="utf-8")
    report = aggregate_asset_health(runs, drift_reports=[_drift_report()],
                                    maintenance_events=_events())
    updated = update_approved_asset_health(suite, report)
    asset = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert updated and asset["status"] == "approved"
    assert asset["health"]["drift_rate"] == pytest.approx(0.25)
    assert asset["health"]["maintenance"]["manual_fixes"] == 2
    assert asset["health"]["status"] == "healthy"
