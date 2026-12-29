"""Phase 2 二.3 B4:弹窗/异步/路由专门用例集 + 状态机 guard 定向验证。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import phase2_case_set  # noqa: E402

from core.case_v2 import validate_v2  # noqa: E402
from core.page_state_model import (ALLOWED, BLOCKED, UNMATCHED,  # noqa: E402
                                   advance_settled, build_state_model,
                                   check_action, find_transition,
                                   initial_state_for)
from core.scenario_planner import plan_scenarios  # noqa: E402

PROFILE = phase2_case_set.PROFILE


def test_dedicated_case_set_passes_with_full_binding():
    report = phase2_case_set.run_case_set()
    assert report["total"] == 12
    assert report["passed"] == 12
    assert set(report["by_category"]) == {"dialog", "async", "route"}
    for category, bucket in report["by_category"].items():
        assert bucket["total"] == 4, category
        assert bucket["passed"] == 4, category
    for case in report["cases"]:
        assert case["binding"]["ratio"] == 1.0, case["id"]
        assert case["binding"]["unbound"] == [], case["id"]
        assert case["passed"] is True, case["id"]
    assert report["state_model"]["coverage"]["ratio"] == 1.0
    assert report["state_model"]["kinds"] == ["async", "dialog", "loading", "normal"]
    assert report["state_model"]["dialog_ids"] == ["dialog:confirm_delete", "dialog:create"]
    assert report["mode"] == "synthetic_profile_offline"


def test_state_model_exposes_dialog_async_route_transitions():
    model = build_state_model(PROFILE)
    ids = {t["transition_id"] for t in model["transitions"]}
    assert {"dialog_open:confirm_delete", "dialog_close:confirm_delete",
            "async:work_list:/api/work/selectPage", "async_done:work_list",
            "open:work_edit", "ready:work_edit"} <= ids
    dialog_open = find_transition(model, "dialog_open:confirm_delete")
    assert "loading:work_list" in dialog_open["forbidden_state"]
    assert "async:work_list" in dialog_open["forbidden_state"]
    assert dialog_open["expected_state"] == "dialog:confirm_delete"
    assert find_transition(model, "dialog_close:confirm_delete")["expected_state"] == "normal:work_list"
    async_move = find_transition(model, "async:work_list:/api/work/selectPage")
    assert async_move["guard"]["states"] == ["normal:work_list"]
    assert async_move["forbidden_state"] == ["loading:work_list"]
    assert async_move["expected_state"] == "async:work_list"
    assert find_transition(model, "async_done:work_list")["guard"]["states"] == ["async:work_list"]


def test_runtime_actions_respect_dialog_and_async_guards():
    model = build_state_model(PROFILE)
    open_dialog = check_action(model, {"action": "click", "text": "删除"}, "normal:work_list")
    assert open_dialog["verdict"] == ALLOWED
    assert open_dialog["transition_id"] == "dialog_open:confirm_delete"
    assert open_dialog["expected_state"] == "dialog:confirm_delete"

    blocked_dialog = check_action(model, {"action": "click", "text": "删除"}, "loading:work_list")
    assert blocked_dialog["verdict"] == BLOCKED
    blocked_async = check_action(model, {"action": "click", "text": "新建"}, "async:work_list")
    assert blocked_async["verdict"] == BLOCKED

    wait_api = check_action(model, {"action": "wait", "target": "/api/work/selectPage"},
                            "normal:work_list")
    assert wait_api["verdict"] == ALLOWED
    assert wait_api["expected_state"] == "async:work_list"
    assert check_action(model, {"action": "wait", "target": "/api/work/selectPage"},
                        "loading:work_list")["verdict"] == BLOCKED

    nav = check_action(model, {"action": "page", "target": "https://synthetic.test/work/edit?id=5"},
                       "normal:work_list")
    assert nav["verdict"] == ALLOWED
    assert nav["expected_state"] == "loading:work_edit"
    goto_alias = check_action(model, {"action": "goto", "url": "/work/detail?id=1"},
                              "normal:work_list")
    assert goto_alias["verdict"] == ALLOWED
    assert goto_alias["expected_state"] == "loading:work_detail"
    assert check_action(model, {"action": "click", "text": "不存在的按钮"},
                        "normal:work_list")["verdict"] == UNMATCHED


def test_initial_state_and_settle_helpers():
    model = build_state_model(PROFILE)
    assert initial_state_for(model, "https://synthetic.test/work/edit?id=9") == "normal:work_edit"
    assert initial_state_for(model, "https://synthetic.test/work/detail?id=3") == "normal:work_detail"
    assert initial_state_for(model, "") == "normal:work_list"
    assert advance_settled(model, "loading:work_list") == "normal:work_list"
    assert advance_settled(model, "normal:work_list") == "normal:work_list"
    assert advance_settled(model, "dialog:create") == "dialog:create"


def test_planner_splits_dialog_scenario_into_bound_cases():
    scenario = (
        "场景：弹窗删除确认\n"
        "1. 打开 /work/list\n"
        "2. 点击「待处理」\n"
        "3. 点击「删除」\n"
        "4. 点击「取消」\n"
    )
    cleanup = {"allowed_tables": ["work_items"],
               "targets": [{"table": "work_items", "column": "marker"}],
               "marker": "AUTOTEST_${run}_${case_id}"}
    plan = plan_scenarios(scenario, module="synthetic", scenario_id="dlg-flow",
                          profile=PROFILE, cleanup=cleanup)
    assert plan["binding"]["ratio"] == 1.0
    assert plan["binding"]["unbound"] == []
    assert [case["case_id"] for case in plan["cases"]] == ["synthetic-C01", "synthetic-C02"]
    assert [step["case_key"] for step in plan["sequence"]["steps"]] == ["synthetic-C01", "synthetic-C02"]
    assert plan["cases"][0]["cleanup_required"] is True
    assert plan["cases"][0]["risk"] == "write"
    assert plan["cases"][1]["risk"] == "read_only"
    assert plan["fail_policy"] == "stop"
    for case in plan["cases"]:
        assert validate_v2(case) == []


def test_script_main_writes_report(tmp_path, capsys):
    out = tmp_path / "dialog-async-routes.json"
    code = phase2_case_set.main(["--out", str(out), "--json"])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["total"] == 12
    assert report["passed"] == 12
    assert report["mode"] == "synthetic_profile_offline"
    assert json.loads(capsys.readouterr().out)["passed"] == 12
