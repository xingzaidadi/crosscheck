from __future__ import annotations

import json
from pathlib import Path

from core.framework import (CanonicalCase, build_capability_graph, fingerprint,
                            load_suite_assets, plan_onboarding, schemas, validate_document)


def test_framework_plan_is_deterministic(tmp_path: Path):
    profile = {"capabilities": [{"id": "generic-api", "layers": ["api"]}]}
    cases = [CanonicalCase("suite/a-1", "A", "A", "P1", ["query"], ["api"], "state ready")]
    graph = build_capability_graph(profile, tmp_path)
    first = plan_onboarding(cases, graph, profile)
    second = plan_onboarding(cases, graph, profile)
    assert fingerprint(first) == fingerprint(second)
    assert len(first["readiness"]) == 1
    assert len(first["fixture_requirements"]) == 1


def test_framework_plan_reports_missing_layer():
    profile = {"capabilities": [{"id": "generic-api", "layers": ["api"]}]}
    cases = [CanonicalCase("suite/a-1", "A", "A", "P1", ["query"], ["mq"])]
    report = plan_onboarding(cases, build_capability_graph(profile, Path(".")), profile)
    assert report["readiness"][0]["status"] == "BLOCKED"
    assert report["gap_report"]["gaps"][0]["type"] == "ENVIRONMENT_MISSING"


def test_probe_evidence_closes_binding_gap(tmp_path: Path):
    profile = {"base_url": "https://example.invalid"}
    cases = [CanonicalCase("suite/C1-2", "A", "C1", "P1", ["query"], ["api"], "none",
                           steps="call GET /demo/api/items/list")]
    graph = build_capability_graph(profile, tmp_path)
    base = plan_onboarding(cases, graph, profile)
    assert any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in base["gap_report"]["gaps"])
    closed = plan_onboarding(cases, graph, profile, None, {"reachable": ["/demo/api/items/list"]})
    assert not any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in closed["gap_report"]["gaps"])
    assert closed["binding_candidates"][0]["status"] == "PROBED"
    miss = plan_onboarding(cases, graph, profile, None, {"reachable": ["/other/api/x"]})
    assert any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in miss["gap_report"]["gaps"])
    assert fingerprint(closed) == fingerprint(plan_onboarding(cases, graph, profile, None, {"reachable": ["/demo/api/items/list"]}))


def test_contract_and_spec_evidence_close_binding_gap(tmp_path: Path):
    profile = {"base_url": "https://example.invalid"}
    graph = build_capability_graph(profile, tmp_path)
    # write endpoint in prose: GET probe cannot reach it, but contract declares it
    cases = [CanonicalCase("suite/C1-2", "A", "C1", "P1", ["submit"], ["api"], "none",
                           steps="POST /demo/api/demand/submit")]
    base = plan_onboarding(cases, graph, profile)
    assert any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in base["gap_report"]["gaps"])
    # contract evidence: system declares the endpoint -> CONTRACT closure
    by_contract = plan_onboarding(cases, graph, profile, None,
                                  {"contract_endpoints": ["/demo/api/demand/submit"]})
    assert not any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in by_contract["gap_report"]["gaps"])
    assert by_contract["binding_candidates"][0]["status"] == "CONTRACT"
    # spec evidence keyed by case_id -> SPEC closure, independent of prose
    by_spec = plan_onboarding(cases, graph, profile, None,
                              {"spec_endpoints": {"suite/C1-2": ["/demo/api/demand/submit"]}})
    assert by_spec["binding_candidates"][0]["status"] == "SPEC"
    # spec evidence keyed by source_key (raw TC id) also matches
    by_spec_key = plan_onboarding(cases, graph, profile, None,
                                  {"spec_endpoints": {"C1": ["/demo/api/demand/submit"]}})
    assert by_spec_key["binding_candidates"][0]["status"] == "SPEC"
    # probe wins over contract when both present
    cases2 = [CanonicalCase("suite/C2-3", "A", "C2", "P1", ["query"], ["api"], "none",
                            steps="GET /demo/api/x/list")]
    both = plan_onboarding(cases2, graph, profile, None,
                           {"reachable": ["/demo/api/x/list"], "contract_endpoints": ["/demo/api/x/list"]})
    assert both["binding_candidates"][0]["status"] == "PROBED"


def test_canonical_schema_validation_is_real():
    schema = schemas()["canonical_case"]
    assert validate_document({"schema_version": 1, "case_id": "x", "title": "X",
                              "required_layers": ["api"]}, schema) == []
    assert validate_document({"schema_version": 1, "title": "X", "required_layers": "api"}, schema)


def test_reviewed_suite_assets_reduce_gaps(tmp_path: Path):
    suite = tmp_path / "suite"
    (suite / "generated_specs").mkdir(parents=True)
    (suite / "fixtures.yaml").write_text(
        "fixtures:\n  shared:\n    verified: true\n    case_keys: [C1]\n", encoding="utf-8")
    (suite / "generated_specs" / "C1.yaml").write_text(
        "case_id: C1\nmode: api\nverify_status: human_verified\nrequest:\n  url: /api/items\n"
        "engine_assertions:\n  response:\n    status: 200\n", encoding="utf-8")
    cases = [CanonicalCase("suite/C1-2", "A", "C1", "P1", ["query"], ["api"], "existing")]
    profile = {"base_url": "https://example.invalid"}
    assets = load_suite_assets(suite)
    report = plan_onboarding(cases, build_capability_graph(profile, tmp_path), profile, assets)
    types = {item["type"] for item in report["gap_report"]["gaps"]}
    assert "BINDING_REVIEW_REQUIRED" not in types
    assert "FIXTURE_MISSING" not in types
