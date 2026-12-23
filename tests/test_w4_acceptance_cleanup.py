"""W4:验收门禁与报告对写用例清理证据的强校验。

规则:写用例只有"清理 PASSED 且残留明确为 0"才算清理干净;状态 PASSED 但
缺残留数字 / 残留无法解析 / 非 PASSED 一律算证据不足(INCONCLUSIVE);
残留 > 0 或清理 FAILED 一律算脏(FAIL)。
"""
from __future__ import annotations

from core.reporting.ui_report import _cleanup_layer
from core.run_quality import _cleanup_failed
from core.suite_acceptance import evaluate_suite_acceptance


def _summary(cases: list[dict]) -> dict:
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


def _write(case_id: str, **cleanup: object) -> dict:
    row: dict = {"case_id": case_id, "risk": "write"}
    if cleanup:
        row["cleanup"] = dict(cleanup)
    return row


# ── 验收门禁:cleanup PASSED 必须带残留 0 ─────────────────────────────


def test_cleanup_passed_requires_explicit_zero_residue():
    verdict = evaluate_suite_acceptance(_summary([_write("W-1", status="PASSED")]))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert verdict["metrics"]["cleanup_unverified"] == 1
    assert verdict["metrics"]["cleanup_passed"] == 0
    assert any("W-1" in reason and "清理证据" in reason for reason in verdict["reasons"])


def test_cleanup_passed_with_zero_residue_counts_as_passed():
    verdict = evaluate_suite_acceptance(
        _summary([_write("W-1", status="PASSED", residue=0)]))
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["cleanup_passed"] == 1
    assert verdict["metrics"]["cleanup_unverified"] == 0
    assert verdict["metrics"]["cleanup_residue"] == 0


def test_cleanup_passed_with_string_zero_residue_counts_as_passed():
    verdict = evaluate_suite_acceptance(
        _summary([_write("W-1", status="PASSED", residue="0")]))
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["cleanup_passed"] == 1


def test_cleanup_passed_with_nonzero_residue_is_dirty():
    verdict = evaluate_suite_acceptance(
        _summary([_write("W-1", status="PASSED", residue=2)]))
    assert verdict["verdict"] == "FAIL"
    assert verdict["metrics"]["cleanup_residue"] == 1
    assert verdict["metrics"]["cleanup_passed"] == 0
    assert any("残留" in reason for reason in verdict["reasons"])


def test_cleanup_passed_with_unparseable_residue_is_unverified():
    verdict = evaluate_suite_acceptance(
        _summary([_write("W-1", status="PASSED", residue="unknown")]))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert verdict["metrics"]["cleanup_unverified"] == 1
    assert verdict["metrics"]["cleanup_passed"] == 0


def test_cleanup_passed_with_bool_residue_is_unverified():
    verdict = evaluate_suite_acceptance(
        _summary([_write("W-1", status="PASSED", residue=False)]))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert verdict["metrics"]["cleanup_unverified"] == 1


def test_cleanup_status_is_case_insensitive():
    verdict = evaluate_suite_acceptance(
        _summary([_write("W-1", status="passed", residue=0)]))
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["cleanup_passed"] == 1


def test_cleanup_metrics_split_passed_unverified_residue():
    verdict = evaluate_suite_acceptance(_summary([
        _write("W-1", status="PASSED", residue=0),
        _write("W-2", status="NEEDS_CONFIG", residue=None),
        _write("W-3", status="FAILED", residue=2),
    ]))
    assert verdict["verdict"] == "FAIL"
    metrics = verdict["metrics"]
    assert metrics["write_cases"] == 3
    assert metrics["cleanup_passed"] == 1
    assert metrics["cleanup_unverified"] == 1
    assert metrics["cleanup_residue"] == 1
    reasons = " ".join(verdict["reasons"])
    assert "W-2" in reasons and "W-3" in reasons


def test_no_write_cases_cleanup_metrics_are_zero():
    verdict = evaluate_suite_acceptance(
        _summary([{"case_id": "R-1", "risk": "read_only"}]))
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["write_cases"] == 0
    assert verdict["metrics"]["cleanup_passed"] == 0
    assert verdict["metrics"]["cleanup_unverified"] == 0
    assert verdict["metrics"]["cleanup_residue"] == 0


# ── 报告层:清理层 ok 只在 PASSED 且残留 0 时为 True ──────────────────


def _layer_ok(cleanup: dict):
    layer = _cleanup_layer({"cleanup": cleanup})
    assert layer, "cleanup 非空时必须渲染清理层"
    return layer[0]["ok"]


def test_cleanup_layer_ok_only_when_passed_and_zero_residue():
    assert _layer_ok({"status": "PASSED", "residue": 0}) is True
    assert _layer_ok({"status": "PASSED", "residue": "0"}) is True
    assert _layer_ok({"status": "PASSED"}) is None
    assert _layer_ok({"status": "PASSED", "residue": 2}) is False
    assert _layer_ok({"status": "FAILED", "residue": 0}) is False
    assert _layer_ok({"status": "NEEDS_CONFIG", "residue": None}) is None


def test_cleanup_layer_absent_for_read_only_case():
    assert _cleanup_layer({"case_id": "R-1"}) == []
    assert _cleanup_layer({"cleanup": None}) == []


# ── 质量分:清理 PASSED 但仍有残留也要按清理失败归因 ──────────────────


def test_cleanup_failed_detects_passed_status_with_residue():
    assert _cleanup_failed({"cleanup": {"status": "FAILED", "residue": 0}}) is True
    assert _cleanup_failed({"cleanup": {"status": "PASSED", "residue": 3}}) is True
    assert _cleanup_failed({"cleanup": {"status": "PASSED", "residue": 0}}) is False
    assert _cleanup_failed({"cleanup": {"status": "NEEDS_CONFIG"}}) is False


# ── 契约可选清理方式(db_delete / api / max_rows)必须透传到编译产物 ──────


class _ProfileStub:
    def __init__(self, contracts):
        self._contracts = contracts

    def cleanup_contracts(self):
        return self._contracts


def test_cleanup_for_passes_through_optional_cleanup_methods():
    from core.casegen import _cleanup_for

    contract = {
        "id": "c1", "module_regex": ".", "db": "p2p",
        "allowed_tables": ["t1"], "targets": [{"table": "t1", "column": "name"}],
        "marker": "AUTOTEST-${run}-${case_id}",
        "db_delete": True, "max_rows": 10,
        "api": {"query": {"method": "POST", "path": "/q"},
                "delete": {"method": "DELETE", "path": "/d/{id}"}},
    }
    cleanup = _cleanup_for(_ProfileStub([contract]), "m", "s")
    assert cleanup["db_delete"] is True
    assert cleanup["max_rows"] == 10
    assert cleanup["api"]["delete"]["path"] == "/d/{id}"
    assert "db_delete" not in _cleanup_for(
        _ProfileStub([{**contract, "db_delete": False, "api": {}}]), "m", "s")
