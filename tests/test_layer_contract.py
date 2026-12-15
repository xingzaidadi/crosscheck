"""阶段 C:layer_contract —— 用例声明的执行层必须真的执行。

过去 requested 层只从"实际出现的 layers"统计,声明了 DB 却没跑时,
requested==executed 会自证清白。这层把声明(oracle.proof / required_layers)
和实际执行对账:声明 DB 未执行 → INCONCLUSIVE;执行了但结论不一致 → FAIL。
"""
from __future__ import annotations

from core.case_execution import to_report_case
from core.run_quality import score_run
from core.suite_acceptance import evaluate_suite_acceptance


def _case(case_id="TC01", *, status="PASSED", verdict="PASS", required=None, layers=None):
    return {
        "case_id": case_id,
        "status": status,
        "verdict": verdict,
        "strict_oracles": 1,
        "weak_oracles": 0,
        "required_layers": required if required is not None else ["ui"],
        "acceptance": {
            "verdict": verdict,
            "gate": {"verdict": verdict, "expectations": 1, "judgeable": 1,
                     "passed": 1 if verdict == "PASS" else 0,
                     "failed": 1 if verdict == "FAIL" else 0, "pending": 0},
            "results": [{"gating": True, "passed": verdict == "PASS"}],
            "expectations": {"total": 1, "judgeable": 1, "coverage": 1.0},
        },
        "execution": {"actions_replayed": [{"action": "goto"}], "assertions": []},
        "evidence": {"trace": f"cases/{case_id}/trace.json"},
        "layers": layers or {},
    }


def _summary(cases):
    return {
        "status": "PASSED", "total": len(cases), "pass": len(cases), "fail": 0,
        "needs_input": 0, "skip": 0,
        "coverage": {"strict_oracles": len(cases), "weak_oracles": 0, "strict_ratio": 1.0,
                     "expectations": {"total": len(cases), "judgeable": len(cases),
                                      "unresolved": 0, "coverage": 1.0}},
        "run_quality": {"score": 97.0, "grade": "A",
                        "facts": {"cross_layer_requested": 0, "executed_layers": 0}},
        "results": [{"case_id": c["case_id"], "status": "PASSED"} for c in cases],
        "cases": cases,
    }


DB_RAN = {"db": {"status": "PASSED", "results": [{"status": "PASSED"}]}}


# ── 声明层推导 ─────────────────────────────────────────────────────


def test_required_layers_follow_oracle_proofs():
    case = {
        "schema_version": 2, "case_id": "TC-1", "title": "t", "risk": "read_only",
        "source": {"steps": "", "expected": ""}, "steps": [],
        "oracles": [
            {"id": "A-001", "subject": "列表", "operator": "equals", "expected": "a",
             "proof": "ui", "strength": "L2", "source": "列表显示"},
            {"id": "A-002", "subject": "接口", "operator": "equals", "expected": 200,
             "proof": "api", "strength": "L2", "source": "接口返回 200", "exec": {}},
            {"id": "A-003", "subject": "库存", "operator": "equals", "expected": 1,
             "proof": "db", "strength": "L2", "source": "库里有行", "exec": {}},
        ],
    }
    row = to_report_case(case, {"status": "PASSED", "execution": {}})
    assert row["required_layers"] == ["ui", "api", "db"]
    plain = to_report_case({**case, "oracles": []}, {"status": "PASSED", "execution": {}})
    assert plain["required_layers"] == ["ui"]


# ── run_quality:声明层计入 requested ────────────────────────────────


def test_declared_but_unexecuted_layer_counts_as_requested():
    result = score_run(_summary([
        _case("TC01", required=["ui", "db"], layers={}),
    ]))
    facts = result["facts"]
    assert facts["cross_layer_requested"] == 1
    assert facts["executed_layers"] == 0
    cross = next(d for d in result["dimensions"] if d["name"] == "cross_layer")
    assert cross["ratio"] == 0.0
    assert result["score"] < 100.0


def test_declared_and_executed_layer_scores_full():
    result = score_run(_summary([
        _case("TC01", required=["ui", "db"], layers=DB_RAN),
    ]))
    assert result["facts"]["cross_layer_requested"] == 1
    assert result["facts"]["executed_layers"] == 1
    assert result["score"] == 100.0, result


# ── suite_acceptance:声明未执行 → INCONCLUSIVE ────────────────────


def test_declared_db_without_execution_is_inconclusive():
    verdict = evaluate_suite_acceptance(_summary([
        _case("TC01", required=["ui", "db"], layers={}),
    ]))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert any("声明了跨层验收但未执行" in reason for reason in verdict["reasons"])
    assert verdict["metrics"]["layer_declared_not_executed"] == 1


def test_deleting_db_execution_from_green_summary_is_blocked():
    """验收标准:故意删掉 DB 执行,门禁必须拦下(不能还是 PASS)。"""
    green = _case("TC01", required=["ui", "db"], layers=DB_RAN)
    assert evaluate_suite_acceptance(_summary([green]))["verdict"] == "PASS"
    without_db = {**green, "layers": {}}
    assert evaluate_suite_acceptance(_summary([without_db]))["verdict"] != "PASS"


def test_layer_with_only_needs_config_did_not_execute():
    gap = {"db": {"status": "NEEDS_CONFIG",
                  "results": [{"status": "NEEDS_CONFIG"}]}}
    verdict = evaluate_suite_acceptance(_summary([
        _case("TC01", required=["ui", "db"], layers=gap),
    ]))
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert verdict["metrics"]["layer_declared_not_executed"] == 1


def test_ui_only_case_is_not_affected():
    verdict = evaluate_suite_acceptance(_summary([
        _case("TC01", required=["ui"], layers={}),
    ]))
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["layer_declared_not_executed"] == 0
