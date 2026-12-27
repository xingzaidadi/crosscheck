"""Phase 1 需求端集成:requirement_model 覆盖统计进 suite_compiler 编译门禁。"""
from __future__ import annotations

from core import intent_planner as ip
from core import requirement_model as rm
from core.suite_compiler import compile_suite
from core.suite_context import SuiteContext
from core.suite_dsl import case_content_hash


def _case(case_id: str = "suite-a/case-1", requirements: list[str] | None = None,
          *, status: str = "ready", with_oracles: bool = True) -> dict:
    case = {
        "schema_version": 1, "case_id": case_id, "title": "列表三层一致", "suite_id": "suite-a",
        "status": status, "priority": "P0", "scenario_type": "query",
        "source": {"case_key": "TC01"}, "layers": {"required": ["ui", "api", "db"]},
        "traceability": {"requirements": list(requirements or ["REQ-001"])},
        "data": {"fixtures": [{"name": "existing"}]},
        "actions": {"ui": [{"open": {"path": "/list"}}]},
        "assertions": {
            "ui": [{"id": "A-UI", "visible": {"text": "item"}}],
            "api": [{"id": "A-API", "response": {"path": "code", "equals": 200}}],
            "db": [{"id": "A-DB", "row_count": {"table": "items", "equals": 1}}],
        },
        "cleanup": {"strategy": "marker", "targets": [{"table": "items", "column": "name"}]},
        "evidence": {"required": ["screenshot", "api_response", "db_result"]},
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
    if with_oracles:
        case["oracles"] = [{"id": "O-1", "proof": "api"}, {"id": "O-2", "proof": "db"}]
    case["approval"] = {"status": "human_verified", "content_hash": case_content_hash(case)}
    return case


def _model(*req_ids: str) -> dict:
    return {"schema_version": 1, "items": [
        {"id": req_id, "kind": "rule", "text": f"条目 {req_id}", "status": "ready",
         "priority": "P0"} for req_id in req_ids]}


def _context(tmp_path):
    workspace = tmp_path / "workspace"
    suite_dir = workspace / "suites" / "suite-a"
    suite_dir.mkdir(parents=True, exist_ok=True)
    (suite_dir / "suite.yaml").write_text("suite_id: suite-a\n", encoding="utf-8")
    return SuiteContext.create(suite_dir, workspace), {"suite_id": "suite-a",
                                                      "base_url": "https://test.example"}


def _coverage_entries(invalid: list[dict]) -> list[dict]:
    return [entry for entry in invalid if entry.get("case_id") == "__coverage__"]


def test_compile_suite_without_requirement_model_unchanged(tmp_path):
    context, suite = _context(tmp_path)
    specs, invalid = compile_suite(suite, [_case()], context)
    assert len(specs) == 1 and invalid == []
    specs, invalid = compile_suite(suite, [_case()], context, requirement_model=None)
    assert len(specs) == 1 and invalid == []


def test_coverage_gate_blocks_partial_coverage(tmp_path):
    context, suite = _context(tmp_path)
    specs, invalid = compile_suite(suite, [_case(requirements=["REQ-001"])], context,
                                   requirement_model=_model("REQ-001", "REQ-002"))
    assert len(specs) == 1  # 用例本身可编译,门禁单独记一条 invalid
    entries = _coverage_entries(invalid)
    assert len(entries) == 1
    error = entries[0]["error"]
    assert error.startswith("requirement coverage gate failed: coverage=0.5 < 1.0; gaps=1")
    assert "REQ-002" in error and "missing_case" in error
    assert "missing_oracle" in error and "missing_evidence" in error


def test_coverage_gate_passes_full_coverage(tmp_path):
    context, suite = _context(tmp_path)
    specs, invalid = compile_suite(suite, [_case(requirements=["REQ-001"])], context,
                                   requirement_model=_model("REQ-001"))
    assert len(specs) == 1 and invalid == []
    # 空模型(无条目)覆盖率为 1.0,不阻断
    specs, invalid = compile_suite(suite, [_case()], context,
                                   requirement_model={"items": []})
    assert len(specs) == 1 and invalid == []


def test_coverage_gate_min_coverage_and_allow_partial(tmp_path):
    context, suite = _context(tmp_path)
    cases = [_case(requirements=["REQ-001"])]
    model = _model("REQ-001", "REQ-002")

    specs, invalid = compile_suite(suite, cases, context, requirement_model=model,
                                   min_coverage=0.5, allow_partial=True)
    assert len(specs) == 1 and invalid == []

    specs, invalid = compile_suite(suite, cases, context, requirement_model=model,
                                   min_coverage=0.5, allow_partial=False)
    assert _coverage_entries(invalid), "allow_partial=False 时存在缺口应阻断"

    specs, invalid = compile_suite(suite, cases, context, requirement_model=model,
                                   min_coverage=0.6, allow_partial=True)
    entries = _coverage_entries(invalid)
    assert entries and "coverage=0.5 < 0.6" in entries[0]["error"]


def test_draft_cases_do_not_count_toward_coverage(tmp_path):
    context, suite = _context(tmp_path)
    ready = _case("suite-a/case-1", ["REQ-001"], status="ready")
    draft = _case("suite-a/case-2", ["REQ-002"], status="draft")
    specs, invalid = compile_suite(suite, [ready, draft], context,
                                   requirement_model=_model("REQ-001", "REQ-002"))
    assert len(specs) == 1  # draft 不编译
    entries = _coverage_entries(invalid)
    assert entries and "REQ-002" in entries[0]["error"]
    # 晋级为 ready 后覆盖闭环,门禁通过
    draft["status"] = "ready"
    draft["approval"] = {"status": "human_verified", "content_hash": case_content_hash(draft)}
    specs, invalid = compile_suite(suite, [ready, draft], context,
                                   requirement_model=_model("REQ-001", "REQ-002"))
    assert len(specs) == 2 and invalid == []


def test_business_oracles_only_count_as_oracle_and_evidence(tmp_path):
    context, suite = _context(tmp_path)
    case = _case(requirements=["REQ-001"])
    specs, invalid = compile_suite(suite, [case], context,
                                   requirement_model=_model("REQ-001"))
    assert len(specs) == 1 and invalid == []
    report = rm.coverage_traceability(_model("REQ-001"), [case])
    assert report["by_requirement"]["REQ-001"]["oracles"] >= 1
    assert set(report["by_requirement"]["REQ-001"]["evidence"]) >= {"api", "db"}
    # 仅带 business_oracles 的 v2 用例同样计入 Oracle 数与证据层
    v2_case = {"schema_version": 2, "case_id": "INT-1-CASE", "status": "draft",
               "traceability": {"requirements": ["REQ-001"]},
               "business_oracles": [{"id": "BO-1", "authority": "ui", "corroborate": ["api"]}]}
    v2_report = rm.coverage_traceability(_model("REQ-001"), [v2_case])
    entry = v2_report["by_requirement"]["REQ-001"]
    assert entry["status"] == "covered"
    assert entry["oracles"] == 1 and set(entry["evidence"]) == {"ui", "api"}


def test_intent_planner_drafts_are_blocked_until_reviewed(tmp_path):
    prd = ("# 订单管理\n## 5.2 订单列表\n"
           "- 角色：销售员，在「订单列表」页面中应展示订单编号\n"
           "- 订单编号必填，最大长度 20\n")
    model = rm.extract_items(prd, source_type="prd", module="order")
    planned = ip.plan_cases(model, module="order")
    assert planned["cases"] and all(case["status"] == "draft" for case in planned["cases"])
    assert planned["gate"]["passed"] is True  # 草稿侧覆盖闭环(覆盖统计不依赖 status)
    context, suite = _context(tmp_path)
    specs, invalid = compile_suite(suite, planned["cases"], context, requirement_model=model)
    assert specs == []  # 一律 draft,不能直接编译
    entries = _coverage_entries(invalid)
    assert entries, "draft 用例不应满足编译门禁"
    assert "coverage=0.0" in entries[0]["error"]
