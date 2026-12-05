"""scorecard 增加 v2 台账口径:oracle 维度改看"可判定用例",不看弱断言。"""
from __future__ import annotations

import yaml

from core.scorecard import build_scorecard, score_oracle
from scripts.scorecard import _read_judgeable


def _write_case(directory, case_id, expected, oracles):
    case = {"case_id": case_id, "title": case_id,
            "source": {"expected": expected}, "oracles": oracles}
    (directory / f"{case_id}.yaml").write_text(
        yaml.safe_dump(case, allow_unicode=True), encoding="utf-8")


def _read_judgeable_script(tmp_path):
    _write_case(tmp_path, "TC1", "状态变为已完成", [
        {"id": "A-001", "subject": "状态", "operator": "equals", "expected": "已完成",
         "proof": "api", "source": "状态变为已完成",
         "exec": {"kind": "api_state", "value": "已完成"}}])
    _write_case(tmp_path, "TC2", "页面展示“详情”按钮", [
        {"id": "A-001", "subject": "详情", "operator": "exists", "expected": True,
         "proof": "ui", "source": "页面展示“详情”按钮",
         "exec": {"kind": "visibility", "value": "详情", "expected": True}}])
    return _read_judgeable(str(tmp_path))


def test_judgeable_reading_counts_cases_and_expectations(tmp_path):
    facts = _read_judgeable_script(tmp_path)
    assert facts["cases"] == 2
    assert facts["cases_with_judgeable"] == 1      # TC2 只有弱断言,不算可判定
    assert facts["judgeable"] == 1
    assert facts["total"] == 2
    assert facts["per_case"]["TC2"]["judgeable"] == 0


def test_judgeable_reading_absent_directory_returns_none(tmp_path):
    assert _read_judgeable(str(tmp_path / "absent")) is None
    assert _read_judgeable(None) is None


def test_oracle_dimension_uses_ledger_judgeable_when_provided():
    legacy = score_oracle(80, 100)
    ledger = score_oracle(80, 100, judgeable_cases=20)
    assert legacy.score == 9.0
    assert legacy.facts.get("judgeable_cases") is None
    # 20/100 可判定 → 20/80×9 = 2.25 → 2.3;不再被 ready=80 的旧口径抬高
    assert ledger.score == 2.3, ledger.score
    assert ledger.facts["judgeable_cases"] == 20
    assert "可判定" in ledger.basis


def test_build_scorecard_passes_judgeable_through():
    card = build_scorecard(
        tests_total=10, tests_passed=10, coverage_pct=80,
        cases_total=100, ready_true=100, cases_with_oracle=100,
        judgeable_cases=20,
    )
    oracle = next(d for d in card["dimensions"] if d["name"] == "oracle")
    assert oracle["facts"]["judgeable_cases"] == 20
    assert oracle["score"] == 2.3
