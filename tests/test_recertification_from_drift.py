"""Phase 3 三.1:asset_recertification 接 drift 报告 —— 严重漂移半自动发起复认证。"""
from __future__ import annotations

import pytest
import yaml

from core.asset_recertification import (
    approve_recertification, request_recertification_from_drift, submit_recertification_evidence,
)


def _write(suite, folder, asset_id, data):
    path = suite / "approved_assets" / folder / f"{asset_id.replace(':', '_')}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def _suite(tmp_path):
    suite = tmp_path / "suite"
    _write(suite, "fixtures", "fixture:one", {
        "fixture_id": "fixture:one", "status": "approved", "approved_by": "qa",
        "health": {"status": "healthy"},
    })
    _write(suite, "oracles", "oracle:two", {
        "oracle_id": "oracle:two", "status": "approved", "approved_by": "qa",
        "health": {"status": "degraded"},
    })
    _write(suite, "fixtures", "fixture:draft", {
        "fixture_id": "fixture:draft", "status": "draft",
    })
    _write(suite, "fixtures", "fixture:untouched", {
        "fixture_id": "fixture:untouched", "status": "approved", "approved_by": "qa",
        "health": {"status": "healthy"},
    })
    return suite


def _report(severity="major", impacted=None):
    return {
        "page": "list", "route": "/orders/list", "severity": severity, "drift_rate": 0.25,
        "impacted_assets": impacted if impacted is not None else
        ["fixture:one", "oracle:two", "fixture:notfound", "fixture:draft"],
        "repair_candidates": [{
            "asset": "fixture:one", "change": "selector_replace", "from": "#a", "to": "#b",
            "confidence": 0.95, "status": "draft",
        }],
    }


def test_drift_report_requests_recertification_for_impacted_approved_assets(tmp_path):
    suite = _suite(tmp_path)
    result = request_recertification_from_drift(suite, _report(), requester="liu",
                                                 reason="selector drift")
    requested = {item["asset_id"] for item in result["requested"]}
    assert requested == {"fixture:one", "oracle:two"}
    skipped = {item["asset_id"]: item["reason"] for item in result["skipped"]}
    assert skipped["fixture:notfound"] == "asset_not_found"
    assert skipped["fixture:draft"] == "not_approved"

    asset = yaml.safe_load(
        (suite / "approved_assets" / "fixtures" / "fixture_one.yaml").read_text(encoding="utf-8"))
    assert asset["health"]["status"] == "recertification_pending"
    assert asset["recertification"]["status"] == "pending"
    assert asset["recertification"]["trigger"] == "drift"
    assert asset["recertification"]["requested_by"] == "liu"
    assert any("selector_replace" in item for item in asset["recertification"]["evidence"])
    oracle = yaml.safe_load(
        (suite / "approved_assets" / "oracles" / "oracle_two.yaml").read_text(encoding="utf-8"))
    assert oracle["health"]["status"] == "recertification_pending"
    untouched = yaml.safe_load(
        (suite / "approved_assets" / "fixtures" / "fixture_untouched.yaml").read_text(encoding="utf-8"))
    assert untouched["health"]["status"] == "healthy"


def test_drift_recertification_flows_into_existing_evidence_and_approval(tmp_path):
    suite = _suite(tmp_path)
    request_recertification_from_drift(suite, _report(impacted=["fixture:one"]), requester="liu")
    submit_recertification_evidence(suite, "fixture", "fixture:one", submitter="qa",
                                    soak_runs=5, passed_runs=5, evidence=["soak.json"])
    result = approve_recertification(suite, "fixture", "fixture:one", reviewer="lead")
    assert result["status"] == "healthy"
    asset = yaml.safe_load(
        (suite / "approved_assets" / "fixtures" / "fixture_one.yaml").read_text(encoding="utf-8"))
    assert asset["recertification"]["status"] == "approved"
    assert asset["health"]["status"] == "healthy"


def test_repeated_drift_request_skips_already_pending(tmp_path):
    suite = _suite(tmp_path)
    request_recertification_from_drift(suite, _report(impacted=["fixture:one"]), requester="liu")
    again = request_recertification_from_drift(suite, _report(impacted=["fixture:one"]),
                                                requester="liu")
    assert again["requested"] == []
    assert again["skipped"] == [{"asset_id": "fixture:one", "reason": "already_pending"}]


def test_minor_drift_below_threshold_requests_nothing(tmp_path):
    suite = _suite(tmp_path)
    result = request_recertification_from_drift(suite, _report(severity="minor"), requester="liu")
    assert result["requested"] == []
    assert all(item["reason"] == "severity_below_threshold" for item in result["skipped"])
    asset = yaml.safe_load(
        (suite / "approved_assets" / "fixtures" / "fixture_one.yaml").read_text(encoding="utf-8"))
    assert asset["health"]["status"] == "healthy"


def test_request_recertification_from_drift_rejects_bad_inputs(tmp_path):
    suite = _suite(tmp_path)
    with pytest.raises(ValueError):
        request_recertification_from_drift(suite, _report(), requester="")
    with pytest.raises(ValueError):
        request_recertification_from_drift(suite, {"page": "x"}, requester="liu")
    with pytest.raises(ValueError):
        request_recertification_from_drift(suite, _report(), requester="liu",
                                           minimum_severity="bogus")
