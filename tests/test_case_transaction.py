"""事务规划：阶段声明解析、fixture 幂等、快照差异、汇总（离线）。"""
from __future__ import annotations

from core.case_transaction import (
    diff_snapshots,
    parse_phase,
    plan_phases,
    snapshot,
    transaction_summary,
    values_hash,
)


def test_parse_phase_accepts_all_declared_shapes():
    assert parse_phase({}, "setup") == []
    assert parse_phase({"setup": "D10"}, "setup") == [{"fixture": "D10"}]
    assert parse_phase({"setup": {"fixture": "D10", "force": True}}, "setup") == [
        {"fixture": "D10", "force": True}]
    assert parse_phase({"setup": {"steps": [{"action": "click"}]}}, "setup") == [
        {"steps": [{"action": "click"}]}]
    assert parse_phase({"setup": [{"action": "click"}]}, "setup") == [
        {"steps": [{"action": "click"}]}]
    # 简写键 data_setup / data_teardown 等价
    assert parse_phase({"data_teardown": "D10"}, "teardown") == [{"fixture": "D10"}]
    # 空声明返回空列表
    assert parse_phase({"setup": {"nonsense": 1}}, "setup") == []


def test_setup_skips_when_already_provisioned_with_same_values():
    fixture = {"data_id": "D10", "status": "provisioned",
               "declared_values": {"org": "A"}, "state_values": {"org": "A"},
               "prepare": [{"action": "click"}]}
    plans = plan_phases({"setup": "D10"}, "setup", {"D10": fixture})
    assert plans[0].skip is True and "幂等" in plans[0].reason


def test_setup_reruns_when_values_changed():
    fixture = {"data_id": "D10", "status": "provisioned",
               "declared_values": {"org": "B"}, "state_values": {"org": "A"},
               "prepare": [{"action": "click"}]}
    plans = plan_phases({"setup": "D10"}, "setup", {"D10": fixture})
    assert plans[0].skip is False and plans[0].steps


def test_teardown_skips_cleaned_unless_forced():
    fixture = {"data_id": "D10", "status": "cleaned",
               "cleanup": [{"action": "row_click"}]}
    assert plan_phases({"teardown": "D10"}, "teardown", {"D10": fixture})[0].skip
    forced = plan_phases({"teardown": {"fixture": "D10", "force": True}}, "teardown",
                         {"D10": fixture})
    assert forced[0].skip is False


def test_unknown_fixture_is_skipped_with_reason():
    plans = plan_phases({"setup": "D99"}, "setup", {})
    assert plans[0].skip is True and "不存在" in plans[0].reason


def test_inline_steps_are_planned():
    plans = plan_phases({"setup": [{"action": "click", "target": "新增"}]},
                        "setup", {})
    assert plans[0].source == "inline" and plans[0].skip is False
    assert plans[0].steps == [{"action": "click", "target": "新增"}]


def test_values_hash_is_order_insensitive():
    assert values_hash({"a": 1, "b": 2}) == values_hash({"b": 2, "a": 1})
    assert values_hash({"a": 1}) != values_hash({"a": "1"})
    assert len(values_hash({})) == 16


def test_snapshot_and_diff_reports_status_and_value_changes():
    fixtures = {"D10": {"status": "ready", "values": {"org": "A"},
                        "state_values": {"org": "A"}}}
    before = snapshot(fixtures, ["D10", "D11"])
    fixtures["D10"].update(status="provisioned", state_values={"org": "A", "id": "1"})
    changes = diff_snapshots(before, snapshot(fixtures, ["D10", "D11"]))
    kinds = {(c["data_id"], c["change"]) for c in changes}
    assert ("D10", "status") in kinds and ("D10", "values") in kinds
    status = [c for c in changes if c["change"] == "status"][0]
    assert status["from"] == "ready" and status["to"] == "provisioned"


def test_transaction_summary_counts_executed_skipped_failed_and_pending():
    rows = [
        {"transaction": {
            "setup": [{"skip": False, "ok": True, "fixture": "D10",
                       "actions": ["click"], "state_file": "state/D10.json"},
                      {"skip": True, "ok": True,
                       "reason": "fixture 已按相同数据准备过（幂等跳过）"}],
            "teardown": [{"skip": False, "ok": False, "fixture": "D10",
                          "actions": ["row_click"]}],
            "data_changes": [{"data_id": "D10", "change": "status"}]}},
        {"transaction": {"setup": [{"skip": False, "ok": False}]}},
        {},
    ]
    summary = transaction_summary(rows)
    assert summary["setup"] == {"executed": 1, "skipped": 1, "failed": 1, "cached": 1}
    assert summary["teardown"]["failed"] == 1 and summary["teardown"]["pending"] == 1
    assert summary["data_changes"] == [{"data_id": "D10", "change": "status"}]
    # 快照差异是净变化，真实写入清单单独记账；失败/跳过的阶段不计入。
    assert [m["phase"] for m in summary["mutations"]] == ["setup"]
    assert summary["mutations"][0] == {
        "phase": "setup", "fixture": "D10", "actions": ["click"],
        "state_file": "state/D10.json"}


# ── v2 schema 接收 setup/teardown 声明 ─────────────────────────────
def _valid_case(**over):
    case = {
        "schema_version": 2, "case_id": "V2-TX-1", "title": "事务 schema",
        "traceability": {"requirement": "R-1"}, "intent": {"under_test": "x"},
        "preconditions": [], "action": {"capability": "ui"},
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": [],
    }
    case.update(over)
    return case


def test_validate_v2_accepts_phase_declarations():
    from core.case_v2 import validate_v2
    for extra in ({"setup": "D10"},
                  {"setup": {"fixture": "D10", "force": True}},
                  {"setup": {"steps": [{"action": "click", "target": "新增"}]}},
                  {"data_setup": [{"action": "click", "target": "新增"}]},
                  {"teardown": "D10", "data_teardown": "D11"}):
        assert validate_v2(_valid_case(**extra)) == [], extra


def test_validate_v2_rejects_bad_phase_declarations():
    from core.case_v2 import validate_v2
    cases = [
        {"setup": {"fixture": ""}},
        {"setup": {"nonsense": 1}},
        {"setup": 42},
        {"setup": {"fixture": "D10", "force": "yes"}},
        {"teardown": [{"action": "not_an_action"}]},
    ]
    for extra in cases:
        assert validate_v2(_valid_case(**extra)), extra
