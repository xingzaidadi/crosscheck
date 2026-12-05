"""人工确认回填:manual 预期要有可追溯证据,而不是永远悬空。

确认 PASS 只作为人工证据记录,不让机器判定变绿;确认 FAIL 是真实反证,
业务结论必须失败。
"""
from __future__ import annotations

import yaml

from core.case_execution import to_report_case
from core.expectation_ledger import build_expectation_ledger
from core.manual_confirmations import load_confirmations, resolve_manual


def _case(lines=("页面日期口径与业务一致", "列表按创建时间倒序")):
    return {
        "case_id": "TC-M",
        "title": "人工观察用例",
        "risk": "read_only",
        "source": {"expected": "\n".join(lines)},
        "oracles": [
            {"id": f"A-{index:03d}", "subject": line, "operator": "exists",
             "expected": True, "proof": "manual", "strength": "L1", "source": line}
            for index, line in enumerate(lines, start=1)
        ],
    }


def _write(tmp_path, items):
    path = tmp_path / "manual.yaml"
    path.write_text(yaml.safe_dump({"confirmations": items}, allow_unicode=True),
                    encoding="utf-8")
    return path


def test_load_confirmations_normalizes_verdicts_and_skips_invalid(tmp_path):
    path = _write(tmp_path, [
        {"case_id": "TC-M", "line": "页面日期口径与业务一致", "verdict": "pass",
         "note": "已与业务确认", "by": "刘四星"},
        {"case_id": "TC-M", "line": "列表按创建时间倒序", "verdict": "FAIL"},
        {"case_id": "TC-M", "line": "缺少判定", "verdict": "maybe"},
        {"case_id": "TC-M", "verdict": "PASS"},
    ])
    loaded = load_confirmations(path)
    rows = loaded["TC-M"]
    assert rows["页面日期口径与业务一致"]["status"] == "PASSED"
    assert rows["页面日期口径与业务一致"]["by"] == "刘四星"
    assert rows["列表按创建时间倒序"]["status"] == "FAILED"
    assert "缺少判定" not in rows
    assert len(rows) == 2


def test_load_confirmations_missing_file_is_empty(tmp_path):
    assert load_confirmations(tmp_path / "absent.yaml") == {}
    assert load_confirmations(None) == {}


def test_resolve_manual_matches_ledger_manual_rows_only():
    case = _case()
    ledger = build_expectation_ledger(case)
    confirmations = {"TC-M": {"页面日期口径与业务一致": {"status": "PASSED", "note": "ok"}}}
    resolved = resolve_manual(ledger, "TC-M", confirmations)
    assert resolved["expected"] == 2
    assert resolved["confirmed"] == 1
    assert resolved["failed"] == 0
    assert resolved["unknown"] == 1
    assert [row["line"] for row in resolved["rows"]] == [
        "页面日期口径与业务一致", "列表按创建时间倒序"]
    assert resolved["rows"][0]["note"] == "ok"


def test_confirmed_pass_is_recorded_but_does_not_fake_a_pass():
    case = _case()
    confirmations = {"TC-M": {"页面日期口径与业务一致": {"status": "PASSED"}}}
    item = to_report_case(case, {"status": "PASSED", "execution": {"assertions": []}},
                          confirmations=confirmations)
    assert item["verdict"] == "INCONCLUSIVE"      # 人工确认 ≠ 机器复现
    manual = item["manual_confirmations"]
    assert manual["confirmed"] == 1 and manual["failed"] == 0
    unresolved = item["acceptance"]["unresolved"]
    assert "页面日期口径与业务一致" not in unresolved
    assert "列表按创建时间倒序" in unresolved


def test_confirmed_fail_forces_business_failure():
    case = _case()
    confirmations = {"TC-M": {"列表按创建时间倒序": {"status": "FAILED",
                                                  "note": "实际未排序"}}}
    item = to_report_case(case, {"status": "PASSED", "execution": {"assertions": []}},
                          confirmations=confirmations)
    assert item["verdict"] == "FAIL"
    assert "人工确认失败" in item["acceptance"]["gate"]["reason"]
    assert item["manual_confirmations"]["failed"] == 1
