from __future__ import annotations

import json
from pathlib import Path

import yaml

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


def test_evidence_beats_unverified_imported_binding_and_draft_specs_are_not_evidence(tmp_path: Path):
    from core.readiness import spec_endpoints
    profile = {"base_url": "https://example.invalid"}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase("suite/C1-2", "A", "C1", "P1", ["submit"], ["api"], "none",
                           steps="POST /demo/api/demand/submit")]
    evidence = {"contract_endpoints": ["/demo/api/demand/submit"]}
    # 未核验的导入目标只是候选:证据命中时让位,缺口闭合
    draft_asset = {"bindings": {"C1": {"api": {"target": "specs/C1.yaml", "verified": False}}}}
    plan = plan_onboarding(cases, graph, profile, draft_asset, evidence)
    assert plan["binding_candidates"][0]["status"] == "CONTRACT"
    assert not any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in plan["gap_report"]["gaps"])
    # 没有证据时仍保留导入的候选目标
    plain = plan_onboarding(cases, graph, profile, draft_asset)
    assert (plain["binding_candidates"][0]["status"], plain["binding_candidates"][0]["target"]) == ("CANDIDATE", "specs/C1.yaml")
    # 已核验的导入资产仍压过证据
    verified = {"bindings": {"C1": {"api": {"target": "specs/C1.yaml", "verified": True}}}}
    assert plan_onboarding(cases, graph, profile, verified, evidence)["binding_candidates"][0]["status"] == "REVIEWED"
    # 草稿规格里的接口不算证据,与其余规格读取同口径
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "C1.yaml").write_text(yaml.safe_dump({"case_id": "C1", "verify_status": "draft",
                                                   "endpoints": ["/demo/api/demand/submit"]}), encoding="utf-8")
    (specs / "C2.yaml").write_text(yaml.safe_dump({"case_id": "C2", "verify_status": "human_verified",
                                                   "endpoints": ["/demo/api/demand/draft"]}), encoding="utf-8")
    assert spec_endpoints([specs]) == {"C2": {"/demo/api/demand/draft"}}


def test_spec_assertions_close_oracle_gap(tmp_path: Path):
    from core.readiness import spec_oracle_layers
    specs = tmp_path / "specs"
    specs.mkdir()
    (specs / "C1.yaml").write_text("case_id: C1\nverify_status: human_verified\n"
                                   "assertions:\n  db:\n  - table: t\n    row_count: 1\n", encoding="utf-8")
    (specs / "C2.yaml").write_text("case_id: C2\nverify_status: draft\n"
                                   "assertions:\n  db:\n  - table: t\n", encoding="utf-8")
    (specs / "C3.yaml").write_text("case_id: C3\nverify_status: human_verified\nassertions: {}\n", encoding="utf-8")
    layers = spec_oracle_layers([specs])
    assert layers == {"C1": ["db"]}
    profile = {"base_url": "https://example.invalid", "db": {"readonly": "x"}}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase("suite/C1-2", "A", "C1", "P1", ["q"], ["db"], "none"),
             CanonicalCase("suite/C2-3", "B", "C2", "P1", ["q"], ["db"], "none")]
    base = plan_onboarding(cases, graph, profile)
    assert sum(g["type"] == "ORACLE_REVIEW_REQUIRED" for g in base["gap_report"]["gaps"]) == 2
    closed = plan_onboarding(cases, graph, profile, None, {"spec_oracles": layers})
    oracle_gaps = [g for g in closed["gap_report"]["gaps"] if g["type"] == "ORACLE_REVIEW_REQUIRED"]
    assert [g["case_id"] for g in oracle_gaps] == ["suite/C2-3"]
    assert closed["oracle_plan"][0]["status"] == "SPEC"


def test_spec_preparation_closes_fixture_gap(tmp_path: Path):
    from core.readiness import spec_fixture_cases
    specs, recipes = tmp_path / "specs", tmp_path / "recipes"
    specs.mkdir()
    recipes.mkdir()
    (recipes / "flow.json").write_text('{"states": {"READY": {"steps": [{"method": "POST", "url": "/x/api/a"}]}}}',
                                       encoding="utf-8")
    (specs / "C1.yaml").write_text("case_id: C1\nverify_status: human_verified\n"
                                   "data_prep:\n- method: POST\n  url: /x/api/a\n", encoding="utf-8")
    (specs / "C2.yaml").write_text("case_id: C2\nverify_status: human_verified\nfeature: flow\n"
                                   "prepare_state: READY\n", encoding="utf-8")
    (specs / "C3.yaml").write_text("case_id: C3\nverify_status: human_verified\nfeature: flow\n"
                                   "prepare_state: MISSING\n", encoding="utf-8")
    (specs / "C4.yaml").write_text("case_id: C4\nverify_status: draft\n"
                                   "data_prep:\n- method: POST\n  url: /x/api/a\n", encoding="utf-8")
    preps = spec_fixture_cases([specs], recipes)
    assert preps == {"C1": "data_prep", "C2": "state_recipe:READY"}
    profile = {"base_url": "https://example.invalid"}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase(f"suite/C{i}-{i}", "T", f"C{i}", "P1", ["q"], ["api"], f"state {i}") for i in range(1, 5)]
    closed = plan_onboarding(cases, graph, profile, None, {"spec_fixtures": preps})
    missing = sorted(g["case_id"] for g in closed["gap_report"]["gaps"] if g["type"] == "FIXTURE_MISSING")
    assert missing == ["suite/C3-3", "suite/C4-4"]
    strategies = {f["consumers"][0]: f["preferred_strategy"] for f in closed["fixture_requirements"]}
    assert strategies["suite/C2-2"] == "spec:state_recipe:READY"
    # shared precondition: one consumer covered, one not -> only uncovered one gaps
    shared = [CanonicalCase("suite/C1-1", "T", "C1", "P1", ["q"], ["api"], "same"),
              CanonicalCase("suite/C4-4", "T", "C4", "P1", ["q"], ["api"], "same")]
    part = plan_onboarding(shared, graph, profile, None, {"spec_fixtures": preps})
    assert [g["case_id"] for g in part["gap_report"]["gaps"] if g["type"] == "FIXTURE_MISSING"] == ["suite/C4-4"]


def test_state_recipe_closes_pure_state_precondition(tmp_path: Path):
    from core.readiness import condition_recipe_states, recipe_states
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    (recipes / "flow.json").write_text('{"states": {"PENDING": {"steps": [{"url": "/x/api/a"}]}, '
                                       '"EMPTY": {"steps": []}}}', encoding="utf-8")
    states = recipe_states(recipes)
    assert states == {"pending"}
    assert condition_recipe_states("1. 单据处于 pending", states) == ["pending"]
    assert condition_recipe_states("1. 单据处于 PENDING 2. 当前用户具备撤回权限", states) == []
    assert condition_recipe_states("1. 准备 pending、closed 状态单据", states) == []
    assert condition_recipe_states("1. 单据处于 empty", states) == []
    profile = {"base_url": "https://example.invalid"}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase("suite/C1-1", "T", "C1", "P1", ["q"], ["api"], "1. 单据处于 pending"),
             CanonicalCase("suite/C2-2", "T", "C2", "P1", ["q"], ["api"], "1. 单据处于 pending 2. 两个会话")]
    plan = plan_onboarding(cases, graph, profile, None, {"recipe_states": sorted(states)})
    assert [g["case_id"] for g in plan["gap_report"]["gaps"] if g["type"] == "FIXTURE_MISSING"] == ["suite/C2-2"]
    assert plan["fixture_requirements"][0]["preferred_strategy"] == "state_recipe:pending"


def test_verified_ui_specs_close_ui_binding_and_oracle(tmp_path: Path):
    from core.readiness import spec_oracle_layers, spec_ui_entries
    specs = tmp_path / "specs"
    specs.mkdir()
    # 分层后缀 -UI 归到原用例键;入口+操作+判定齐全
    (specs / "C1.yaml").write_text(
        "case_id: C1-UI\nverify_status: human_verified\nui:\n  page_url: https://h.example/app/list#/x\n"
        "  actions:\n  - {click: 查询}\n  visibility_asserts:\n  - {label: 查询, present: true}\n", encoding="utf-8")
    # 只有入口没有操作、没有判定 -> 都不算
    (specs / "C2.yaml").write_text("case_id: C2\nverify_status: human_verified\nui:\n  page_url: https://h.example/a\n",
                                   encoding="utf-8")
    # 草稿不算
    (specs / "C3.yaml").write_text(
        "case_id: C3\nverify_status: draft\nui:\n  page_url: https://h.example/a\n  actions: [x]\n"
        "  expect_validation: [必填]\n", encoding="utf-8")
    assert spec_ui_entries([specs]) == {"C1": "/app/list#/x"}
    assert spec_oracle_layers([specs]) == {"C1": ["ui"]}
    profile = {"base_url": "https://example.invalid", "ui": {"enabled": True}}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase(f"suite/C{i}-{i}", "T", f"C{i}", "P1", ["q"], ["ui"], "none") for i in (1, 2)]
    plan = plan_onboarding(cases, graph, profile, None,
                           {"spec_ui_entries": spec_ui_entries([specs]), "spec_oracles": spec_oracle_layers([specs])})
    left = sorted((g["case_id"], g["type"]) for g in plan["gap_report"]["gaps"])
    assert left == [("suite/C2-2", "BINDING_REVIEW_REQUIRED"), ("suite/C2-2", "ORACLE_REVIEW_REQUIRED")]
    assert plan["binding_candidates"][0]["status"] == "SPEC"
    assert plan["binding_candidates"][0]["target"] == "/app/list#/x"


def test_ui_oracle_drafts_prefill_template_but_never_close(tmp_path: Path):
    from core.gap_resolutions import write_template
    from core.ui_oracle_draft import draft_ui_oracles
    drafts = draft_ui_oracles('1. 未勾选提示“请先勾选”  2. 批量按钮置灰 3. 供应商自动带出 4. 合计金额正确 5. 后台记日志')
    assert [d["key"] for d in drafts] == ["ui.expect_validation", "ui.visibility_asserts",
                                         "ui.field_asserts", "ui.value_asserts"]
    assert drafts[0]["expected"] == "请先勾选"
    assert draft_ui_oracles("后台记日志") == []
    report = {"gaps": [{"gap_id": "g1", "type": "ORACLE_REVIEW_REQUIRED", "layer": "ui", "case_id": "c",
                        "reason": "r"}]}
    path = write_template(report, tmp_path / "t.yaml", None, {"g1": drafts})
    row = yaml.safe_load(path.read_text(encoding="utf-8"))["resolutions"][0]
    assert row["status"] == "pending"
    assert row["value"]["drafted_candidates"][0]["key"] == "ui.expect_validation"


def test_schema_map_closes_db_binding_by_table_or_unique_column(tmp_path: Path):
    from core.readiness import prose_tables, schema_tables
    schema_dir = tmp_path / "schema_map"
    schema_dir.mkdir()
    (schema_dir / "svc.json").write_text(json.dumps({
        "order_head": {"columns": ["id", "version", "order_status"]},
        "order_line": {"columns": ["id", "version", "unit_price"]},
    }), encoding="utf-8")
    tables = schema_tables(schema_dir)
    assert prose_tables("写入 order_line 表", tables) == ["order_line"]
    assert prose_tables("返回 orderStatus=DONE", tables) == ["order_head"]
    # 多表共有的列不作证据
    assert prose_tables("version 加 1,id 不变", tables) == []
    profile = {"base_url": "https://example.invalid", "db": {"readonly": "x"}}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase("suite/C1-1", "T", "C1", "P1", ["q"], ["db"], "none", expected="unitPrice 落库"),
             CanonicalCase("suite/C2-2", "T", "C2", "P1", ["q"], ["db"], "none", expected="version 加 1")]
    plan = plan_onboarding(cases, graph, profile, None, {"schema_tables": tables})
    left = [g["case_id"] for g in plan["gap_report"]["gaps"] if g["type"] == "BINDING_REVIEW_REQUIRED"]
    assert left == ["suite/C2-2"]
    assert plan["binding_candidates"][0]["status"] == "SCHEMA"
    assert plan["binding_candidates"][0]["target"] == "order_line"
    # 判定缺口不受绑定证据影响
    assert sum(g["type"] == "ORACLE_REVIEW_REQUIRED" for g in plan["gap_report"]["gaps"]) == 2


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


def test_sitemap_page_structure_closes_ui_binding_by_unique_terms(tmp_path: Path):
    from core.readiness import prose_page, sitemap_page_models
    sm = tmp_path / "sitemap"
    sm.mkdir()
    (sm / "site.json").write_text(json.dumps({"root": "https://h.example", "pages": [
        {"url": "https://h.example/app#/orders", "structure": {
            "tables": [["单据编号", "供应商名称", "操作"]], "fields": [{"label": "申请日期", "control": "date"}]}},
        {"url": "https://h.example/app#/budget", "structure": {
            "tables": [["预算科目", "可用余额", "操作"]], "fields": []}},
        {"url": "https://h.example/app#/empty", "structure": {"tables": [], "fields": []}},
        # 登录态失效落到外站的页面不算
        {"url": "https://sso.example/login", "structure": {"tables": [["账号名称", "供应商名称"]]}},
    ]}), encoding="utf-8")
    models = sitemap_page_models(sm)
    assert sorted(models) == ["/app#/budget", "/app#/orders"]
    assert prose_page("列表显示单据编号和供应商名称", models) == ("/app#/orders", ["供应商名称", "单据编号"])
    # 只命中一个独有词、或只命中多页共有词,都不算
    assert prose_page("显示单据编号,点操作", models) == ("", [])
    # 两页都命中 -> 不唯一,不算
    assert prose_page("单据编号 供应商名称 预算科目 可用余额", models) == ("", [])
    profile = {"base_url": "https://example.invalid", "ui": {"enabled": True}}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase("suite/C1-1", "T", "C1", "P1", ["q"], ["ui"], "none",
                           steps="按申请日期筛选", expected="列表展示供应商名称"),
             CanonicalCase("suite/C2-2", "T", "C2", "P1", ["q"], ["ui"], "none", expected="点击操作")]
    plan = plan_onboarding(cases, graph, profile, None, {"page_models": models})
    left = [g["case_id"] for g in plan["gap_report"]["gaps"] if g["type"] == "BINDING_REVIEW_REQUIRED"]
    assert left == ["suite/C2-2"]
    assert plan["binding_candidates"][0]["status"] == "PAGE_MODEL"
    assert plan["binding_candidates"][0]["target"] == "/app#/orders"
    # 判定缺口不受页面结构影响
    assert sum(g["type"] == "ORACLE_REVIEW_REQUIRED" for g in plan["gap_report"]["gaps"]) == 2


def _record(root: Path, name: str, method: str, url: str, body, response) -> None:
    case = root / name / "cases" / "c"
    case.mkdir(parents=True)
    (case / "api_request.json").write_text(json.dumps({"method": method, "url": url, "body": body}), encoding="utf-8")
    (case / "api_response.json").write_text(json.dumps(response), encoding="utf-8")


def test_fixture_recipe_drafts_from_recorded_traffic_are_review_only(tmp_path: Path):
    from core.fixture_draft import condition_states, draft_state_recipes, load_observations
    from core.gap_resolutions import write_template
    runs = tmp_path / "runs"
    ok = lambda data: {"success": True, "data": data}  # noqa: E731
    # 建单:请求体单号为空,响应给出单号/版本 -> NEW
    _record(runs, "r1", "POST", "https://h.example/x/api/doc/create", {"code": "", "version": 1, "key": "k1"},
            ok({"code": "D000001", "version": 0, "docStatus": "NEW"}))
    # 撤回:请求体引用了建单响应里的单号(占位) -> 两步草稿
    _record(runs, "r2", "POST", "/x/api/doc/recall", {"code": "{{code}}", "version": "{{ver}}", "idempotencyKey": "z",
                                                       "password": "p"}, ok({"code": "D000001", "docStatus": "RECALLED"}))
    # 失败调用、查询调用不作证据
    _record(runs, "r3", "POST", "/x/api/doc/close", {"code": "D000001"}, {"success": False, "data": None})
    _record(runs, "r4", "GET", "/x/api/doc/detail/D000001", None, ok({"docStatus": "CLOSED"}))
    obs = load_observations(runs)
    drafts = draft_state_recipes(obs)
    assert sorted(drafts) == ["NEW", "RECALLED"]
    assert drafts["NEW"]["unknown_intermediate"] is False
    recall = drafts["RECALLED"]
    assert [s["url"] for s in recall["steps"]] == ["/x/api/doc/create", "/x/api/doc/recall"]
    assert recall["steps"][0]["capture"] == {"ref_code": "data.code", "ref_version": "data.version"}
    body = recall["steps"][1]["body"]
    assert body["code"] == "{{ref_code}}" and body["version"] == "{{ref_version}}"
    assert body["idempotencyKey"] == "{{marker}}" and body["password"] == "[redacted]"
    assert recall["unknown_intermediate"] is True and recall["unbound_vars"] == []
    # 可复现:同输入同输出
    assert fingerprint(drafts) == fingerprint(draft_state_recipes(load_observations(runs)))
    assert condition_states("1. 分别准备 RECALLED、CLOSED 单据", drafts) == ["RECALLED"]
    # 只预填模板,不闭合缺口
    report = {"gaps": [{"gap_id": "g1", "type": "FIXTURE_MISSING", "layer": "fixture", "case_id": "c", "reason": "r"}]}
    path = write_template(report, tmp_path / "t.yaml", None,
                          {"g1": [{"key": "state_recipe_draft:RECALLED", "state": "RECALLED", **recall}]})
    row = yaml.safe_load(path.read_text(encoding="utf-8"))["resolutions"][0]
    assert row["status"] == "pending" and row["value"]["strategy"] == ""
    assert row["value"]["drafted_candidates"][0]["state"] == "RECALLED"


def test_recorded_calls_are_binding_evidence(tmp_path: Path):
    from core.recorded_calls import load_recorded_calls
    profile = {"base_url": "https://example.invalid"}
    graph = build_capability_graph(profile, tmp_path)
    cases = [CanonicalCase("suite/TC01-2", "A", "TC01", "P1", ["submit"], ["api"], "none", steps="点击提交")]
    assert any(g["type"] == "BINDING_REVIEW_REQUIRED"
               for g in plan_onboarding(cases, graph, profile)["gap_report"]["gaps"])
    hit = plan_onboarding(cases, graph, profile, None,
                          {"recorded_calls": {"TC01": ["/demo/api/demand/submit/{{code}}"]}})
    assert hit["binding_candidates"][0]["status"] == "RECORDED"
    assert hit["binding_candidates"][0]["target"] == "/demo/api/demand/submit"
    assert not any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in hit["gap_report"]["gaps"])
    miss = plan_onboarding(cases, graph, profile, None, {"recorded_calls": {"TC99": ["/demo/api/x"]}})
    assert any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in miss["gap_report"]["gaps"])
    # 录制目录:每个 api_request.json 用所在目录名做用例键,多批次同键取并集、去重排序
    runs = tmp_path / "runs"
    for batch, key, url in (("b1", "TC01", "https://h.test/demo/api/demand/submit?x=1"),
                            ("b2", "TC01", "https://h.test/demo/api/demand/detail/{{code}}"),
                            ("b2", "TC01", "https://h.test/demo/api/demand/detail/{{code}}"),
                            ("b1", "TC02", "https://h.test/demo/api/other/list")):
        d = runs / batch / "cases" / key
        d.mkdir(parents=True, exist_ok=True)
        (d / "api_request.json").write_text(json.dumps({"method": "post", "url": url}), encoding="utf-8")
    (runs / "b1" / "cases" / "TC03").mkdir(parents=True)
    (runs / "b1" / "cases" / "TC03" / "api_request.json").write_text("not json", encoding="utf-8")
    assert load_recorded_calls(runs) == {
        "TC01": [{"method": "POST", "path": "/demo/api/demand/detail/{{code}}"},
                 {"method": "POST", "path": "/demo/api/demand/submit"}],
        "TC02": [{"method": "POST", "path": "/demo/api/other/list"}]}
    assert load_recorded_calls(tmp_path / "missing") == {}
