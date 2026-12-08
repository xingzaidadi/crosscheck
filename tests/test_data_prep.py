"""data_prep：CLI 参数 → 事务执行器的委托、state 汇总与退出码（离线）。"""
from __future__ import annotations

from types import SimpleNamespace

import scripts.data_prep as data_prep


def make_args(tmp_path, **over):
    values = dict(
        fixtures=str(tmp_path), workspace=str(tmp_path), session="",
        role="default", set=None, prepare="D10", cleanup=None,
        max_steps=5, headed=False, no_session_refresh=True, force=False,
    )
    values.update(over)
    return SimpleNamespace(**values)


def fixture_payload(**over):
    payload = {
        "data_id": "D10", "description": "测试数据", "status": "ready",
        "page": "https://x.test/risk/handler",
        "values": {"org": "自动化测试部-P2"},
        "prepare": [{"action": "click", "target": "新增"},
                    {"action": "fill", "target": "一级组织", "value": "${data.D10.org}"}],
        "cleanup": [{"action": "row_click", "target": "删除",
                     "row_text": "${data.D10.org}"}],
    }
    payload.update(over)
    return payload


def stub_phase(monkeypatch, entry, fixtures=None):
    """stub scripts.case_phases 的执行器，记录调用参数。"""
    calls = []

    def fake(fixture_dir, all_fixtures, fixture_id, phase, **kwargs):
        calls.append({"fixture_dir": fixture_dir, "fixture_id": fixture_id,
                      "phase": phase, **kwargs})
        if entry.get("ok") and fixtures is not None:
            fixtures[fixture_id].update({
                "status": "provisioned" if phase == "prepare" else "cleaned",
                "state_values": dict(fixtures[fixture_id].get("values") or {}),
            })
        return dict(entry)

    monkeypatch.setattr(data_prep, "run_fixture_phase", fake)
    return calls


def ok_entry(**over):
    entry = {"phase": "prepare", "fixture": "D10", "skip": False, "ok": True,
             "status": "INCONCLUSIVE",
             "actions": [{"action": "click"}, {"action": "fill"}],
             "actions_ok": True, "missing": [], "report_dir": "r"}
    entry.update(over)
    return entry


def test_prepare_success_marks_provisioned_with_authorized_write(tmp_path, monkeypatch):
    fixtures = {"D10": fixture_payload()}
    calls = stub_phase(monkeypatch, ok_entry(), fixtures)
    result = data_prep.run_phase(make_args(tmp_path), fixtures, "prepare")
    assert result["success"] is True and result["skipped"] is False
    assert result["state"]["status"] == "provisioned"
    assert result["state"]["last_status"] == "INCONCLUSIVE"
    assert result["state"]["actions_ok"] is True
    # 委托时必须带 workspace 等执行设置，且 run_id 可审计
    assert calls and calls[0]["phase"] == "prepare"
    assert calls[0]["settings"]["workspace"] and calls[0]["run_id"].startswith("data_prepare_D10_")


def test_failed_phase_reports_failed_status(tmp_path, monkeypatch):
    stub_phase(monkeypatch, ok_entry(ok=False, status="FAILED",
                                     actions=[{"action": "click"}],
                                     actions_ok=False, error="target not found"))
    result = data_prep.run_phase(make_args(tmp_path), {"D10": fixture_payload()},
                                 "prepare")
    assert result["success"] is False
    assert result["state"]["status"] == "prepare_failed"
    assert result["state"]["last_error"] == "target not found"


def test_skip_keeps_current_fixture_status(tmp_path, monkeypatch):
    fixtures = {"D10": fixture_payload(
        status="provisioned",
        state_values={"org": "自动化测试部-P2"})}
    stub_phase(monkeypatch, ok_entry(skip=True, status="SKIPPED",
                                     actions=[], actions_ok=False,
                                     reason="fixture 已按相同数据准备过（幂等跳过）"))
    result = data_prep.run_phase(make_args(tmp_path), fixtures, "prepare")
    assert result["skipped"] is True and result["success"] is True
    assert result["state"]["status"] == "provisioned"
    assert "幂等" in result["state"]["last_error"]


def test_missing_refs_route_to_data_missing(tmp_path, monkeypatch):
    fixtures = {"D10": fixture_payload(
        prepare=[{"action": "fill", "target": "组织", "value": "${data.D99.org}"}])}
    stub_phase(monkeypatch, {"phase": "prepare", "fixture": "D10", "skip": False,
                             "ok": False, "status": "DATA_MISSING",
                             "actions": [], "actions_ok": False,
                             "missing": ["D99.org"], "report_dir": ""})
    result = data_prep.run_phase(make_args(tmp_path), fixtures, "prepare")
    assert result["status"] == "DATA_MISSING"
    assert result["missing"] == ["D99.org"]
    assert result["success"] is False


def test_force_and_set_are_forwarded(tmp_path, monkeypatch):
    calls = stub_phase(monkeypatch, ok_entry())
    data_prep.run_phase(make_args(tmp_path, set=["org=覆盖组织"], force=True),
                        {"D10": fixture_payload()}, "prepare")
    assert calls[0]["force"] is True
    assert calls[0]["values"] == {"org": "覆盖组织"}


def test_missing_fixture_needs_input(tmp_path):
    result = data_prep.run_phase(make_args(tmp_path, prepare="D99"), {}, "prepare")
    assert result["status"] == "NEEDS_INPUT"
    assert "D99" in result["message"]


def test_list_fixtures_reports_status_counts(tmp_path):
    listing = data_prep.list_fixtures({
        "D01": {"data_id": "D01", "status": "blocked", "blocked_reason": "依赖数仓"},
        "D10": {"data_id": "D10", "status": "ready", "prepare": [{"action": "click"}]},
    })
    assert listing["total"] == 2
    assert listing["status_counts"] == {"blocked": 1, "ready": 1}
    assert listing["fixtures"][1]["has_steps"] is True
