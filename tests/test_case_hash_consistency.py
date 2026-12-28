"""审批 content_hash 口径一致性:case-review 写入 = suite_dsl/suite_compiler 校验。

回归:case-review 写 core.case_v2.content_hash(64 位),suite_dsl.case_content_hash
曾截断为 16 位,导致已审批用例进 suite compile 被拒。
"""
from __future__ import annotations

import pytest

from core.case_review import review_case
from core.case_v2 import content_hash
from core.suite_compiler import compile_case
from core.suite_context import SuiteContext
from core.suite_dsl import case_content_hash, score_case
from core.success_rule import explain_case


def _ready_case() -> dict:
    return {
        "schema_version": 1, "case_id": "suite-a/case-1", "title": "列表三层一致", "suite_id": "suite-a",
        "status": "ready", "priority": "P0", "scenario_type": "query",
        "source": {"case_key": "TC01"}, "layers": {"required": ["ui", "api", "db"]},
        "traceability": {"requirements": ["REQ-001"]},
        "data": {"fixtures": [{"name": "existing"}]},
        "actions": {"ui": [{"open": {"path": "/list"}}]},
        "assertions": {
            "ui": [{"id": "A-UI", "visible": {"text": "item"}}],
            "api": [{"id": "A-API", "response": {"path": "code", "equals": 200}}],
            "db": [{"id": "A-DB", "row_count": {"table": "items", "equals": 1}}],
        },
        "cleanup": {"strategy": "marker", "targets": [{"table": "items", "column": "name"}]},
        "evidence": {"required": ["screenshot", "api_response", "db_result"]},
        "oracles": [{"id": "O-1", "proof": "api"}, {"id": "O-2", "proof": "db"}],
        "execution": {
            "mode": "ui", "feature": "items", "db": "demo",
            "ui": {"page_url": "/list", "url_pattern": "/api/items", "allow_empty": False,
                   "extract": {"rows_selector": "table tbody tr", "columns": {"name": "td"}}},
            "engine_assertions": {"response": {"status": 200},
                                  "db": [{"table": "items", "where": "name='x'", "row_count": 1}]},
            "assertion_bindings": {
                "A-UI": {"layer": "ui", "proof": "ui_check", "ref": "ui.extract"},
                "A-API": {"layer": "api", "proof": "api_response", "ref": "engine_assertions.response"},
                "A-DB": {"layer": "db", "proof": "db_assertion", "ref": "engine_assertions.db[0]"}},
        },
    }


def _context(tmp_path):
    workspace = tmp_path / "workspace"
    suite_dir = workspace / "suites" / "suite-a"
    suite_dir.mkdir(parents=True, exist_ok=True)
    (suite_dir / "suite.yaml").write_text("suite_id: suite-a\n", encoding="utf-8")
    return SuiteContext.create(suite_dir, workspace), {"suite_id": "suite-a",
                                                      "base_url": "https://test.example"}


def test_case_content_hash_equals_case_v2_content_hash():
    case = _ready_case()
    assert case_content_hash(case) == content_hash(case)
    assert len(case_content_hash(case)) == 64


def test_review_accept_hash_passes_compile(tmp_path):
    context, suite = _context(tmp_path)
    accepted = review_case(_ready_case(), decision="accept", reviewer="tester")
    assert accepted["approval"]["content_hash"] == content_hash(accepted)
    assert accepted["approval"]["content_hash"] == case_content_hash(accepted)
    assert score_case(accepted, "suite-a")["execution_ready"] is True
    spec = compile_case(accepted, suite, context)
    assert spec.raw["canonical_case_id"] == "suite-a/case-1"
    assert spec.raw["case_hash"] == content_hash(accepted)


def test_legacy_16_char_prefix_still_accepted(tmp_path):
    context, suite = _context(tmp_path)
    case = _ready_case()
    case["approval"] = {"status": "human_verified", "content_hash": content_hash(case)[:16]}
    assert score_case(case, "suite-a")["execution_ready"] is True
    spec = compile_case(case, suite, context)
    assert spec.raw["case_hash"] == content_hash(case)
    assert explain_case(case)["approval"]["hash_match"] is True


def test_tampered_case_still_rejected_after_accept(tmp_path):
    context, suite = _context(tmp_path)
    accepted = review_case(_ready_case(), decision="accept", reviewer="tester")
    accepted["title"] = "被改过的标题"
    errors = score_case(accepted, "suite-a")["errors"]
    assert any("content_hash" in error for error in errors)
    with pytest.raises(ValueError, match="content_hash"):
        compile_case(accepted, suite, context)
    assert explain_case(accepted)["approval"]["hash_match"] is False
