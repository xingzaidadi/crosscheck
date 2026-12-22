"""P1-7:负向用例扩源 —— 从 contract_ingest 契约(必填/枚举/类型/状态机)派生对抗用例。"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from core.adversarial import gen_from_contract, gen_state_invalid, to_v2_case
from core.case_auditor import audit_case
from core.case_v2 import validate_v2
from scripts import adversarial_gen

CONTRACT = {
    "site": "demo",
    "source": "openapi",
    "endpoints": [{
        "http": "post", "path": "/api/orders", "method_name": "create",
        "request_dto": "OrderDTO", "response": None,
        "fields": [
            {"name": "orderNo", "type": "string", "required": True, "rules": []},
            {"name": "status", "type": "string", "required": False,
             "rules": [{"ann": "Enum", "arg": "NEW,PAID"}]},
            {"name": "qty", "type": "Integer", "required": False, "rules": []},
            {"name": "remark", "type": "string", "required": False, "rules": []},
        ],
    }],
    "state_machine": {
        "field": "status",
        "states": ["NEW", "PAID", "DONE"],
        "transitions": {"NEW": ["PAID"], "PAID": ["DONE"], "DONE": []},
    },
}


def test_gen_from_contract_derives_required_enum_type_state():
    items = gen_from_contract(CONTRACT)
    pairs = {(item["field"], item["kind"]) for item in items}
    assert ("orderNo", "required") in pairs
    assert ("status", "enum") in pairs
    assert ("qty", "type") in pairs
    assert ("remark", "required") not in pairs
    assert ("remark", "type") not in pairs
    transitions = [item for item in items if item["kind"] == "state_transition"]
    assert len(transitions) == 3, transitions
    assert {"NEW->DONE", "PAID->NEW", "DONE->NEW"} <= {t["invalid_value"] for t in transitions}
    assert any(item["kind"] == "state" for item in items)
    by_key = {(item["field"], item["kind"]): item for item in items}
    assert by_key[("orderNo", "required")]["invalid_value"] == ""
    assert by_key[("status", "enum")]["invalid_value"] == "__NOT_IN_ENUM__"
    assert by_key[("qty", "type")]["invalid_value"] == "abc"
    assert all(item["method"] == "POST" and item["path"] == "/api/orders"
               for item in items if item["kind"] in {"required", "enum", "type"})
    assert all(item["why"] for item in items)
    assert len({item["case_id"] for item in items}) == len(items)


def test_contract_field_inline_enum_is_supported():
    contract = {"site": "demo", "source": "openapi", "endpoints": [{
        "http": "put", "path": "/api/x", "fields": [
            {"name": "level", "type": "string", "required": False, "enum": ["LOW", "HIGH"],
             "rules": []},
        ],
    }]}
    items = gen_from_contract(contract)
    assert any(i["field"] == "level" and i["kind"] == "enum" for i in items)


def test_gen_state_invalid_without_transitions_only_reports_unknown_state():
    items = gen_state_invalid({"field": "status", "states": ["A", "B"]})
    assert [i["kind"] for i in items] == ["state"]


def test_to_v2_case_is_valid_and_audit_ready():
    item = gen_from_contract(CONTRACT)[0]
    case = to_v2_case(item, source_file="contract.json", commit="abc")
    assert validate_v2(case) == []
    assert case["oracles"][0]["proof"] == "api"
    assert case["oracles"][0]["expected"] == 400
    assert case["provenance"]["source_file"] == "contract.json"
    assert case["provenance"]["commit"] == "abc"
    assert case["adversarial"]["kind"] == item["kind"]
    audit = audit_case(case)
    assert audit["ready"] is True, audit


def test_scripts_adversarial_gen_run_writes_outputs(tmp_path):
    contract_path = tmp_path / "contract.json"
    contract_path.write_text(json.dumps(CONTRACT, ensure_ascii=False), encoding="utf-8")
    constraints_path = tmp_path / "constraints.json"
    constraints_path.write_text(json.dumps({
        "constraints": {
            "name": {"required": True, "type": "varchar", "enum": []},
            "status": {"required": False, "type": "varchar", "enum": ["A", "B"]},
            "qty": {"required": False, "type": "int", "enum": []},
        },
        "state_machine": {"field": "status", "states": ["A", "B"],
                          "transitions": {"A": ["B"], "B": []}},
    }, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "neg.json"
    cases_out = tmp_path / "cases"
    rep = adversarial_gen.run(contract=str(contract_path), constraints=str(constraints_path),
                              out=str(out), cases_out=str(cases_out))
    # 契约: required 1 + enum 1 + type 1 + state_transition 3 + state 1 = 7
    # 约束: required 1 + enum 1 + type 1 + state_transition 1 + state 1 = 5
    assert rep["total"] == 12, rep["by_kind"]
    assert rep["by_kind"]["required"] == 2
    assert rep["by_kind"]["enum"] == 2
    assert rep["by_kind"]["type"] == 2
    assert rep["by_kind"]["state_transition"] == 4
    assert out.is_file()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["total"] == 12
    yaml_files = sorted(cases_out.glob("ADV-*.yaml"))
    assert len(yaml_files) == 12
    case = yaml.safe_load(yaml_files[0].read_text(encoding="utf-8"))
    assert validate_v2(case) == []
    assert (cases_out / "_adversarial-report.json").is_file()
