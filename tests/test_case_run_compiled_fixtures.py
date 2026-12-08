"""case_run --compiled：${data.xxx} 展开与缺数据分流（离线）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import yaml

import scripts.case_run as case_run


def args_for(tmp_path, case_dir, fixtures_dir, **over):
    values = dict(
        cases=str(case_dir), only=None, url="", role="default",
        risk_policy="read_only", allow_write=False, write_scope="",
        max_steps=5, headed=False, no_persist=True, no_session_refresh=True,
        interactive_login=False, plan_only=False, confirmations=None,
        fixtures=str(fixtures_dir), source=None, session=None,
    )
    values.update(over)
    return SimpleNamespace(**values)


def write_case(case_dir: Path, payload: dict) -> None:
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / f"{payload['case_id']}.yaml").write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")


def write_fixture(fixtures_dir: Path, data_id: str, **values) -> None:
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    (fixtures_dir / f"{data_id}.json").write_text(json.dumps({
        "data_id": data_id, "status": "ready", "values": values}, ensure_ascii=False),
        encoding="utf-8")


def test_compiled_case_expands_data_refs_before_plan(tmp_path, monkeypatch):
    case_dir = tmp_path / "cases"
    fixtures_dir = tmp_path / "fixtures"
    write_fixture(fixtures_dir, "D16", url="https://x.test/detail?id=42")
    write_case(case_dir, {
        "case_id": "T-1", "title": "数据展开", "schema_version": 2,
        "steps": [{"action": "page", "target": "${data.D16.url}"},
                  {"action": "click", "target": "查询"}],
        "oracles": [{"id": "O1", "operator": "equals", "expected": True,
                     "proof": "ui", "exec": {"kind": "visibility", "value": "详情"}}],
    })
    calls = []

    def fake(request):
        calls.append(request)
        return {"status": "PASSED", "execution": {"actions": []}, "report_dir": ""}

    monkeypatch.setattr(case_run, "run_agent_test", fake)
    report_dir = tmp_path / "out"
    report_dir.mkdir()
    output = case_run._execute_compiled(
        args_for(tmp_path, case_dir, fixtures_dir), tmp_path, report_dir)
    assert calls and calls[0].url == "https://x.test/detail?id=42"
    summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == 1 and summary["data_missing"] == 0


def test_compiled_case_missing_data_skips_browser(tmp_path, monkeypatch):
    case_dir = tmp_path / "cases"
    fixtures_dir = tmp_path / "fixtures"
    write_case(case_dir, {
        "case_id": "T-2", "title": "缺数据", "schema_version": 2,
        "steps": [{"action": "page", "target": "https://x.test/d?id=${data.D99.id}"}],
        "oracles": [{"id": "O1", "operator": "equals", "expected": True,
                     "proof": "ui", "exec": {"kind": "visibility", "value": "详情"}}],
    })

    def boom(request):  # 缺数据不应启动浏览器
        raise AssertionError("DATA_MISSING 用例不应执行")

    monkeypatch.setattr(case_run, "run_agent_test", boom)
    report_dir = tmp_path / "out"
    report_dir.mkdir()
    output = case_run._execute_compiled(
        args_for(tmp_path, case_dir, fixtures_dir), tmp_path, report_dir)
    summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    assert output["status"] == "COMPLETED"
    assert summary["data_missing"] == 1
    row = summary["cases"][0]
    assert row["status"] == "DATA_MISSING" and row["failure_class"] == "data"
    assert row["data_missing"] == ["D99.id"]
