"""Regression suite runner (P0): discovery, write guards, dry-run, aggregation.

Offline only: no browser is launched. The live execution path reuses the same
``run_agent_test`` runtime already covered by tests/test_ui_agent_runtime.py.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.case_suite import (
    aggregate,
    discover_cases,
    execute,
    load_manifest,
    select_cases,
    validate_entries,
)

ROOT = Path(__file__).resolve().parent.parent
SUITE = ROOT / "cases" / "regression"


def args(**values):
    defaults = dict(
        suite=str(SUITE), groups=None, only=None,
        workspace=str(ROOT / "tests" / "fixtures" / "workspace"),
        url=None, role="default", session=None,
        risk_policy="authorized_write", allow_write=False, write_scope=None,
        run_id=None, max_steps=30, headed=False, no_session_refresh=True,
        dry_run=True,
    )
    defaults.update(values)
    return SimpleNamespace(**defaults)


# ── discovery ───────────────────────────────────────────────────────
def test_manifest_declares_read_and_write_groups():
    _, manifest = load_manifest(SUITE)
    assert manifest["suite_id"] == "regression"
    assert set(manifest["groups"]) == {"read", "write"}
    assert manifest["groups"]["write"]["write"] is True
    assert manifest["groups"]["read"]["write"] is False


def test_discover_finds_all_twelve_frozen_cases():
    entries = discover_cases(SUITE)
    assert len(entries) == 12
    by_group = {}
    for entry in entries:
        by_group.setdefault(entry.group, []).append(entry.case_id)
    assert len(by_group["read"]) == 5
    assert len(by_group["write"]) == 7
    ids = {entry.case_id for entry in entries}
    assert {"V2-SR-001", "V2-SR-053", "V2-SR-054", "V2-SR-055", "V2-SR-056"} <= ids
    assert {"W8-01", "W8-02", "W8-03", "W8-04", "W8-05", "W8-06", "W8-07"} <= ids


def test_all_frozen_cases_pass_static_v2_validation():
    assert validate_entries(discover_cases(SUITE)) == []


def test_select_by_group_and_case_id():
    entries = discover_cases(SUITE)
    assert [entry.case_id for entry in select_cases(entries, "read")] == \
        ["V2-SR-001", "V2-SR-053", "V2-SR-054", "V2-SR-055", "V2-SR-056"]
    only = select_cases(entries, "write", "W8-01,W8-05")
    assert [entry.case_id for entry in only] == ["W8-01", "W8-05"]


def test_select_unknown_group_is_an_error():
    entries = discover_cases(SUITE)
    with pytest.raises(ValueError, match="unknown suite group"):
        select_cases(entries, "read,smoke")


def test_duplicate_case_id_is_rejected(tmp_path):
    (tmp_path / "suite.yaml").write_text(
        "schema_version: 1\nsuite_id: dup\ngroups:\n  read:\n    match: ['*.yaml']\n",
        encoding="utf-8")
    case = {
        "schema_version": 2, "case_id": "DUP-1", "title": "t",
        "traceability": {}, "intent": {"under_test": "x"},
        "preconditions": [], "action": {"capability": "ui"},
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": [],
    }
    for name in ("a.yaml", "b.yaml"):
        (tmp_path / name).write_text(json.dumps(case), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate case_id"):
        discover_cases(tmp_path)


# ── write guard + dry-run ───────────────────────────────────────────
def test_write_group_requires_explicit_allow_write():
    result = execute(args(groups="write"))
    assert result["status"] == "NEEDS_INPUT"
    assert "--allow-write" in result["message"]


def test_write_group_requires_non_empty_scope(tmp_path):
    # 复制用例到一个没有 defaults.write_scope 的临时套件里,应直接拒绝。
    for name in ("W8-01.yaml",):
        (tmp_path / name).write_text(
            (SUITE / "write" / name).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "suite.yaml").write_text(
        "schema_version: 1\nsuite_id: noscope\ngroups:\n"
        "  write:\n    match: ['*.yaml']\n    write: true\n",
        encoding="utf-8")
    result = execute(args(suite=str(tmp_path), groups="write", allow_write=True,
                          write_scope=None))
    assert result["status"] == "NEEDS_INPUT"
    assert "write_scope" in result["message"]


def test_write_group_with_scope_dry_runs_seven_cases():
    result = execute(args(groups="write", allow_write=True,
                          write_scope="测试环境自动化数据"))
    assert result["status"] == "PLANNED"
    assert result["total"] == 7
    # W8-05 是只读导出（write_risk: read），其余 6 条为真实写操作。
    risks = {item["case_id"]: item["write_risk"] for item in result["cases"]}
    assert sum(1 for value in risks.values() if value) == 6
    assert risks["W8-05"] is False
    by_id = {item["case_id"]: item for item in result["cases"]}
    assert any(action["action"] == "download"
               for action in by_id["W8-05"]["actions"])
    assert by_id["W8-05"]["oracles"]


def test_read_dry_run_needs_no_write_authorization():
    result = execute(args(groups="read", risk_policy="read_only"))
    assert result["status"] == "PLANNED"
    assert result["total"] == 5
    assert all(item["write_risk"] is False for item in result["cases"])


# ── aggregation ─────────────────────────────────────────────────────
def _fake_executed(entries, statuses):
    executed = []
    for index, (entry, status) in enumerate(zip(entries, statuses), start=1):
        result = {"status": status, "run_id": f"r{index}",
                  "execution": {"status": status, "actions": [], "duration_s": 0.1},
                  "layers": {}}
        row = {"case_id": entry.case_id, "title": str(entry.case.get("title")),
               "status": status, "verdict": "PASS" if status == "PASSED" else "FAIL",
               "suite_group": entry.group, "suite_duration_s": 1.0,
               "execution": {}, "acceptance": {}}
        executed.append({"entry": entry, "result": result, "row": row})
    return executed


def test_aggregate_counts_by_group_and_overall():
    entries = discover_cases(SUITE)
    statuses = ["PASSED"] * 5 + ["PASSED"] * 6 + ["FAILED"]
    summary = aggregate(_fake_executed(entries, statuses), suite_meta={
        "suite_id": "regression", "run_id": "suite_test"})
    assert summary["status"] == "FAILED"
    assert summary["total"] == 12
    assert summary["pass"] == 11
    assert summary["fail"] == 1
    assert summary["groups"]["read"]["pass"] == 5
    assert summary["groups"]["write"]["total"] == 7
    assert summary["groups"]["write"]["fail"] == 1
    assert summary["coverage"]["total"] == 12


def test_aggregate_all_pass_reports_passed():
    entries = select_cases(discover_cases(SUITE), "read")
    summary = aggregate(_fake_executed(entries, ["PASSED"] * len(entries)),
                        suite_meta={"suite_id": "regression", "run_id": "suite_ok"})
    assert summary["status"] == "PASSED"
    assert summary["total"] == 5
