"""Data fixtures: ``${data.xxx}`` resolution, state overlay, DATA_MISSING routing."""
from __future__ import annotations

import json
from pathlib import Path

from core.case_execution import build_plan_from_case
from core.data_fixtures import (
    apply_overrides,
    case_data_refs,
    env_overrides,
    load_fixtures,
    materialize_case,
    render,
    resolve_ref,
    resolve_text,
)
from scripts.case_suite import SuiteCase, run_case


def write_fixture(root: Path, data_id: str, **values) -> None:
    payload = {"data_id": data_id, "description": "test fixture", "write": True,
               "one_time": True, "provider": "ui", "status": "ready",
               "values": values, "prepare": [], "cleanup": []}
    (root / f"{data_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_load_fixtures_and_state_overlay(tmp_path):
    write_fixture(tmp_path, "D10", record_id="R-1")
    loaded = load_fixtures(tmp_path)
    assert loaded["D10"]["values"]["record_id"] == "R-1"
    state = tmp_path / "state"
    state.mkdir()
    (state / "D10.json").write_text(json.dumps(
        {"data_id": "D10", "status": "provisioned",
         "values": {"record_id": "R-2"}}, ensure_ascii=False), encoding="utf-8")
    loaded = load_fixtures(tmp_path)
    assert loaded["D10"]["status"] == "provisioned"
    assert loaded["D10"]["values"]["record_id"] == "R-2"


def test_resolve_ref_missing_fixture_and_field():
    fixtures = {"D10": {"data_id": "D10", "status": "ready",
                        "values": {"record_id": "R-1"}}}
    assert resolve_ref("D10.record_id", fixtures)[0] == "R-1"
    # 支持直接读取 fixture 顶层字段
    assert resolve_ref("D10.status", fixtures)[0] == "ready"
    value, missing = resolve_ref("D99.record_id", fixtures)
    assert value is None and missing == "D99.record_id"
    value, missing = resolve_ref("D10.nope", fixtures)
    assert value is None and missing == "D10.nope"


def test_resolve_text_and_render_mixed_template():
    fixtures = {"D16": {"data_id": "D16", "values": {"record_id": "42"}},
                "D10": {"data_id": "D10", "values": {"org": "集团采购部"}}}
    text = "https://x.test/detail?id=${data.D16.record_id}&org=${data.D10.org}"
    resolution = resolve_text(text, fixtures)
    assert resolution.ok
    assert render(text, fixtures, resolution) == \
        "https://x.test/detail?id=42&org=集团采购部"
    partial = resolve_text("a=${data.D16.record_id}&b=${data.D99.x}", fixtures)
    assert not partial.ok and partial.missing == ["D99.x"]
    # 缺失引用不替换，保留原文，便于报告里直接看到缺口
    assert render("b=${data.D99.x}", fixtures, partial) == "b=${data.D99.x}"


def test_materialize_case_replaces_steps_and_oracles():
    case = {
        "case_id": "T-1", "title": "t", "schema_version": 2,
        "steps": [{"action": "page", "target": "https://x.test/d?id=${data.D16.record_id}"},
                  {"action": "fill", "target": "名称", "value": "${data.D10.org}"}],
        "oracles": [{"id": "O1", "operator": "equals", "expected": "${data.D10.org}",
                     "proof": "ui", "exec": {"kind": "visibility",
                                             "value": "${data.D10.org}"}}],
    }
    fixtures = {"D16": {"data_id": "D16", "values": {"record_id": "42"}},
                "D10": {"data_id": "D10", "values": {"org": "集团采购部"}}}
    expanded, resolution = materialize_case(case, fixtures)
    assert resolution.ok
    assert expanded["steps"][0]["target"] == "https://x.test/d?id=42"
    assert expanded["steps"][1]["value"] == "集团采购部"
    assert expanded["oracles"][0]["exec"]["value"] == "集团采购部"
    # 原用例不被修改
    assert case["steps"][0]["target"].endswith("${data.D16.record_id}")


def test_materialize_case_records_missing_without_raising():
    case = {"case_id": "T-2", "steps": [
        {"action": "page", "target": "https://x.test/d?id=${data.D99.order}"}]}
    expanded, resolution = materialize_case(case, {})
    assert not resolution.ok and resolution.missing == ["D99.order"]
    assert expanded["x_data"]["missing"] == ["D99.order"]
    assert "${data.D99.order}" in expanded["steps"][0]["target"]


def test_case_data_refs_collects_compile_and_inline_refs():
    case = {"steps": [{"action": "fill", "value": "${data.D10.org}"}],
            "oracles": [], "x_compile": {"data_refs": ["D01", "F01"]}}
    refs = case_data_refs(case)
    assert refs == ["D01", "D10", "F01"]


def test_env_overrides_are_scoped_and_case_insensitive(monkeypatch):
    monkeypatch.setenv("VTA_DATA__d10__RECORD_ID", "R-9")
    monkeypatch.setenv("VTA_DATA__D16__org", "财务部")
    overrides = env_overrides()
    assert overrides["D10"]["record_id"] == "R-9"
    assert overrides["D16"]["org"] == "财务部"
    fixtures = apply_overrides({"D10": {"data_id": "D10", "values": {}}}, overrides)
    assert fixtures["D10"]["record_id"] == "R-9"


def test_ready_fixture_flows_into_plan_actions(tmp_path):
    write_fixture(tmp_path, "D10", org="集团采购部")
    fixtures = load_fixtures(tmp_path)
    case = {"case_id": "T-3", "title": "t", "schema_version": 2,
            "steps": [{"action": "page", "target": "https://x.test/p"},
                      {"action": "fill", "target": "组织", "value": "${data.D10.org}"}]}
    expanded, resolution = materialize_case(case, fixtures)
    assert resolution.ok
    plan = build_plan_from_case(expanded)
    # page 步骤由 plan.url 承载，不进 actions
    assert plan.url == "https://x.test/p"
    assert plan.actions[0]["value"] == "集团采购部"


def test_suite_run_case_marks_data_missing_without_browser(tmp_path):
    entry = SuiteCase(case={"case_id": "T-4", "title": "缺数据用例",
                            "steps": [{"action": "page",
                                       "target": "https://x.test/d?id=${data.D99.id}"}]},
                      group="read", path="mem")
    settings = {"workspace": str(tmp_path), "url": "https://x.test",
                "role": "default", "session": "", "risk_policy": "read_only",
                "allow_write": False, "write_scope": "", "max_steps": 10,
                "headed": False, "no_session_refresh": True,
                "report_dir": str(tmp_path), "fixtures": {}}
    executed = run_case(entry, settings, "run-1")
    row = executed["row"]
    assert row["status"] == "DATA_MISSING"
    assert row["failure_class"] == "data"
    assert row["data_missing"] == ["D99.id"]
    assert executed["result"]["status"] == "DATA_MISSING"
