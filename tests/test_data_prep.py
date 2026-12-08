"""data_prep：造数/清理成功判定、state 落盘与缺数据路由（离线，不启动浏览器）。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import scripts.data_prep as data_prep


def make_args(tmp_path, **over):
    values = dict(
        fixtures=str(tmp_path), workspace=str(tmp_path), session="",
        role="default", set=None, prepare="D10", cleanup=None,
        max_steps=5, headed=False, no_session_refresh=True,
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


def stub_run(monkeypatch, status, actions):
    calls = []

    def fake(request):
        calls.append(request)
        return {"status": status, "execution": {"actions": actions},
                "report_dir": "r"}

    monkeypatch.setattr(data_prep, "run_agent_test", fake)
    return calls


def test_prepare_actions_ok_marks_provisioned(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "INCONCLUSIVE",
                     [{"action": "click", "ok": True, "error": ""},
                      {"action": "fill", "ok": True, "error": ""}])
    result = data_prep.run_phase(make_args(tmp_path), {"D10": fixture_payload()},
                                 "prepare")
    assert result["success"] is True
    assert result["state"]["status"] == "provisioned"
    assert result["state"]["last_status"] == "INCONCLUSIVE"
    state = json.loads((tmp_path / "state" / "D10.json").read_text(encoding="utf-8"))
    assert state["status"] == "provisioned" and state["actions_ok"] is True
    # 造数必须以授权写操作的方式执行，不能退化成只读
    assert calls and calls[0].risk_policy == "authorized_write"
    assert calls[0].allow_write is True


def test_failed_action_does_not_write_state(tmp_path, monkeypatch):
    stub_run(monkeypatch, "INCONCLUSIVE",
             [{"action": "click", "ok": False, "error": "target not found"}])
    result = data_prep.run_phase(make_args(tmp_path), {"D10": fixture_payload()},
                                 "prepare")
    assert result["success"] is False
    assert result["state"]["status"] == "prepare_failed"
    assert not (tmp_path / "state" / "D10.json").exists()


def test_passed_status_also_counts_as_success(tmp_path, monkeypatch):
    stub_run(monkeypatch, "PASSED", [{"action": "click", "ok": True, "error": ""}])
    result = data_prep.run_phase(
        make_args(tmp_path, prepare=None, cleanup="D10"),
        {"D10": fixture_payload()}, "cleanup")
    assert result["success"] is True
    assert result["state"]["status"] == "cleaned"


def test_missing_refs_route_to_data_missing_without_browser(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "PASSED", [])
    payload = fixture_payload(
        prepare=[{"action": "fill", "target": "组织", "value": "${data.D99.org}"}])
    result = data_prep.run_phase(make_args(tmp_path), {"D10": payload}, "prepare")
    assert result["status"] == "DATA_MISSING"
    assert result["missing"] == ["D99.org"]
    assert calls == []


def test_set_values_flow_into_plan_and_state(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "INCONCLUSIVE",
                     [{"action": "fill", "ok": True, "error": ""}])
    result = data_prep.run_phase(
        make_args(tmp_path, set=["org=覆盖组织"]),
        {"D10": fixture_payload()}, "prepare")
    assert result["state"]["values"]["org"] == "覆盖组织"
    fills = [action for action in calls[0].plan.actions if action.get("value")]
    assert fills and fills[0]["value"] == "覆盖组织"


def test_list_fixtures_reports_status_counts(tmp_path):
    listing = data_prep.list_fixtures({
        "D01": {"data_id": "D01", "status": "blocked", "blocked_reason": "依赖数仓"},
        "D10": {"data_id": "D10", "status": "ready", "prepare": [{"action": "click"}]},
    })
    assert listing["total"] == 2
    assert listing["status_counts"] == {"blocked": 1, "ready": 1}
    assert listing["fixtures"][1]["has_steps"] is True
