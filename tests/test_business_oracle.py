"""B2 业务 Oracle DSL + 模板库单测:6 类模板、编译、判定、校验。"""
from __future__ import annotations

import pytest

from core.business_oracle import (
    compile_business_oracle,
    compile_business_oracles,
    evaluate_business_oracle,
    load_templates,
    resolve_ref,
    template_types,
    validate_business_oracle,
    validate_business_oracles,
)
from core.case_v2 import validate_v2
from core.evidence_model import INCONCLUSIVE, PROVEN, UNPROVEN
from core.oracle import _MISSING


def test_six_templates_are_shipped_and_loadable():
    types = template_types()
    assert types == ["amount_equals", "audit_contains", "count_equals",
                     "eventual_consistency", "object_state", "relation_exists"]
    templates = load_templates()
    for name, template in templates.items():
        assert template["required"], name
        assert template["defaults"].get("authority"), name


def test_compile_object_state_creates_db_authority_and_api_corroboration():
    item = {"id": "baseline_status_waiting", "type": "object_state",
            "target": {"layer": "db", "table": "purchase_cost_baseline", "field": "status"},
            "expect": "WAITING"}
    assertions = compile_business_oracle(item)
    by_id = {a["id"]: a for a in assertions}
    assert set(by_id) == {"baseline_status_waiting:db", "baseline_status_waiting:api"}
    db = by_id["baseline_status_waiting:db"]
    assert db["authority"] is True and db["corroborate"] is False
    assert db["layer"] == "db" and db["operator"] == "equals"
    assert db["expected"] == "WAITING" and db["strict"] is True
    assert db["evidence_required"] == ["sql"]
    assert db["target"] == "${db.purchase_cost_baseline.status}"
    api = by_id["baseline_status_waiting:api"]
    assert api["authority"] is False and api["corroborate"] is True
    assert api["layer"] == "api" and api["evidence_required"] == ["api_call"]
    assert api["target"] == "${api.status}"


def test_compile_amount_equals_and_eventual_and_audit():
    amount = {"id": "baseline_amount_matches", "type": "amount_equals",
              "left": "${api.baseline.total_amount}", "right": "${db.purchase_cost_baseline.total_amount}",
              "tolerance": 0.01}
    compiled = compile_business_oracle(amount)
    assert len(compiled) == 1
    a = compiled[0]
    assert a["operator"] == "approx_equals" and a["layer"] == "compare"
    assert a["expected"] == {"left": amount["left"], "right": amount["right"], "tolerance": 0.01}
    assert a["evidence_required"] == ["api_call", "sql"]

    eventual = {"id": "evt", "type": "eventual_consistency",
                "target": {"layer": "db", "table": "t", "field": "status"},
                "expect": "DONE", "timeout_s": 5, "interval_s": 0.5}
    ev = compile_business_oracle(eventual)
    assert ev[0]["eventual"] == {"timeout_s": 5.0, "interval_s": 0.5}

    audit = {"id": "audit", "type": "audit_contains", "source": "log",
             "expect": "CREATE purchase_cost_baseline"}
    au = compile_business_oracle(audit)
    assert au[0]["strict"] is False and au[0]["operator"] == "contains"
    assert au[0]["layer"] == "log"


def test_validate_rejects_unknown_type_missing_fields_and_bad_tolerance():
    assert validate_business_oracle({"id": "x", "type": "telepathy"})[0].startswith("business_oracle x")
    errors = validate_business_oracle({"id": "x", "type": "object_state"})
    assert any("target" in e for e in errors) and any("expect" in e for e in errors)
    bad = validate_business_oracle({"id": "x", "type": "amount_equals",
                                    "left": "a", "right": "b", "tolerance": -1})
    assert any("tolerance" in e for e in bad)
    bad_evt = validate_business_oracle({"id": "x", "type": "eventual_consistency",
                                        "target": "a", "expect": 1, "timeout_s": 0})
    assert any("timeout_s" in e for e in bad_evt)
    assert validate_business_oracles({"business_oracles": [
        {"id": "a", "type": "object_state", "target": "t.f", "expect": 1},
        {"id": "a", "type": "object_state", "target": "t.f", "expect": 1}]}) == [
        "business_oracles[1] 重复 id: a"]
    assert compile_business_oracles({"business_oracles": "oops"})["errors"] == [
        "business_oracles 必须是列表"]
    with pytest.raises(ValueError):
        compile_business_oracle({"id": "x", "type": "object_state"})


def test_resolve_ref_and_missing():
    evidence = {"api": {"baseline": {"total_amount": 100.0}}, "db": {"row": {"status": "WAITING"}}}
    assert resolve_ref("${api.baseline.total_amount}", evidence) == 100.0
    assert resolve_ref("${db.row.status}", evidence) == "WAITING"
    assert resolve_ref("${db.row.missing}", evidence) is _MISSING
    assert resolve_ref("${nope.x}", evidence) is _MISSING
    assert resolve_ref("", evidence) is _MISSING


def test_evaluate_object_state_proven_unproven_inconclusive():
    item = {"id": "s", "type": "object_state", "authority": "db", "corroborate": [],
            "target": {"layer": "db", "table": "baseline", "field": "status"}, "expect": "WAITING"}
    ok = evaluate_business_oracle(item, {"db": {"baseline": [{"status": "WAITING"}]}})
    assert ok["status"] == PROVEN and ok["actual"] == "WAITING"
    bad = evaluate_business_oracle(item, {"db": {"baseline": [{"status": "DONE"}]}})
    assert bad["status"] == UNPROVEN
    missing = evaluate_business_oracle(item, {"db": {}})
    assert missing["status"] == INCONCLUSIVE


def test_evaluate_amount_equals_tolerance_boundaries():
    item = {"id": "amt", "type": "amount_equals",
            "left": "${api.total}", "right": "${db.total}", "tolerance": 0.01}
    ok = evaluate_business_oracle(item, {"api": {"total": 100.0}, "db": {"total": 100.01}})
    assert ok["passed"] is True and ok["status"] == PROVEN
    bad = evaluate_business_oracle(item, {"api": {"total": 100.0}, "db": {"total": 100.02}})
    assert bad["passed"] is False and bad["status"] == UNPROVEN
    missing = evaluate_business_oracle(item, {"api": {"total": 100.0}})
    assert missing["status"] == INCONCLUSIVE
    non_numeric = evaluate_business_oracle(item, {"api": {"total": "x"}, "db": {"total": 1}})
    assert non_numeric["status"] == INCONCLUSIVE


def test_evaluate_count_and_relation_and_audit_and_eventual():
    count = {"id": "c", "type": "count_equals",
             "target": {"layer": "db", "table": "items", "where": {"status": "ACTIVE"}},
             "expect": 2}
    ev = {"db": {"items": [{"status": "ACTIVE"}, {"status": "ACTIVE"}, {"status": "CLOSED"}]}}
    assert evaluate_business_oracle(count, ev)["status"] == PROVEN
    assert evaluate_business_oracle(count, {"db": {"items": []}})["status"] == UNPROVEN

    relation = {"id": "r", "type": "relation_exists", "authority": "db",
                "target": "${db.items.0.id}"}
    assert evaluate_business_oracle(relation, {"db": {"items": [{"id": 1}]}})["status"] == PROVEN
    assert evaluate_business_oracle(relation, {"db": {"items": []}})["status"] == INCONCLUSIVE

    audit = {"id": "a", "type": "audit_contains", "source": "log", "expect": "CREATE baseline"}
    ok = evaluate_business_oracle(audit, {"log": ["2026 CREATE baseline id=1"]})
    assert ok["passed"] is True
    # 弱断言永不单独判 PROVEN
    assert ok["status"] == INCONCLUSIVE

    eventual = {"id": "e", "type": "eventual_consistency",
                "target": "${db.row.status}", "expect": "DONE"}
    assert evaluate_business_oracle(eventual, {"db": {"row": {"status": "DONE"}}})["status"] == PROVEN
    assert evaluate_business_oracle(eventual, {"db": {"row": {"status": "RUNNING"}}})["status"] == UNPROVEN


def test_case_v2_validate_v2_hooks_business_oracles():
    base = {
        "schema_version": 2, "case_id": "C-1", "title": "t",
        "traceability": {}, "intent": {"under_test": "x"}, "preconditions": [],
        "action": {"capability": "c"}, "oracles": [],
    }
    assert validate_v2({**base, "business_oracles": [
        {"id": "bo", "type": "object_state", "target": "t.f", "expect": 1}]}) == []
    errors = validate_v2({**base, "business_oracles": [{"id": "bo", "type": "nope"}]})
    assert any("business_oracles[0]" in e for e in errors)
    assert validate_v2({**base, "business_oracles": "oops"}) == ["business_oracles 必须是列表"]
