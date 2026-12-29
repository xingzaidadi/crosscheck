"""阶段 B:写用例清理契约、残留核对、报告与验收门禁。

写用例没有可核实的清理 = 不收尾:编译期拒绝缺 cleanup 声明的用例,
运行后按 marker 反查残留,残留 > 0 判 FAIL,查不出数只能算证据不足。
"""
from __future__ import annotations

import json
from pathlib import Path

import core.ui_agent.connectors as connectors
from core.case_contract import validate_contract
from core.case_execution import to_report_case
from core.case_v2 import validate_v2
from core.suite_acceptance import evaluate_suite_acceptance
from core.write_cleanup import (
    append_registry,
    check_residue,
    cleanup_contract_errors,
    count_targets,
    evaluate_residue,
    marker_for,
)
from scripts.render_ui_report import render_summary


def write_case(**cleanup_overrides) -> dict:
    cleanup = {
        "allowed_tables": ["order_main"],
        "targets": [{"table": "order_main", "column": "remark"}],
        "marker": "AUTOTEST_${run}",
    }
    cleanup.update(cleanup_overrides)
    return {"case_id": "W-1", "risk": "write", "cleanup": cleanup}


class FakeClient:
    def __init__(self, mapping: dict[str, int] | None = None, error: str = ""):
        self.mapping = mapping or {}
        self.error = error
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def query(self, sql: str, params: dict | None = None):
        self.calls.append((sql, dict(params or {})))
        if self.error:
            raise RuntimeError(self.error)
        for table, value in self.mapping.items():
            if f"FROM {table} " in sql:
                return [{"value": value}]
        return [{"value": 0}]

    def close(self) -> None:
        self.closed = True


# ── 契约校验 ────────────────────────────────────────────────────────


def test_write_case_without_cleanup_is_rejected():
    errors = cleanup_contract_errors({"case_id": "W-1", "risk": "write"})
    assert any("cleanup" in error for error in errors)


def test_cleanup_must_declare_tables_targets_and_run_marker():
    assert cleanup_contract_errors(write_case()) == []
    missing_allowed = write_case(allowed_tables=[])
    assert any("allowed_tables" in error for error in cleanup_contract_errors(missing_allowed))
    assert any("targets" in error
               for error in cleanup_contract_errors(write_case(targets=[])))
    no_placeholder = write_case(marker="AUTOTEST_FIXED")
    assert any("${run}" in error for error in cleanup_contract_errors(no_placeholder))


def test_target_table_must_stay_inside_allowlist():
    case = write_case(targets=[{"table": "users", "column": "remark"}])
    errors = cleanup_contract_errors(case)
    assert any("不在 allowed_tables" in error for error in errors)


def test_read_only_case_needs_no_cleanup():
    assert cleanup_contract_errors({"case_id": "R-1", "risk": "read_only"}) == []


def test_validate_v2_rejects_write_case_without_cleanup():
    base = {
        "schema_version": 2, "case_id": "W-1", "title": "写用例",
        "traceability": {}, "intent": {"under_test": "保存说明"},
        "preconditions": [], "action": {"capability": "ui_run"},
        "oracles": [], "steps": [{"action": "page", "target": "https://x.test"}],
        "risk": "write",
    }
    assert any("cleanup" in error for error in validate_v2(base))
    assert validate_v2({**base, "cleanup": write_case()["cleanup"]}) == []


def test_validate_contract_rejects_write_case_without_cleanup():
    spec = {
        "schema_version": 2, "case_id": "W-1", "title": "写用例",
        "intent": {}, "steps": [{"action": "page", "target": "https://x.test"}],
        "oracles": [], "issues": [], "risk": "write",
        "source": {"steps": "", "expected": ""},
    }
    assert any("cleanup" in error for error in validate_contract(spec))
    assert validate_contract({**spec, "cleanup": write_case()["cleanup"]}) == []


# ── marker 与残留计数 ───────────────────────────────────────────────


def test_marker_substitutes_run_and_case_id():
    case = write_case(marker="AUTOTEST_${run}_${case_id}")
    assert marker_for(case, "run-123") == "AUTOTEST_run-123_W-1"


def test_count_targets_queries_each_table_with_escaped_marker():
    client = FakeClient({"order_main": 0})
    rows = count_targets(client, write_case()["cleanup"]["targets"], "VTA-run_%")
    assert rows == [{"table": "order_main", "column": "remark", "count": 0}]
    sql, params = client.calls[0]
    assert "LIKE :marker ESCAPE '!'" in sql and "{table}" not in sql
    # % 与 _ 属于 LIKE 通配符,必须转义,否则一条运行会误匹配别的运行。
    assert params["marker"] == "%VTA-run!_!%%"


def test_count_targets_records_query_failures_instead_of_swallowing():
    rows = count_targets(FakeClient(error="boom"), [{"table": "order_main",
                                                     "column": "remark"}], "M")
    assert rows[0]["count"] is None
    assert "boom" in rows[0]["error"]


def test_evaluate_residue_three_states():
    clean = evaluate_residue([{"table": "t", "column": "c", "count": 0}])
    assert clean["status"] == "PASSED" and clean["residue"] == 0
    dirty = evaluate_residue([{"table": "t", "column": "c", "count": 2},
                              {"table": "t", "column": "d", "count": 1}])
    assert dirty["status"] == "FAILED" and dirty["residue"] == 3
    unknown = evaluate_residue([{"table": "t", "column": "c", "count": None,
                                 "error": "conn"}])
    assert unknown["status"] == "NEEDS_CONFIG"


def test_check_residue_passes_and_closes_client(monkeypatch, tmp_path: Path):
    client = FakeClient({"order_main": 0})
    monkeypatch.setattr(connectors, "db_connector", lambda ws, db_name="": client)
    result = check_residue(tmp_path, write_case(), "run-1")
    assert result["status"] == "PASSED"
    assert result["marker"] == "AUTOTEST_run-1"
    assert result["targets"][0]["count"] == 0
    assert client.closed is True


def test_check_residue_fails_when_rows_remain(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(connectors, "db_connector",
                        lambda ws, db_name="": FakeClient({"order_main": 4}))
    result = check_residue(tmp_path, write_case(), "run-1")
    assert result["status"] == "FAILED" and result["residue"] == 4
    assert "残留" in result["message"]


def test_check_residue_without_db_connection_is_needs_config(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(connectors, "db_connector", lambda ws, db_name="": None)
    result = check_residue(tmp_path, write_case(), "run-1")
    assert result["status"] == "NEEDS_CONFIG"
    assert result["residue"] is None


# ── registry 往返 ──────────────────────────────────────────────────


def test_append_registry_is_append_only_list(tmp_path: Path):
    entry = {"case_id": "W-1", "status": "PASSED", "residue": 0}
    append_registry(tmp_path, dict(entry))
    append_registry(tmp_path, {**entry, "case_id": "W-2"})
    records = json.loads((tmp_path / "cleanup_registry.json").read_text(encoding="utf-8"))
    assert isinstance(records, list) and len(records) == 2
    assert [row["case_id"] for row in records] == ["W-1", "W-2"]


def test_append_registry_recovers_from_corrupt_file(tmp_path: Path):
    (tmp_path / "cleanup_registry.json").write_text("{not json", encoding="utf-8")
    append_registry(tmp_path, {"case_id": "W-1"})
    records = json.loads((tmp_path / "cleanup_registry.json").read_text(encoding="utf-8"))
    assert records == [{"case_id": "W-1"}]


# ── 报告行与 HTML ──────────────────────────────────────────────────


def test_report_case_carries_cleanup():
    case = {"schema_version": 2, "case_id": "W-1", "title": "写用例", "risk": "write",
            "source": {"steps": "", "expected": ""}, "oracles": [], "steps": [],
            "cleanup": write_case()["cleanup"]}
    result = {"status": "PASSED",
              "execution": {"status": "PASSED", "assertions": []},
              "cleanup": {"case_id": "W-1", "status": "PASSED", "residue": 0,
                          "marker": "VTA-run-1",
                          "targets": [{"table": "order_main", "column": "remark",
                                       "count": 0}],
                          "before_targets": [{"table": "order_main", "column": "remark",
                                              "count": 0}]}}
    row = to_report_case(case, result)
    assert row["cleanup"]["status"] == "PASSED"
    plain = to_report_case({**case, "risk": "read_only"}, {"status": "PASSED",
                                                           "execution": {}})
    assert plain["cleanup"] is None


def test_ui_report_renders_cleanup_layer(tmp_path: Path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "cleanup-test",
        "cases": [{
            "case_id": "W-1", "title": "保存处理说明", "verdict": "FAIL",
            "risk": "write",
            "execution": {"technical_verdict": "FAIL", "actions_replayed": []},
            "acceptance": {"verdict": "FAIL", "coverage": 1.0, "results": [],
                           "unresolved": []},
            "cleanup": {"status": "FAILED", "residue": 2, "marker": "VTA-run-1",
                        "message": "清理后仍有 2 行残留",
                        "targets": [{"table": "order_main", "column": "remark",
                                     "count": 2}],
                        "before_targets": [{"table": "order_main", "column": "remark",
                                            "count": 0}]},
            "evidence": {},
        }],
    }, ensure_ascii=False), encoding="utf-8")

    report = render_summary(run_dir).read_text(encoding="utf-8")

    assert "写操作清理" in report and "VTA-run-1" in report
    assert "清理后仍有 2 行残留" in report and "order_main" in report


# ── 验收门禁 ───────────────────────────────────────────────────────


def suite_summary(cases: list[dict]) -> dict:
    total = len(cases)
    return {
        "status": "PASSED", "total": total, "pass": total, "fail": 0,
        "needs_input": 0, "skip": 0,
        "coverage": {"strict_oracles": 4, "weak_oracles": 0, "strict_ratio": 1.0,
                     "expectations": {"total": 4, "judgeable": 4, "unresolved": 0,
                                      "coverage": 1.0}},
        "run_quality": {"score": 97.0, "grade": "A",
                        "facts": {"cross_layer_requested": 0, "executed_layers": 0}},
        "results": [{"case_id": row["case_id"], "status": "PASSED"} for row in cases],
        "cases": cases,
    }


def test_clean_write_case_is_accepted():
    verdict = evaluate_suite_acceptance(suite_summary([
        {"case_id": "W-1", "risk": "write",
         "cleanup": {"status": "PASSED", "residue": 0}}]))
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["write_cases"] == 1
    assert verdict["metrics"]["cleanup_residue"] == 0


def test_residue_left_behind_rejects_run():
    verdict = evaluate_suite_acceptance(suite_summary([
        {"case_id": "W-1", "risk": "write",
         "cleanup": {"status": "FAILED", "residue": 3}}]))
    assert verdict["verdict"] == "FAIL"
    assert any("残留" in reason for reason in verdict["reasons"])
    assert verdict["metrics"]["cleanup_residue"] == 1


def test_write_case_without_cleanup_evidence_is_inconclusive():
    verdict = evaluate_suite_acceptance(suite_summary([
        {"case_id": "W-1", "risk": "write"},
        {"case_id": "W-2", "risk": "write",
         "cleanup": {"status": "NEEDS_CONFIG", "residue": None}}]))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert any("清理证据" in reason for reason in verdict["reasons"])
    assert verdict["metrics"]["cleanup_unverified"] == 2


def test_read_only_cases_are_not_affected_by_cleanup_gate():
    verdict = evaluate_suite_acceptance(suite_summary([
        {"case_id": "R-1", "risk": "read_only"}]))
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["write_cases"] == 0
