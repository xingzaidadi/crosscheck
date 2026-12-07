"""Case v2 原生 adapter 绑定:步骤直接生成 UI 动作,oracle 直接绑到 v2 评估结果。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.case_v2 import to_legacy_execution  # noqa: E402
from core.interfaces import CaseResult, Verdict  # noqa: E402
from core.spec import ExecSpec  # noqa: E402
from core.suite_compiler import _validate_binding_target, compile_case  # noqa: E402
from core.suite_context import SuiteContext  # noqa: E402
from core.suite_dsl import case_content_hash  # noqa: E402


def v2_case(*, oracles=None, steps=None, cleanup=True) -> dict:
    case = {
        "schema_version": 2, "case_id": "native-1", "title": "原生绑定", "suite_id": "s1",
        "traceability": {},
        "intent": {"under_test": "demo"},
        "preconditions": [],
        "action": {"capability": "list.query"},
        "oracles": oracles if oracles is not None else [
            {"id": "A-API", "subject": "api.code", "operator": "equals",
             "expected": 0, "proof": "api"},
        ],
        "wait": {},
        "open_questions": [],
        "steps": steps if steps is not None else [
            {"action": "page", "value": "/list"},
            {"action": "click", "target": "查询"},
            {"action": "fill", "target": "名称", "value": "x"},
        ],
    }
    if cleanup:
        case["cleanup"] = {"strategy": "marker", "targets": [{"table": "demo", "column": "name"}]}
    return case


def approved(case: dict) -> dict:
    case = dict(case)
    case["status"] = "ready"
    case["approval"] = {"status": "human_verified", "content_hash": case_content_hash(case)}
    return case


def compile_with_suite(case: dict):
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory) / "workspace"
        suite_dir = workspace / "suites" / "s1"
        suite_dir.mkdir(parents=True)
        (suite_dir / "suite.yaml").write_text("suite_id: s1\n", encoding="utf-8")
        context = SuiteContext.create(suite_dir, workspace)
        return compile_case(approved(case), {"suite_id": "s1"}, context)


def test_projection_builds_native_ui_actions_and_oracle_bindings():
    projected = to_legacy_execution(v2_case())
    execution = projected["execution"]
    assert execution["mode"] == "ui"
    assert execution["ui"]["page_url"] == "/list"
    assert execution["ui"]["actions"] == [
        {"action": "click", "text": "查询"},
        {"action": "text", "label": "名称", "value": "x"},
    ]
    assert "url_pattern" in execution["ui"]  # api oracle → 抓全部接口
    assert execution["assertion_bindings"]["A-API"] == {
        "layer": "api", "proof": "v2_oracle", "ref": "oracle_results.A-API",
    }


def test_v2_case_compiles_without_connector():
    spec = compile_with_suite(v2_case())
    assert spec.mode == "ui"
    assert spec.raw["assertion_ids"] == ["A-API"]
    assert spec.raw["assertion_bindings"]["A-API"]["proof"] == "v2_oracle"
    assert spec.raw["raw_v2"]["case_id"] == "native-1"


def test_v2_oracle_binding_must_reference_its_own_result():
    with pytest.raises(ValueError, match="its own"):
        _validate_binding_target("A-API", {"proof": "v2_oracle", "ref": "oracle_results.OTHER"}, {})


def test_db_oracle_requires_connector_binding():
    case = v2_case(oracles=[{"id": "A-DB", "subject": "db.row_count", "operator": "equals",
                             "expected": 1, "proof": "db"}])
    with pytest.raises(ValueError, match="connector"):
        compile_with_suite(case)


def _spec(case: dict) -> ExecSpec:
    return ExecSpec(case_id=case["case_id"], title=case["title"], level="", category="",
                    kind="query", mode="ui", act_via="auto", verify_status="human_verified",
                    feature="demo", db="", base_url="https://x.test", session="", request={},
                    ui={"page_url": "/list"}, assertions={}, data_prep=[], steps=[], cleanup=[],
                    allowed_tables=[], mapping="", sample="", marker_field="", code_path="",
                    approve={}, verify_poll={}, prepare_state="", blocked="", needs_review=[],
                    raw={"raw_v2": case, "assertion_ids": ["A-API"],
                         "assertion_bindings": {"A-API": {"layer": "api", "proof": "v2_oracle",
                                                          "ref": "oracle_results.A-API"}}})


def test_finalize_marks_native_oracle_executed_and_fails_on_mismatch():
    from run_batch import finalize_result

    case = v2_case()
    passing = finalize_result(_spec(case), CaseResult(
        case_id="native-1", verdict=Verdict.PASS, details=[],
        report={"oracle_evidence": {"api": {"code": 0}}}))
    assert passing.verdict is Verdict.PASS
    assert passing.executed_assertions == ["A-API"]
    assert passing.report["oracle_results"]["passed"] is True

    failing = finalize_result(_spec(case), CaseResult(
        case_id="native-1", verdict=Verdict.PASS, details=[],
        report={"oracle_evidence": {"api": {"code": 5}}}))
    assert failing.verdict is Verdict.FAIL
    assert failing.executed_assertions == ["A-API"]


def test_ui_report_exposes_api_and_ui_evidence(monkeypatch, tmp_path):
    import core.ui_check as ui_check

    class FakeProber:
        def __init__(self, **kwargs):
            self.captures = []
            self.screenshots = []
            self.video_path = ""
            self.rendered_rows = {}
            self.value_reads = {}
            self.visibility_check = None
            self.replay_results = []

        def probe(self, url, **kwargs):
            self.captures = [SimpleNamespace(url="https://x.test/api/list", status=200,
                                             response_json={"code": 0}, request_body={},
                                             method="GET")]

    monkeypatch.setattr(ui_check, "Prober", FakeProber)
    spec = _spec(v2_case())
    result = ui_check.run_ui_spec(spec, run_dir=tmp_path)
    assert result.report["api_response"] == {"code": 0}
    assert result.report["ui_evidence"]["rendered_rows"] == {}
    assert result.report["ui_evidence"]["value_reads"] == {}
