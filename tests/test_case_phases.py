"""事务阶段执行器：成功判定、state 落盘、幂等跳过、值覆盖（离线）。"""
from __future__ import annotations

import json

import scripts.case_phases as case_phases


def fixture_payload(**over):
    payload = {
        "data_id": "D10", "description": "测试数据", "status": "ready",
        "page": "https://x.test/risk/handler",
        "values": {"org": "自动化测试部-P2"},
        "prepare": [{"action": "click", "target": "新增"},
                    {"action": "fill", "target": "一级组织",
                     "value": "${data.D10.org}"}],
        "cleanup": [{"action": "row_click", "target": "删除",
                     "row_text": "${data.D10.org}"}],
    }
    payload.update(over)
    return payload


def settings(tmp_path, fixtures):
    return {
        "workspace": str(tmp_path), "session": None, "role": "default",
        "max_steps": 5, "headed": False, "no_session_refresh": True,
        "write_scope": "测试环境", "fixtures": fixtures,
    }


def stub_run(monkeypatch, status, actions):
    calls = []

    def fake(request):
        calls.append(request)
        return {"status": status, "execution": {"actions": actions},
                "report_dir": "r"}

    monkeypatch.setattr(case_phases, "run_agent_test", fake)
    return calls


OK_ACTIONS = [{"action": "click", "ok": True, "error": ""},
              {"action": "fill", "ok": True, "error": ""}]


def test_execute_steps_reads_actions_from_execution(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "INCONCLUSIVE", OK_ACTIONS)
    fixtures = {"D10": fixture_payload()}
    result = case_phases.execute_steps(
        case_phases.build_phase_case(fixtures["D10"]["prepare"],
                                     page=fixtures["D10"]["page"], data_id="D10"),
        settings=settings(tmp_path, fixtures), run_id="r1")
    assert result["success"] is True and result["actions_ok"] is True
    assert [a["action"] for a in result["actions"]] == ["click", "fill"]
    # 阶段用例必须走授权写链路
    assert calls[0].risk_policy == "authorized_write" and calls[0].allow_write is True


def test_execute_steps_failed_action_is_not_success(tmp_path, monkeypatch):
    stub_run(monkeypatch, "INCONCLUSIVE",
             [{"action": "click", "ok": False, "error": "target not found"}])
    fixtures = {"D10": fixture_payload()}
    result = case_phases.execute_steps(
        case_phases.build_phase_case(fixtures["D10"]["prepare"], data_id="D10"),
        settings=settings(tmp_path, fixtures), run_id="r1")
    assert result["success"] is False


def test_execute_steps_passed_status_is_success(tmp_path, monkeypatch):
    stub_run(monkeypatch, "PASSED", OK_ACTIONS)
    result = case_phases.execute_steps(
        case_phases.build_phase_case([{"action": "click", "target": "新增"}]),
        settings=settings(tmp_path, {}), run_id="r1")
    assert result["success"] is True


def test_execute_steps_missing_data_skips_browser(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "PASSED", OK_ACTIONS)
    case = case_phases.build_phase_case(
        [{"action": "fill", "target": "组织", "value": "${data.D99.org}"}])
    result = case_phases.execute_steps(case, settings=settings(tmp_path, {}),
                                       run_id="r1")
    assert result["status"] == "DATA_MISSING" and result["missing"] == ["D99.org"]
    assert calls == []


def test_run_fixture_phase_writes_state_and_updates_memory(tmp_path, monkeypatch):
    stub_run(monkeypatch, "INCONCLUSIVE", OK_ACTIONS)
    fixtures = {"D10": fixture_payload()}
    entry = case_phases.run_fixture_phase(
        tmp_path, fixtures, "D10", "setup", settings=settings(tmp_path, fixtures),
        run_id="r1")
    assert entry["ok"] is True and entry["skip"] is False
    assert entry["actions"] == ["click", "fill"]
    state = json.loads((tmp_path / "state" / "D10.json").read_text(encoding="utf-8"))
    assert state["status"] == "provisioned" and state["actions_ok"] is True
    assert state["values"]["org"] == "自动化测试部-P2"
    assert fixtures["D10"]["status"] == "provisioned"


def test_run_fixture_phase_normalizes_dict_action_records(tmp_path, monkeypatch):
    # agent-test 的 click 记录里 action 字段本身是对象，必须归一成动作名。
    stub_run(monkeypatch, "INCONCLUSIVE",
             [{"action": {"action": "click", "text": "新增"}, "ok": True},
              {"action": "text", "ok": True}])
    fixtures = {"D10": fixture_payload()}
    entry = case_phases.run_fixture_phase(
        tmp_path, fixtures, "D10", "setup", settings=settings(tmp_path, fixtures),
        run_id="r1")
    assert entry["ok"] is True
    assert entry["actions"] == ["click", "text"]


def test_run_fixture_phase_failure_does_not_write_state(tmp_path, monkeypatch):
    stub_run(monkeypatch, "FAILED", [{"action": "click", "ok": False,
                                      "error": "boom"}])
    fixtures = {"D10": fixture_payload()}
    entry = case_phases.run_fixture_phase(
        tmp_path, fixtures, "D10", "setup", settings=settings(tmp_path, fixtures),
        run_id="r1")
    assert entry["ok"] is False and entry["error"]
    assert not (tmp_path / "state" / "D10.json").exists()
    assert fixtures["D10"]["status"] == "ready"


def test_second_setup_skips_after_provisioned(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "INCONCLUSIVE", OK_ACTIONS)
    fixtures = {"D10": fixture_payload()}
    case_phases.run_fixture_phase(tmp_path, fixtures, "D10", "setup",
                                  settings=settings(tmp_path, fixtures), run_id="r1")
    # 模拟运行态：重载后 declared_values 由 fixture 文件补上
    fixture = fixtures["D10"]
    fixture.setdefault("declared_values", dict(fixture["values"]))
    entry = case_phases.run_fixture_phase(
        tmp_path, fixtures, "D10", "setup", settings=settings(tmp_path, fixtures),
        run_id="r2")
    assert entry["skip"] is True and "幂等" in entry["reason"]
    assert len(calls) == 1


def test_values_override_reaches_materialized_plan(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "INCONCLUSIVE", OK_ACTIONS)
    fixtures = {"D10": fixture_payload()}   # 声明的是旧值"自动化测试部-P2"
    case_phases.run_fixture_phase(tmp_path, fixtures, "D10", "setup",
                                  settings=settings(tmp_path, fixtures),
                                  run_id="r1", values={"org": "覆盖组织"})
    fills = [a for a in calls[0].plan.actions if a.get("action") == "text"]
    assert fills and fills[0]["value"] == "覆盖组织"


def test_teardown_skips_when_already_cleaned(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "PASSED", OK_ACTIONS)
    fixtures = {"D10": fixture_payload(status="cleaned")}
    entry = case_phases.run_fixture_phase(
        tmp_path, fixtures, "D10", "teardown", settings=settings(tmp_path, fixtures),
        run_id="r1")
    assert entry["skip"] is True and calls == []


def test_write_state_payload_fields(tmp_path):
    path = case_phases.write_state(tmp_path, "D10", status="provisioned",
                                   last_run_id="r1", last_status="PASSED",
                                   actions_ok=True, last_error="", values={"a": 1})
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["data_id"] == "D10" and state["last_run_id"] == "r1"
    assert state["values"] == {"a": 1} and state["updated_at"]


def test_run_inline_phase_executes_declared_steps(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "INCONCLUSIVE", OK_ACTIONS)
    case = {"case_id": "T-9", "setup": [{"action": "click", "target": "新增"}]}
    entry = case_phases.run_inline_phase(case, "setup",
                                         settings=settings(tmp_path, {}),
                                         run_id="r1")
    assert entry["ok"] is True and entry["skip"] is False
    assert calls[0].plan.url == ""
    assert calls[0].instruction == "compiled:T-9--setup"


def test_run_inline_phase_skips_when_not_declared(tmp_path, monkeypatch):
    calls = stub_run(monkeypatch, "PASSED", OK_ACTIONS)
    entry = case_phases.run_inline_phase({"case_id": "T-9"}, "teardown",
                                         settings=settings(tmp_path, {}),
                                         run_id="r1")
    assert entry["skip"] is True and calls == []
