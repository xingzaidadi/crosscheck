"""v2 用例合同 JSON Schema + 结构校验:AI 产出可自检,不合格合同不进入执行。"""
from __future__ import annotations

import json
from pathlib import Path

from core.case_contract import load_schema, validate_contract
from core.case_source import RawCase

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "case-contract.v2.schema.json"


def _case(**values):
    defaults = dict(name="TC9-列表查询", module="/模块/列表", level="P1",
                    preconditions="", steps_text="点击“详情”", expected_text="显示“订单编号”",
                    test_data="", notes="", tags="", edit_mode="", owner_name="", owner_id="",
                    role="", risk="")
    defaults.update(values)
    return RawCase(**defaults)


def test_schema_file_is_published_and_draft_2020_12():
    assert SCHEMA_PATH.is_file()
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["$schema"].startswith("https://json-schema.org/draft/2020-12")
    assert set(schema["required"]) >= {"schema_version", "case_id", "title", "steps", "oracles", "issues"}


def test_compiled_case_passes_structural_validation():
    from core.case_compile import compile_case
    case, _ = compile_case(_case(), "https://test.example/list")
    assert validate_contract(case) == []


def test_unknown_step_action_is_rejected():
    from core.case_compile import compile_case
    case, _ = compile_case(_case(), "https://test.example/list")
    case["steps"].append({"action": "teleport", "target": "x"})
    errors = validate_contract(case)
    assert any("teleport" in error or "steps" in error for error in errors)


def test_unknown_oracle_operator_is_rejected():
    from core.case_compile import compile_case
    case, _ = compile_case(_case(), "https://test.example/list")
    case["oracles"][0]["operator"] = "approximately"
    assert validate_contract(case)


def test_missing_required_top_level_key_is_rejected():
    assert validate_contract({"schema_version": 2, "case_id": "X", "title": "t",
                              "steps": [], "oracles": []})


def test_load_schema_returns_mapping():
    schema = load_schema()
    assert schema["$id"].endswith("case-contract.v2.schema.json")
