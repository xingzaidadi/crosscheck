"""Phase 3 三.2:soak 模板「3 系统 × 20 用例 × 5 次」+ 逐轮隔离 / 回滚 / 残留 0。"""
from __future__ import annotations

import sqlite3

import pytest

from core.db_guard import DbWriteGuard
from core.marker import is_marker
from core.residue import scan_residue
from core.soak_template import (TPL_CASES_PER_SYSTEM, TPL_ROUNDS, TPL_SYSTEMS,
                                build_soak_matrix, run_template_soak)
from db.client import DbClient

SYSTEMS = ["cost", "demand", "risk"]
RUN_ID = "soak-20261229"


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "soak.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, "
        "role TEXT, status TEXT, marker TEXT);"
    )
    conn.commit()
    conn.close()
    url = f"sqlite:///{path.as_posix()}"
    client = DbClient(dsn_readonly=url, dsn_write=url)
    try:
        yield client
    finally:
        client.close()


def _prepare(db):
    def prepare(case, marker, round_index):
        guard = DbWriteGuard(db, allowed_tables=["orders"],
                             marker_columns={"orders": "marker"}, max_rows=5)
        guard.insert("orders", {"case_id": case["case_id"], "role": case["role"],
                                "status": "new", "marker": marker}, marker=marker)
        rows = db.query("SELECT marker FROM orders WHERE marker = :m", {"m": marker})
        if len(rows) != 1:
            raise AssertionError(f"回读失败 {case['case_id']}")
    return prepare


def _cleanup(db):
    def cleanup(case, marker):
        guard = DbWriteGuard(db, allowed_tables=["orders"],
                             marker_columns={"orders": "marker"}, max_rows=5)
        guard.delete("orders", marker=marker)
    return cleanup


def _residue(db):
    return lambda: scan_residue(db, [("orders", "marker")])


def test_template_constants_and_matrix_match_plan():
    assert (TPL_SYSTEMS, TPL_CASES_PER_SYSTEM, TPL_ROUNDS) == (3, 20, 5)
    matrix = build_soak_matrix(SYSTEMS)
    assert matrix["systems"] == SYSTEMS
    assert len(matrix["cases"]) == 60
    assert matrix["executions"] == 300
    assert len({case["case_id"] for case in matrix["cases"]}) == 60
    assert {case["level"] for case in matrix["cases"]} == {"L2", "L3"}
    assert {case["role"] for case in matrix["cases"]} == {"operator", "approver", "auditor"}
    for system in SYSTEMS:
        mine = [case for case in matrix["cases"] if case["system"] == system]
        assert len(mine) == 20


def test_matrix_requires_exactly_three_systems():
    with pytest.raises(ValueError, match="3"):
        build_soak_matrix(["only-one"])
    with pytest.raises(ValueError):
        build_soak_matrix(["a", "b", "c", "d"])


def test_template_soak_runs_5_rounds_with_independent_markers_and_zero_residue(db):
    report = run_template_soak(build_soak_matrix(SYSTEMS), run_id=RUN_ID,
                               prepare_case=_prepare(db), cleanup_case=_cleanup(db),
                               residue_check=_residue(db))
    assert report["passed"] is True
    assert report["soak_runs"] == 5
    assert report["executions"] == 300
    assert report["residue_total"] == 0
    assert report["distinct_markers"] == 300
    assert len(report["rounds"]) == 5
    for index, round_result in enumerate(report["rounds"], start=1):
        assert round_result["round_index"] == index
        assert round_result["residue_count"] == 0
        assert round_result["passed_cases"] == 60
        for case_result in round_result["cases"]:
            assert case_result["marker"].startswith(f"AUTOTEST_{RUN_ID}_r{index}_")
            assert is_marker(case_result["marker"])
    assert db.query("SELECT * FROM orders") == []


def test_failing_case_is_reported_and_leaves_no_residue(db):
    def prepare(case, marker, round_index):
        _prepare(db)(case, marker, round_index)
        if case["case_id"] == "cost-C05" and round_index == 3:
            raise RuntimeError("seed boom")

    report = run_template_soak(build_soak_matrix(SYSTEMS), run_id=RUN_ID,
                               prepare_case=prepare, cleanup_case=_cleanup(db),
                               residue_check=_residue(db))
    assert report["passed"] is False
    assert report["residue_total"] == 0
    assert len(report["failures"]) == 1
    failure = report["failures"][0]
    assert failure["round"] == 3
    assert failure["case_id"] == "cost-C05"
    assert "seed boom" in failure["error"]
    assert db.query("SELECT * FROM orders") == []


def test_leaked_residue_is_counted_and_fails_soak(db):
    def cleanup(case, marker):
        if case["case_id"] == "risk-C20":
            return
        _cleanup(db)(case, marker)

    report = run_template_soak(build_soak_matrix(SYSTEMS), run_id=RUN_ID,
                               prepare_case=_prepare(db), cleanup_case=cleanup,
                               residue_check=_residue(db))
    assert report["passed"] is False
    # 残留是累计扫描:第 k 轮结束时能看到前 k 轮漏下的 k 行 → 1+2+3+4+5
    assert report["residue_total"] == 15
    assert [round_result["residue_count"] for round_result in report["rounds"]] == [1, 2, 3, 4, 5]
    values = [item["value"] for round_result in report["rounds"]
              for item in round_result["residue"]]
    assert "AUTOTEST_soak-20261229_r1_risk-C20" in values
    assert "AUTOTEST_soak-20261229_r5_risk-C20" in values


def test_matrix_overrides_support_scaled_runs(db):
    matrix = build_soak_matrix(SYSTEMS, cases_per_system=2, rounds=2)
    assert matrix["executions"] == 12
    report = run_template_soak(matrix, run_id="small", prepare_case=_prepare(db),
                               cleanup_case=_cleanup(db), residue_check=_residue(db))
    assert report["passed"] is True
    assert report["soak_runs"] == 2
    assert report["executions"] == 12
