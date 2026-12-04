"""框架能力扩展的三组回归:
  1. 录制证据带方法,主接口按"正文点名 > 写方法 > 路径排序"选;
  2. 造数草稿识别嵌套状态字段,并把"只在查询里见过、没有写调用"的状态标成待触发;
  3. db 判定草稿:库表结构 + 录制响应字段 -> 行存在性候选(只起草,不闭合)。
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from core.framework import CanonicalCase, build_capability_graph, plan_onboarding


def _record(root: Path, batch: str, key: str, method: str, url: str, body, response) -> None:
    d = root / batch / "cases" / key
    d.mkdir(parents=True, exist_ok=True)
    (d / "api_request.json").write_text(json.dumps({"method": method, "url": url, "body": body}), encoding="utf-8")
    (d / "api_response.json").write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")


def _ok(data):
    return {"success": True, "data": data}


# ---- 1. 录制证据:主接口选择 ----

def test_recorded_primary_call_prefers_case_text_then_write_calls(tmp_path: Path):
    profile = {"base_url": "https://example.invalid"}
    graph = build_capability_graph(profile, tmp_path)
    mentioned = CanonicalCase("suite/TC01-2", "A", "TC01", "P1", ["query"], ["api"], "none",
                              steps="查看 /demo/api/items/detail 后提交")
    plan = plan_onboarding([mentioned], graph, profile, None, {"recorded_requests": {"TC01": [
        {"method": "GET", "path": "/demo/api/items/list"},
        {"method": "GET", "path": "/demo/api/items/detail/{{id}}"},
        {"method": "GET", "path": "/demo/api/other/list"}]}})
    assert plan["binding_candidates"][0]["status"] == "RECORDED"
    # 正文点名的接口优先于排序
    assert plan["binding_candidates"][0]["target"] == "/demo/api/items/detail"

    submit = CanonicalCase("suite/TC02-3", "B", "TC02", "P1", ["submit"], ["api"], "none", steps="填写并提交表单")
    plan2 = plan_onboarding([submit], graph, profile, None, {"recorded_requests": {"TC02": [
        {"method": "GET", "path": "/demo/api/form/load"},
        {"method": "POST", "path": "/demo/api/form/save"},
        {"method": "GET", "path": "/demo/api/form/meta"}]}})
    # 正文无线索时,写调用优先于读调用
    assert plan2["binding_candidates"][0]["target"] == "/demo/api/form/save"

    # 旧证据键(只有 path)仍兼容
    legacy = plan_onboarding([submit], graph, profile, None,
                             {"recorded_calls": {"TC02": ["/demo/api/form/z", "/demo/api/form/a"]}})
    assert legacy["binding_candidates"][0]["status"] == "RECORDED"
    assert legacy["binding_candidates"][0]["target"] == "/demo/api/form/a"


def test_recorded_reader_emits_methods_for_primary_choice(tmp_path: Path):
    from core.onboard_plugins import _recorded_calls
    ws = tmp_path / "ws"
    _record(ws / "runs", "b1", "TC01", "post", "https://h.test/demo/api/form/save", {}, {"success": True})
    got = _recorded_calls({"workspace": ws})
    assert got == {
        "recorded_calls": {"TC01": ["/demo/api/form/save"]},
        "recorded_requests": {"TC01": [{"method": "POST", "path": "/demo/api/form/save"}]}}
    assert _recorded_calls({"workspace": tmp_path / "missing"}) == {}


# ---- 2. 造数草稿:嵌套状态 + 仅观测状态 ----

def test_fixture_drafts_see_nested_states_and_mark_observed_only_states(tmp_path: Path):
    from core.fixture_draft import draft_state_recipes, load_observations, observed_states
    runs = tmp_path / "runs"
    _record(runs, "b1", "TC01", "POST", "/x/api/doc/create", {"code": ""},
            _ok({"code": "D1", "record": {"requestStatus": "SUBMITTED"},
                 "rows": [{"handleStatus": "ROW_STATE"}]}))
    _record(runs, "b1", "TC02", "GET", "/x/api/doc/detail/D1", None,
            _ok({"record": {"requestStatus": "TO_ACCEPT"}, "items": [{"handleStatus": "TO_ACCEPT"}]}))
    obs = load_observations(runs)
    drafts = draft_state_recipes(obs)
    assert "SUBMITTED" in drafts          # 嵌套写响应里的状态也算产出
    assert "TO_ACCEPT" not in drafts      # 查询响应里看到的状态不能当配方
    assert "ROW_STATE" not in drafts      # 列表行里的状态只是"见过",不算本调用产出
    observed = observed_states(obs)
    assert observed["TO_ACCEPT"] == ["b1/cases/TC02"]
    assert "ROW_STATE" in observed and "SUBMITTED" in observed
    # 确定性
    assert observed == observed_states(load_observations(runs))


def test_observed_only_state_is_drafted_as_needs_trigger(tmp_path: Path):
    from core.gap_resolutions import write_template
    from core.onboard_plugins import draft_gaps, drafter_inputs
    ws = tmp_path / "ws"
    runs = ws / "runs"
    _record(runs, "b1", "TC09", "POST", "/demo/api/demand/draft", {"code": ""},
            _ok({"code": "D1", "requestStatus": "DRAFT"}))
    _record(runs, "b2", "TC09", "GET", "/demo/api/demand/detail/D1", None,
            _ok({"requestStatus": "TO_ACCEPT"}))
    profile = {"base_url": "https://example.invalid"}
    graph = build_capability_graph(profile, ws)
    cases = [CanonicalCase("suite/TC09-10", "A", "TC09", "P1", ["api"], ["api"],
                           "1. 准备 DRAFT 与 TO_ACCEPT 单据")]
    plan = plan_onboarding(cases, graph, profile)
    gap = next(g for g in plan["gap_report"]["gaps"] if g["type"] == "FIXTURE_MISSING")
    ctx = {"workspace": ws, "contracts": None, "spec_dirs": []}
    inputs, errors = drafter_inputs(ctx)
    assert not errors
    drafts, artifacts, report = draft_gaps(ctx, inputs, plan["gap_report"]["gaps"], cases)
    assert not [row for row in report if "error" in row]
    items = drafts[gap["gap_id"]]
    observed = next(c for c in items if c["state"] == "TO_ACCEPT")
    # 只在查询里见过、没有写调用:标待触发,不给瞎编的步骤
    assert observed["requires_trigger"] is True
    assert observed["steps"] == []
    assert observed["observed_from"] == ["b2/cases/TC09"]
    assert observed["unknown_intermediate"] is True
    recipe = next(c for c in items if c["state"] == "DRAFT")
    assert recipe["steps"][0]["url"] == "/demo/api/demand/draft"
    # 缺口不闭合,模板行仍 pending
    path = write_template(plan["gap_report"], tmp_path / "t.yaml", None, drafts)
    rows = {r["gap_id"]: r for r in yaml.safe_load(path.read_text(encoding="utf-8"))["resolutions"]}
    row = rows[gap["gap_id"]]
    assert row["status"] == "pending" and row["value"]["strategy"] == ""
    assert {c["state"] for c in row["value"]["drafted_candidates"]} == {"DRAFT", "TO_ACCEPT"}
    assert artifacts["fixture_recipe"]["schema_version"] == 1


def test_fixture_drafts_report_state_trigger_evidence(tmp_path: Path):
    """每个前置状态给出可复核的证据分级:有配方 / 仅观测(附观测接口+候选写接口) / 录制未覆盖。"""
    from core.onboard_plugins import draft_gaps, drafter_inputs
    ws = tmp_path / "ws"
    runs = ws / "runs"
    _record(runs, "b1", "TC10", "POST", "/demo/api/demand/draft", {"code": ""},
            _ok({"code": "D1", "requestStatus": "DRAFT"}))
    _record(runs, "b2", "TC10", "GET", "/demo/api/demand/detail/D1", None,
            _ok({"requestStatus": "TO_ACCEPT"}))
    profile = {"base_url": "https://example.invalid"}
    cases = [CanonicalCase("suite/TC10-11", "A", "TC10", "P1", ["api"], ["api"],
                           "1. 准备 TO_ACCEPT 与 FINISHED 单据")]
    plan = plan_onboarding(cases, build_capability_graph(profile, ws), profile)
    gap = next(g for g in plan["gap_report"]["gaps"] if g["type"] == "FIXTURE_MISSING")
    ctx = {"workspace": ws, "contracts": None, "spec_dirs": []}
    inputs, errors = drafter_inputs(ctx)
    assert not errors
    drafts, artifacts, report = draft_gaps(ctx, inputs, plan["gap_report"]["gaps"], cases)
    assert not [row for row in report if "error" in row]
    evidence = artifacts["fixture_recipe"]["state_evidence"][gap["gap_id"]]
    # 有观测:列出见过的调用,并给出录制里前缀相近的写接口作候选触发器(不保证有效)
    seen = evidence["TO_ACCEPT"]
    assert seen["recipe"] is False and seen["observed"] is True
    assert seen["observed_at"] == [{"source": "b2/cases/TC10", "method": "GET",
                                    "path": "/demo/api/demand/detail/D1"}]
    assert [{"method": c["method"], "path": c["path"]} for c in seen["case_writes"]] == [
        {"method": "POST", "path": "/demo/api/demand/draft"}]
    assert seen["candidate_triggers"][0]["path"] == "/demo/api/demand/draft"
    assert seen["candidate_triggers"][0]["shared_segments"] == 3
    # 录制里从未出现:只报缺证据,不编本草稿
    missing = evidence["FINISHED"]
    assert missing["recipe"] is False and missing["observed"] is False
    assert missing["observed_at"] == [] and missing["candidate_triggers"] == []
    assert missing["needs_review"]
    assert [c["state"] for c in drafts[gap["gap_id"]]] == ["TO_ACCEPT"]


# ---- 3. db 判定草稿 ----

def _db_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    schema_dir = ws / "knowledge_base" / "schema_map"
    schema_dir.mkdir(parents=True)
    (schema_dir / "site.json").write_text(json.dumps({"demand_request": {
        "columns": ["id", "demand_request_code", "version", "request_title", "status"],
        "enums": {}}}, ensure_ascii=False), encoding="utf-8")
    _record(ws / "runs", "b1", "TC07", "POST", "/demo/api/demand/save", {"code": ""},
            _ok({"demandRequestCode": "DR001", "version": "3", "requestTitle": "补货",
                 "password": "p", "unrelatedKey": "x"}))
    _record(ws / "runs", "b1", "TC08", "GET", "/demo/api/demand/detail", None,
            _ok({"demandRequestCode": "DR002"}))
    return ws


def test_db_oracle_drafts_from_schema_and_recorded_fields(tmp_path: Path):
    from core.db_oracle_draft import build_inputs, draft_db_oracles
    ws = _db_workspace(tmp_path)
    material = build_inputs(ws)
    assert material["schema"] == {"demand_request":
                                  ["demand_request_code", "id", "request_title", "status", "version"]}
    fields = material["observed"]["TC07"]["fields"]
    assert fields == {"demand_request_code": "DR001", "request_title": "补货", "version": "3"}
    assert material["observed"]["TC07"]["sources"] == ["b1/cases/TC07"]
    # 敏感键、对不上列的键都不进素材
    assert "password" not in json.dumps(material["observed"], ensure_ascii=False)
    assert "unrelated_key" not in fields

    cases = [CanonicalCase("suite/TC07-8", "A", "TC07", "P1", ["db"], ["db"], "none",
                           steps="保存需求", expected="数据库 demand_request 表新增一行,status 为 DRAFT")]
    gaps = [{"gap_id": "g1", "type": "ORACLE_REVIEW_REQUIRED", "layer": "db",
             "case_id": "suite/TC07-8", "reason": "r"}]
    drafts = draft_db_oracles(gaps, cases, material)
    candidate = drafts["g1"][0]
    assert candidate["strategy"] == "db_row" and candidate["table"] == "demand_request"
    assert candidate["operator"] == "row_exists"
    assert candidate["where"] == "demand_request_code = 'DR001'"
    assert candidate["fields"] == fields
    assert candidate["observed_from"] == ["b1/cases/TC07"]
    assert candidate["needs_review"] == []
    # 文本没点名表 -> 不产草稿
    unnamed = [CanonicalCase("suite/TC08-9", "B", "TC08", "P1", ["db"], ["db"], "none", steps="查看需求")]
    assert draft_db_oracles(gaps[:1], unnamed, material) == {}
    # 只处理 db 层的判定缺口
    other = [dict(gaps[0], layer="api")]
    assert draft_db_oracles(other, cases, material) == {}
    # 确定性
    assert drafts == draft_db_oracles(gaps, cases, build_inputs(ws))


def test_db_oracle_drafter_is_registered_and_review_only(tmp_path: Path):
    from core.gap_resolutions import write_template
    from core.onboard_plugins import draft_gaps, drafter_inputs
    ws = _db_workspace(tmp_path)
    profile = {"capabilities": [{"id": "generic-db", "layers": ["db"]}]}
    graph = build_capability_graph(profile, ws)
    cases = [CanonicalCase("suite/TC07-8", "A", "TC07", "P1", ["db"], ["db"], "none",
                           steps="保存需求", expected="数据库 demand_request 表新增一行")]
    plan = plan_onboarding(cases, graph, profile)
    gap = next(g for g in plan["gap_report"]["gaps"]
               if g["type"] == "ORACLE_REVIEW_REQUIRED" and g["layer"] == "db")
    ctx = {"workspace": ws, "contracts": None, "spec_dirs": []}
    inputs, errors = drafter_inputs(ctx)
    assert not errors and inputs["db_oracle"]
    drafts, artifacts, report = draft_gaps(ctx, inputs, plan["gap_report"]["gaps"], cases)
    assert not [row for row in report if "error" in row]
    assert drafts[gap["gap_id"]][0]["table"] == "demand_request"
    assert artifacts["db_oracle"]["status"] == "DRAFT_REQUIRES_REVIEW"
    # 判定状态不变,模板行仍 pending
    assert plan["oracle_plan"][0]["status"] == "REVIEW_REQUIRED"
    path = write_template(plan["gap_report"], tmp_path / "t.yaml", None, drafts)
    rows = {r["gap_id"]: r for r in yaml.safe_load(path.read_text(encoding="utf-8"))["resolutions"]}
    row = rows[gap["gap_id"]]
    assert row["status"] == "pending" and row["value"]["operator"] == ""
    assert row["value"]["drafted_candidates"][0]["strategy"] == "db_row"
