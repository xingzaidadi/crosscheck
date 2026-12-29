"""Phase 2 收尾:PageProfile 对象兼容 + 状态机去重 + 场景编译/状态机 CLI 入口 + 前置就绪度。"""
from __future__ import annotations

import json

import pytest
import yaml

import crosscheck_app.cli as cli
from core import page_state_model as psm
from core import scenario_planner as sp
from core.casegen import PageProfile
from core.suite_sequence import validate_sequences
from core.scenario_taxonomy import SCENARIO_TYPES
from core.case_v2 import validate_v2
from scripts import scenario_plan as cli_sp


PROFILE = {
    "site": "order-demo",
    "base_url": "https://demo.test",
    "routes": [{"page": "list", "url": "/orders/list", "module_regex": "."}],
    "tabs": ["全部", "待处理"],
    "controls": {"list": ["查询", "新建", "提交"]},
    "columns": ["单号", "状态", "名称"],
    "known_texts": ["共 10 条"],
}

SCENARIO = """1. 打开 /orders/list
2. 点击 新建
3. 填写 名称: 回归测试单
4. 点击 提交
5. 校验 列表出现 回归测试单
6. 切换角色为 审核人
7. 打开 /orders/list
8. 点击 查询
9. 校验 状态 为 待审核
"""


def _write_profile(tmp_path):
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(PROFILE, allow_unicode=True), encoding="utf-8")
    return path


def _capture(monkeypatch, argv):
    captured = {}

    def fake_run(script, arguments):
        captured["script"] = script
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    code = cli.dispatch(cli.build_parser().parse_args(argv))
    return code, captured


def test_build_state_model_accepts_page_profile_object(tmp_path):
    profile = PageProfile.load(_write_profile(tmp_path))
    from_obj = psm.build_state_model(profile)
    from_dict = psm.build_state_model(PROFILE)
    assert from_dict["states"], "profile dict 应能生成状态"
    assert from_obj["states"] == from_dict["states"]
    assert from_obj["transitions"] == from_dict["transitions"]
    assert from_obj["coverage"] == from_dict["coverage"]
    assert from_obj["coverage"]["total"] == len(from_dict["states"])
    assert from_obj["initial_state"] == from_dict["initial_state"]


def test_compile_scenario_binds_page_profile_object(tmp_path):
    profile = PageProfile.load(_write_profile(tmp_path))
    text = "1. 打开 /orders/list\n2. 点击 查询\n3. 点击 不存在的按钮"
    from_obj = sp.compile_scenario(text, profile)
    from_dict = sp.compile_scenario(text, PROFILE)
    assert from_obj["binding"] == from_dict["binding"]
    assert from_obj["binding"]["total"] == 3
    assert from_obj["binding"]["bound"] == 2
    assert from_obj["binding"]["ratio"] == pytest.approx(2 / 3, abs=1e-3)
    assert from_obj["binding"]["unbound"] == ["不存在的按钮"]


def test_build_state_model_deduplicates_routes_sharing_route_key():
    profile = {
        "site": "cost-demo",
        "routes": [
            {"page": "list", "url": "/orders/list?tab=a", "module_regex": "A"},
            {"page": "list", "url": "/orders/list?tab=b", "module_regex": "B"},
            {"page": "detail", "url": "/orders/detail?id=1", "module_regex": "C"},
        ],
        "tabs": ["全部", "全部"],
        "dialogs": [{"name": "create", "trigger": "新建"},
                    {"name": "create", "trigger": "新建"}],
    }
    model = psm.build_state_model(profile)
    ids = [s["state_id"] for s in model["states"]]
    assert ids == [
        "normal:orders_list", "loading:orders_list",
        "normal:orders_detail", "loading:orders_detail",
        "dialog:create",
    ]
    assert len(ids) == len(set(ids))
    tids = [t["transition_id"] for t in model["transitions"]]
    assert len(tids) == len(set(tids))
    assert model["coverage"]["total"] == len(ids) == 5
    assert model["coverage"]["reachable"] == 5
    assert model["coverage"]["ratio"] == 1.0
    assert model["coverage"]["unreachable"] == []
    # 去重保留首个 route 的 url
    normal_list = next(s for s in model["states"] if s["state_id"] == "normal:orders_list")
    assert normal_list["url"] == "/orders/list?tab=a"


def test_plan_scenarios_attaches_precondition_readiness_only_with_workspace(tmp_path):
    plain = sp.plan_scenarios(SCENARIO, module="order", profile=PROFILE)
    assert "precondition_readiness" not in plain
    assert len(plain["cases"]) == 2

    plan = sp.plan_scenarios(SCENARIO, module="order", profile=PROFILE, workspace=tmp_path)
    pre = plan["precondition_readiness"]
    assert pre["total"] == len(plan["cases"]) == 2
    assert pre["declared"] == 1
    assert pre["ready"] == 0
    assert pre["blocked"] == 1
    statuses = {item["case_id"]: item["status"] for item in pre["cases"]}
    assert list(statuses.values()) == ["not_required", "blocked"]
    assert "role:审核人" in plan["cases"][1]["preconditions"]

    empty = sp.plan_scenarios("", module="order", profile=PROFILE, workspace=tmp_path)
    assert empty["cases"] == []
    assert empty["precondition_readiness"]["total"] == 0
    assert empty["precondition_readiness"]["blocked"] == 0


def test_scenario_plan_script_compile_writes_plan_cases_sequence(tmp_path, capsys):
    profile_path = _write_profile(tmp_path)
    scenario_path = tmp_path / "flow.md"
    scenario_path.write_text(SCENARIO, encoding="utf-8")
    out = tmp_path / "out"

    result = cli_sp.run_compile(scenario=str(scenario_path), profile=str(profile_path),
                                module="order", scenario_id="order-flow",
                                workspace=str(tmp_path), out=str(out))
    assert result["steps_total"] == 9
    assert result["scenario_id"] == "order-flow"
    assert len(result["cases"]) == 2
    assert result["binding"]["total"] == 6
    assert result["binding"]["bound"] == 6
    assert result["binding"]["ratio"] == 1.0
    assert result["precondition_readiness"]["total"] == 2
    for case in result["cases"]:
        assert validate_v2(case) == [], validate_v2(case)
        assert case["scenario_type"] in SCENARIO_TYPES
        assert all("checkpoint" in step for step in case["steps"])

    cases = yaml.safe_load((out / "cases.yaml").read_text(encoding="utf-8"))
    assert [c["case_id"] for c in cases] == [c["case_id"] for c in result["cases"]]
    sequence = yaml.safe_load((out / "sequence.yaml").read_text(encoding="utf-8"))
    assert [s["case_key"] for s in sequence["sequences"][0]["steps"]] == \
        [c["case_id"] for c in cases]
    assert validate_sequences(sequence, case_keys={c["case_id"] for c in cases}) == []
    plan_json = json.loads((out / "plan.json").read_text(encoding="utf-8"))
    assert plan_json["steps_total"] == 9
    assert plan_json["precondition_readiness"]["blocked"] == 1

    code = cli_sp.main(["compile", "--scenario", str(scenario_path),
                        "--profile", str(profile_path), "--module", "order",
                        "--no-checkpoints", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["steps_total"] == 9
    assert all("checkpoint" not in step
               for case in payload["cases"] for step in case["steps"])


def test_scenario_plan_script_state_model(tmp_path, capsys):
    profile_path = _write_profile(tmp_path)
    out = tmp_path / "state_model.json"

    result = cli_sp.run_state_model(profile=str(profile_path), out=str(out))
    assert result["coverage"]["total"] == len(result["states"]) > 0
    assert result["coverage"]["ratio"] >= 0.8
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["states"] == result["states"]
    assert saved["coverage"] == result["coverage"]

    actionmap_path = tmp_path / "actionmap.json"
    actionmap_path.write_text(json.dumps({"stubs": [{
        "endpoint": {"method": "POST", "url": "/order/api/submit"},
        "template_body": {"name": "x"}}]}), encoding="utf-8")
    envmap_path = tmp_path / "envmap.json"
    envmap_path.write_text(json.dumps({"paths": [["A"]]}), encoding="utf-8")
    merged = cli_sp.run_state_model(profile=str(profile_path),
                                    actionmap=str(actionmap_path),
                                    envmap=str(envmap_path))
    assert merged["sources"] == {"actionmap": 1, "envmap": 1}

    code = cli_sp.main(["state-model", "--profile", str(profile_path), "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["coverage"]["ratio"] >= 0.8
    assert payload["initial_state"] == result["initial_state"]

    assert cli_sp.main(["state-model", "--profile", str(tmp_path / "nope.yaml")]) == 2
    assert cli_sp.main(["compile", "--scenario", str(tmp_path / "nope.md"),
                        "--profile", str(profile_path)]) == 2


def test_cli_scenario_compile_and_state_model_dispatch(monkeypatch):
    code, captured = _capture(monkeypatch, [
        "scenario", "compile", "--scenario", "s.md", "--profile", "p.yaml",
        "--module", "order", "--scenario-id", "order-flow", "--workspace", "ws",
        "--no-checkpoints", "--out", "o", "--json"])
    assert code == 0
    assert captured["script"] == "scripts/scenario_plan.py"
    assert captured["arguments"] == [
        "compile", "--scenario", "s.md", "--profile", "p.yaml", "--module", "order",
        "--scenario-id", "order-flow", "--workspace", "ws", "--no-checkpoints",
        "--out", "o", "--json"]

    code, captured = _capture(monkeypatch, [
        "scenario", "state-model", "--profile", "p.yaml", "--actionmap", "a.json",
        "--envmap", "e.json", "--out", "m.json", "--json"])
    assert code == 0
    assert captured["script"] == "scripts/scenario_plan.py"
    assert captured["arguments"] == [
        "state-model", "--profile", "p.yaml", "--actionmap", "a.json",
        "--envmap", "e.json", "--out", "m.json", "--json"]

    code, captured = _capture(monkeypatch, ["scenario", "compile",
                                            "--scenario", "s.md", "--profile", "p.yaml"])
    assert code == 0
    assert captured["arguments"] == ["compile", "--scenario", "s.md", "--profile", "p.yaml"]
