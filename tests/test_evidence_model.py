"""B1 统一断言 / 证据模型单测:三态语义、provenance、层间权威对账。"""
from __future__ import annotations

import pytest

from core.evidence_model import (
    INCONCLUSIVE,
    PROVEN,
    UNPROVEN,
    build_assertion_model,
    evaluate_assertion_status,
    is_strict_assertion,
    normalize_assertion,
    normalize_evidence,
    normalize_provenance,
    resolve_layer_status,
)


def _oracle(oid="A-1", *, proof="ui", operator="equals", kind="field_value_equals",
            source="列表显示 1 行"):
    return {"id": oid, "proof": proof, "operator": operator, "kind": kind,
            "subject": "table.rows", "expected": 1, "source": source,
            "exec": {"kind": kind, "value": "x", "expected": 1}}


def test_normalize_assertion_fields_and_strictness():
    assertion = normalize_assertion(_oracle(), default_author="liusixing")
    assert assertion["id"] == "A-1"
    assert assertion["kind"] == "ui.field_value_equals"
    assert assertion["strict"] is True
    assert assertion["evidence_required"] == ["screenshot", "dom"]
    assert assertion["provenance"]["origin"] == "human"
    assert assertion["provenance"]["author"] == "liusixing"
    assert assertion["provenance"]["content_hash"].startswith("sha256:")
    assert assertion["status"] == INCONCLUSIVE


def test_weak_and_observed_assertions_are_never_strict():
    weak = normalize_assertion(_oracle(operator="contains", kind="text_contains"))
    observed = normalize_assertion(_oracle(proof="api", operator="exists", kind="api_observed"))
    assert weak["strict"] is False
    assert observed["strict"] is False
    assert is_strict_assertion(_oracle(proof="db", kind="db_field")) is True


def test_status_semantics_three_states():
    strict = normalize_assertion(_oracle())
    assert evaluate_assertion_status(strict, passed=True) == PROVEN
    assert evaluate_assertion_status(strict, passed=False) == UNPROVEN
    assert evaluate_assertion_status(strict, passed=True, evidence_present=False) == INCONCLUSIVE
    assert evaluate_assertion_status(strict, passed=None) == INCONCLUSIVE
    weak = normalize_assertion(_oracle(operator="contains", kind="text_contains"))
    assert evaluate_assertion_status(weak, passed=True) == INCONCLUSIVE


def test_provenance_rejects_unknown_origin_and_computes_hash():
    prov = normalize_provenance({"origin": "requirement", "requirement_id": "REQ-001",
                                 "source_quote": "列表默认展示待处理基线",
                                 "author": "liusixing", "approver": "liusixing"})
    assert prov["content_hash"].startswith("sha256:")
    same = normalize_provenance({"origin": "requirement", "requirement_id": "REQ-001",
                                 "source_quote": "列表默认展示待处理基线"})
    assert same["content_hash"] == prov["content_hash"]
    changed = normalize_provenance({"origin": "requirement", "requirement_id": "REQ-001",
                                    "source_quote": "改过的依据"})
    assert changed["content_hash"] != prov["content_hash"]
    with pytest.raises(ValueError):
        normalize_provenance({"origin": "vibes"})


def test_normalize_evidence_schema_and_validation():
    ev = normalize_evidence({"type": "sql", "uri": "file:///tmp/q.sql", "sha256": "abc",
                             "related_assertions": ["A-1"], "redaction": "none"})
    assert ev["layer"] == "db"
    assert ev["evidence_id"] == ""
    assert ev["related_assertions"] == ["A-1"]
    with pytest.raises(ValueError):
        normalize_evidence({"type": "guess"})
    with pytest.raises(ValueError):
        normalize_evidence({"type": "sql", "related_assertions": "A-1"})


def test_layer_authority_db_wins_and_api_must_agree():
    ok = resolve_layer_status({"db": "passed", "api": "passed", "ui": "passed"})
    assert ok["status"] == PROVEN
    assert ok["authority"] == "db"

    # API 成功但 DB 无变化(权威层失败) → UNPROVEN
    db_failed = resolve_layer_status({"db": "failed", "api": "passed"})
    assert db_failed["status"] == UNPROVEN

    # DB 与 API 不一致 → UNPROVEN 且给出 mismatch 两侧证据
    mismatch = resolve_layer_status({"db": "passed", "api": "failed"})
    assert mismatch["status"] == UNPROVEN
    assert mismatch["mismatch"][0]["layer"] == "api"
    assert mismatch["mismatch"][0]["authority"] == "db"
    assert mismatch["mismatch"][0]["authority_state"] == "passed"

    # DB/API 一致但 UI 不一致 → UI 层失败
    ui_failed = resolve_layer_status({"db": "passed", "api": "passed", "ui": "failed"})
    assert ui_failed["status"] == UNPROVEN
    assert "UI" in ui_failed["reason"]

    # 权威层缺证据 → INCONCLUSIVE
    assert resolve_layer_status({"api": "passed"})["status"] == INCONCLUSIVE
    assert resolve_layer_status({"db": None, "api": "passed"})["status"] == INCONCLUSIVE
    # 佐证层缺证据 → INCONCLUSIVE(evidence 列出的层都要采证)
    assert resolve_layer_status({"db": "passed", "api": "pending"})["status"] == INCONCLUSIVE


def test_build_assertion_model_maps_results_to_three_states():
    case = {"oracles": [_oracle("A-1"), _oracle("A-2", proof="api", kind="api_field"),
                        _oracle("A-3", operator="contains", kind="text_contains")]}
    result = {
        "execution": {"assertions": [
            {"v2_id": "A-1", "passed": True, "source": "列表显示 1 行"},
            {"v2_id": "A-3", "passed": True, "source": "列表显示 1 行"},
        ]},
        "layers": {"api": {"results": [{"id": "A-2", "status": "FAILED"}]}},
        "evidence": [{"type": "screenshot"}, {"type": "dom"}],
    }
    model = build_assertion_model(case, result)
    by_id = {item["id"]: item for item in model["assertions"]}
    assert by_id["A-1"]["status"] == PROVEN
    assert by_id["A-2"]["status"] == UNPROVEN
    assert by_id["A-3"]["status"] == INCONCLUSIVE  # 弱断言通过也不算 PROVEN
    assert model["summary"] == {PROVEN: 1, UNPROVEN: 1, INCONCLUSIVE: 1}
    assert model["by_layer"] == {"api": 1, "ui": 2}


def test_build_assertion_model_without_result_is_all_inconclusive():
    model = build_assertion_model({"oracles": [_oracle("A-1")]}, None)
    assert model["summary"] == {PROVEN: 0, UNPROVEN: 0, INCONCLUSIVE: 1}


def test_strict_assertion_missing_required_evidence_is_inconclusive():
    case = {"oracles": [_oracle("A-1", proof="db", kind="db_field")]}
    result = {"layers": {"db": {"results": [{"id": "A-1", "status": "PASSED"}]}},
              "evidence": [{"type": "screenshot"}]}
    model = build_assertion_model(case, result)
    assert model["assertions"][0]["status"] == INCONCLUSIVE
