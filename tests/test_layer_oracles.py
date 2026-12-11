"""P0-1:编译产出的 API/DB oracle 必须可判定,且不能在执行前被丢弃。

验收口径(框架层,不涉及业务用例):
- 编译器把「地址/状态/返回值」提取成 typed api oracle;
- 把「表/字段/等值条件」提取成 typed db oracle;
- 无法判定的部分显式标 NEEDS_CONFIG,而不是静默丢弃;
- oracle_to_plan_oracle 透传 api/db,requested_layers 自动包含对应层;
- 执行侧用同一套 evaluator 给出 PASSED/FAILED/NEEDS_CONFIG/INCONCLUSIVE。
"""
from types import SimpleNamespace

from core.case_compile import compile_case
from core.case_execution import (
    build_plan_from_case,
    oracle_to_plan_oracle,
    oracles_to_plan_oracles,
)
from core.layer_assertions import evaluate_api_layer, evaluate_api_oracle, evaluate_db_layer


def raw(**values):
    defaults = {
        "name": "TC-API", "case_id": "TC-API", "preconditions": "",
        "steps_text": "", "expected_text": "", "module": "列表",
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def minimal_case(**values):
    case = {
        "schema_version": 2,
        "case_id": "TC-1",
        "title": "t",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "TC-1"},
        "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {"url": "https://x.test/list"}},
        "oracles": [],
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "issues": [],
        "risk": "read_only",
        "source": {"steps": "", "expected": ""},
    }
    case.update(values)
    return case


def event(**values):
    row = {
        "id": "E-001", "step_id": "step-1", "method": "POST",
        "url": "https://x.test/sourcing/api/cost-estimation/page",
        "status": 200, "resource_type": "xhr", "content_type": "application/json",
        "body": {"data": {"status": "PENDING_APPROVAL", "success": True}},
        "body_text": '{"data":{"status":"PENDING_APPROVAL","success":true}}',
        "request_body": '{"pageNum":1}', "request_body_json": {"pageNum": 1},
    }
    row.update(values)
    return row


# ── 编译器:typed API ────────────────────────────────────────────────


def test_http_line_becomes_judgeable_api_request():
    case, issues = compile_case(
        raw(expected_text="POST /sourcing/api/cost-estimation/page 请求参数正确"),
        "https://x.test")
    api = [o for o in case["oracles"] if o["proof"] == "api"]
    assert len(api) == 1, case["oracles"]
    oracle = api[0]
    assert oracle["exec"]["kind"] == "api_request"
    assert oracle["exec"]["method"] == "POST"
    assert oracle["exec"]["path"] == "/sourcing/api/cost-estimation/page"
    # 方法/路径可判定;请求参数没有给预期值 → 显式 NEEDS_CONFIG,不是假装通过。
    assert any(item["code"] == "NEEDS_CONFIG" for item in issues), issues


def test_success_line_requires_2xx():
    case, _ = compile_case(
        raw(expected_text="DELETE /sourcing/api/cost-estimation/{id} 调用成功"),
        "https://x.test")
    oracle = next(o for o in case["oracles"] if o["proof"] == "api")
    assert oracle["exec"]["kind"] == "api_request"
    assert oracle["exec"]["expect_success"] is True


def test_state_change_becomes_typed_api_state():
    case, _ = compile_case(
        raw(expected_text="提交后状态变为 PENDING_APPROVAL"), "https://x.test")
    oracle = next(o for o in case["oracles"] if o["proof"] == "api")
    assert oracle["exec"]["kind"] == "api_state"
    assert oracle["exec"]["value"] == "PENDING_APPROVAL"


def test_return_true_becomes_typed_api_value():
    case, _ = compile_case(raw(expected_text="成功返回 true"), "https://x.test")
    oracle = next(o for o in case["oracles"] if o["proof"] == "api")
    assert oracle["exec"]["kind"] == "api_value"
    assert oracle["exec"]["value"] is True


def test_no_request_line_is_routed_but_needs_scope_config():
    case, issues = compile_case(raw(expected_text="不发起接口请求"), "https://x.test")
    oracle = next(o for o in case["oracles"] if o["proof"] == "api")
    assert oracle["exec"]["kind"] == "api_absent"
    # 没有给出具体接口范围,不能凭空断言"页面没有请求"。
    assert any(item["code"] == "NEEDS_CONFIG" for item in issues), issues


def test_untargeted_api_line_is_observed_but_needs_config():
    case, issues = compile_case(
        raw(expected_text="返回数据按筛选条件过滤"), "https://x.test")
    oracle = next(o for o in case["oracles"] if o["proof"] == "api")
    assert oracle["exec"]["kind"] == "api_observed"
    assert any(item["code"] == "NEEDS_CONFIG" for item in issues), issues


# ── 编译器:typed DB ─────────────────────────────────────────────────


def test_db_line_extracts_table_and_equality_conditions():
    case, _ = compile_case(
        raw(expected_text="price_complete_data 写入完整报价数据（price_type=BASE, price_source=COST_ESTIMATION）"),
        "https://x.test")
    oracle = next(o for o in case["oracles"] if o["proof"] == "db")
    assert oracle["exec"]["kind"] == "db_row_exists"
    assert oracle["exec"]["table"] == "price_complete_data"
    assert oracle["exec"]["where"] == {"price_type": "BASE", "price_source": "COST_ESTIMATION"}


def test_db_mention_without_table_is_needs_config():
    case, issues = compile_case(raw(expected_text="数据落库正确"), "https://x.test")
    oracle = next(o for o in case["oracles"] if o["proof"] == "db")
    assert oracle["exec"]["kind"] == "db_observed"
    assert any(item["code"] == "NEEDS_CONFIG" for item in issues), issues


# ── 编译产物 → 执行计划 ─────────────────────────────────────────────


def test_api_db_oracles_survive_plan_conversion():
    case, _ = compile_case(
        raw(expected_text="提交后状态变为 PENDING_APPROVAL\napproved_value 写入已审批最新值"),
        "https://x.test")
    plan_oracles = oracles_to_plan_oracles(case["oracles"])
    proofs = {item["proof"] for item in plan_oracles}
    assert proofs == {"api", "db"}, plan_oracles
    for item in plan_oracles:
        assert item["gating"] is False  # 跨层断言不参与 UI 门禁


def test_plan_requests_api_and_db_layers_from_compiled_oracles():
    case, _ = compile_case(
        raw(expected_text="POST /sourcing/api/x 调用成功\napproved_value 写入已审批最新值"),
        "https://x.test")
    plan = build_plan_from_case(case)
    assert plan.requested_layers == ["ui", "api", "db"], plan.requested_layers
    assert {item["kind"] for item in plan.oracles} == {"api_request", "db_row_exists"}


def test_legacy_compiled_case_without_exec_is_retrofitted_at_plan_time():
    """已存在的 68 份编译产物没有 exec;不能因此继续静默丢弃。"""
    case = minimal_case(oracles=[
        {"id": "A-001", "subject": "/sourcing/api/cost-estimation/page",
         "operator": "exists", "expected": True, "proof": "api", "strength": "L3",
         "source": "POST /sourcing/api/cost-estimation/page 请求参数正确"},
        {"id": "A-002", "subject": "写入已审批最新值投影（approved_value）",
         "operator": "exists", "expected": True, "proof": "db", "strength": "L3",
         "source": "写入已审批最新值投影（approved_value）"},
    ])
    plan = build_plan_from_case(case)
    assert plan.requested_layers == ["ui", "api", "db"]
    assert plan.oracles[0]["kind"] == "api_request"
    assert plan.oracles[0]["path"] == "/sourcing/api/cost-estimation/page"
    assert plan.oracles[1]["kind"] == "db_row_exists"
    assert plan.oracles[1]["table"] == "approved_value"


def test_manual_oracle_still_not_executed():
    assert oracle_to_plan_oracle({
        "proof": "manual", "subject": "localStorage", "operator": "exists",
        "expected": True, "source": "localStorage 保存成功",
    }) is None


def test_routed_issue_without_oracle_still_requests_layer():
    case = minimal_case(issues=[{"code": "ROUTED_API", "message": "routed"},
                                {"code": "ROUTED_DB", "message": "routed"}])
    plan = build_plan_from_case(case)
    assert plan.requested_layers == ["ui", "api", "db"]


# ── 执行侧 evaluator ────────────────────────────────────────────────


def test_api_request_matches_path_template_and_status():
    oracle = {"kind": "api_request", "method": "POST",
              "path": "/sourcing/api/cost-estimation/{id}/template/import",
              "expect_success": True}
    row = evaluate_api_oracle(oracle, [event(
        url="https://x.test/sourcing/api/cost-estimation/42/template/import?t=1")])
    assert row["status"] == "PASSED", row
    assert row["evidence"] == ["E-001"]


def test_api_request_absent_is_failed_not_dropped():
    oracle = {"kind": "api_request", "method": "POST", "path": "/sourcing/api/x"}
    row = evaluate_api_oracle(oracle, [event()])
    assert row["status"] == "FAILED", row


def test_api_request_without_traffic_is_inconclusive():
    oracle = {"kind": "api_request", "method": "POST", "path": "/sourcing/api/x"}
    assert evaluate_api_oracle(oracle, [])["status"] == "INCONCLUSIVE"


def test_api_state_and_value_search_json_bodies():
    assert evaluate_api_oracle({"kind": "api_state", "value": "PENDING_APPROVAL"},
                               [event()])["status"] == "PASSED"
    assert evaluate_api_oracle({"kind": "api_value", "value": True},
                               [event()])["status"] == "PASSED"
    missing = evaluate_api_oracle({"kind": "api_state", "value": "COMPLETED"}, [event()])
    assert missing["status"] == "FAILED"


def test_api_absent_passes_only_when_scope_is_known():
    assert evaluate_api_oracle(
        {"kind": "api_absent", "path": "/sourcing/api/x"}, [event()])["status"] == "PASSED"
    assert evaluate_api_oracle(
        {"kind": "api_absent", "path": "/sourcing/api/x"},
        [event(url="https://x.test/sourcing/api/x")])["status"] == "FAILED"
    assert evaluate_api_oracle(
        {"kind": "api_absent", "path": ""}, [event()])["status"] == "NEEDS_CONFIG"


def test_api_layer_aggregates_and_never_hides_config_gaps():
    oracles = [
        {"kind": "api_request", "method": "POST",
         "path": "/sourcing/api/cost-estimation/page"},
        {"kind": "api_observed", "value": "response"},
    ]
    layer = evaluate_api_layer(oracles, [event()])
    assert layer["status"] == "NEEDS_CONFIG", layer
    assert layer["counts"]["passed"] == 1 and layer["counts"]["needs_config"] == 1
    failed = evaluate_api_layer(
        [{"kind": "api_request", "method": "PUT", "path": "/sourcing/api/y"}], [event()])
    assert failed["status"] == "FAILED"


def test_db_layer_uses_row_exists_and_reports_missing_connector(tmp_path):
    layer = evaluate_db_layer(
        [{"kind": "db_row_exists", "table": "approved_value", "where": {}}], tmp_path)
    assert layer["status"] == "NEEDS_CONFIG", layer
    assert layer["results"][0]["kind"] == "db_row_exists"


def test_db_row_exists_queries_read_only_connector(tmp_path, monkeypatch):
    import core.ui_agent.connectors as connectors

    seen = {}

    def fake_db_row_exists(workspace, *, table, where=None, db_name=""):
        seen.update({"table": table, "where": where, "db_name": db_name})
        return {"status": "PASSED", "actual": 2, "table": table, "where": where}

    monkeypatch.setattr(connectors, "db_row_exists", fake_db_row_exists)
    layer = evaluate_db_layer(
        [{"kind": "db_row_exists", "table": "price_library",
          "where": {"price_type": "BASE"}}], tmp_path)
    assert layer["status"] == "PASSED", layer
    assert seen == {"table": "price_library", "where": {"price_type": "BASE"},
                    "db_name": ""}


def test_report_case_carries_cross_layer_verdicts():
    """层判定必须进入 summary.json,否则报告又退回"未执行"。"""
    from core.case_execution import to_report_case

    result = {
        "status": "FAILED",
        "layers": {"api": {"status": "FAILED", "results": [{"status": "FAILED"}],
                           "blocks": True}},
        "execution": {"status": "FAILED", "assertions": [], "actions": []},
    }
    item = to_report_case({"case_id": "TC36", "title": "审批写入"}, result)

    assert item["layers"]["api"]["status"] == "FAILED"
    assert item["verdict"] == "FAIL"



def test_db_oracle_forwards_named_database(tmp_path, monkeypatch):
    import core.ui_agent.connectors as connectors

    seen = {}

    def fake_db_row_exists(workspace, *, table, where=None, db_name=""):
        seen.update({"table": table, "where": where, "db_name": db_name})
        return {"status": "PASSED", "actual": 1}

    monkeypatch.setattr(connectors, "db_row_exists", fake_db_row_exists)
    layer = evaluate_db_layer(
        [{"kind": "db_row_exists", "table": "demand_request",
          "where": {"demand_request_code": "REQ1"}, "db": "ebuy_demand"}],
        tmp_path)
    assert layer["status"] == "PASSED", layer
    assert seen["db_name"] == "ebuy_demand"


def test_db_layer_default_database_applies_when_oracle_omits_it(tmp_path, monkeypatch):
    import core.ui_agent.connectors as connectors

    seen = []
    monkeypatch.setattr(
        connectors, "db_scalar_check",
        lambda workspace, *, table, column, expected, where="", db_name="":
            seen.append(db_name) or {"status": "PASSED", "actual": expected})
    layer = evaluate_db_layer(
        [{"kind": "db_scalar", "table": "t", "column": "c", "value": "v"}],
        tmp_path, db_name="ebuy_demand")
    assert layer["status"] == "PASSED", layer
    assert seen == ["ebuy_demand"]


# ── 编译 v2 oracle → 扁平执行计划后,api_field/api_params 仍可判定 ──────

def _flat_api_oracle(**exec_shape):
    return {
        "id": "A-1", "subject": "列表接口", "operator": "equals",
        "expected": True, "proof": "api", "source": "接口返回正确",
        "exec": exec_shape,
    }


def test_plan_api_field_keeps_field_path_after_flattening():
    case = minimal_case(oracles=[_flat_api_oracle(
        kind="api_field", method="POST", path_template="/demand/api/demand/page",
        field_path="data.total", value=1)])
    plan = build_plan_from_case(case)
    events = [event(url="https://migou.test.mioffice.cn/demand/api/demand/page",
                    body={"code": 200, "data": {"total": 1, "records": []}})]
    layer = evaluate_api_layer([o for o in plan.oracles if o.get("proof") == "api"], events)
    assert layer["status"] == "PASSED", layer
    assert layer["results"][0]["actual"] == [1]


def test_plan_api_params_keeps_expected_params_after_flattening():
    case = minimal_case(oracles=[_flat_api_oracle(
        kind="api_params", method="POST", path_template="/demand/api/demand/page",
        expected_params={"keyword": "REQ2026121100013", "pageSize": 10})])
    plan = build_plan_from_case(case)
    events = [event(url="https://migou.test.mioffice.cn/demand/api/demand/page",
                    request_body_json={"keyword": "REQ2026121100013", "pageSize": 10})]
    layer = evaluate_api_layer([o for o in plan.oracles if o.get("proof") == "api"], events)
    assert layer["status"] == "PASSED", layer
    assert layer["results"][0]["actual"] == {"keyword": "REQ2026121100013", "pageSize": 10}


def test_plan_api_params_reports_mismatch_not_needs_config():
    case = minimal_case(oracles=[_flat_api_oracle(
        kind="api_params", method="POST", path_template="/demand/api/demand/page",
        expected_params={"keyword": "REQ2026121100013"})])
    plan = build_plan_from_case(case)
    events = [event(url="https://migou.test.mioffice.cn/demand/api/demand/page",
                    request_body_json={"keyword": ""})]
    layer = evaluate_api_layer([o for o in plan.oracles if o.get("proof") == "api"], events)
    assert layer["status"] == "FAILED", layer
