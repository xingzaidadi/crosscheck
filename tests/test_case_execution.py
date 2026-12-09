"""Compiled v2 case -> executable plan, checked without a browser.

Covers the P2 contract: `steps` are real execution data, the executor consumes
them instead of re-parsing prose, and only strict UI oracles gate PASS.
Runs both as a script (run_tests.py) and under pytest.
"""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

from core.case_compile import compile_case
from core.case_execution import (
    build_plan_from_case,
    load_compiled_cases,
    oracle_to_plan_oracle,
    strict_oracles,
    steps_to_actions,
    weak_oracles,
)
from core.case_v2 import STRICT_OPERATORS, to_legacy_execution, validate_v2
from core.ui_agent.runtime import AgentRuntime


def raw(**values):
    defaults = {
        "name": "TC06-URL参数恢复", "case_id": "TC06", "preconditions": "",
        "steps_text": "", "expected_text": "", "module": "列表",
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def minimal_case(**values):
    case = {
        "schema_version": 2,
        "case_id": "TC-1",
        "title": "t",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "TC-1"},
        "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {"url": "https://x.test/list"}},
        "oracles": [],
        "steps": [{"action": "page", "target": "https://x.test/list"}],
    }
    case.update(values)
    return case


# ── steps -> actions ────────────────────────────────────────────────


def test_steps_become_executable_actions():
    steps = [
        {"action": "page", "target": "https://x.test/list"},
        {"action": "prepare_filter"},
        {"action": "click", "target": "筛选"},
        {"action": "fill", "target": "估算名称", "value": "测试"},
        {"action": "select", "target": "状态", "value": "待审批"},
        {"action": "date", "target": "创建日期", "value": "2026-01-01"},
        {"action": "press", "value": "Enter"},
        {"action": "switch_tabs", "targets": ["手工测算", "自动测算"]},
        {"action": "go_to_page", "value": 2},
        {"action": "open_first_record", "target": "需求单号"},
        {"action": "select_first_row"},
    ]
    actions = steps_to_actions(steps)
    assert actions == [
        # prepare_filter 是无字段/无值的占位步骤:观察现状,不假装改页面。
        {"action": "observe", "target": "current_page"},
        {"action": "click", "text": "筛选"},
        {"action": "text", "label": "估算名称", "value": "测试"},
        {"action": "select", "label": "状态", "value": "待审批"},
        {"action": "date", "label": "创建日期", "value": "2026-01-01"},
        {"action": "press", "key": "Enter"},
        {"action": "switch_tabs", "labels": ["手工测算", "自动测算"]},
        {"action": "go_to_page", "page": 2},
        {"action": "open_first_record", "column": "需求单号"},
        {"action": "select_first_row"},
    ]


def test_page_step_is_url_not_action():
    actions = steps_to_actions([{"action": "page", "target": "https://x.test/a"}])
    assert actions == []


# ── compiled oracle keeps its executable identity ───────────────────


def test_compiled_ui_oracle_carries_exec_shape():
    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline",
            expected_text="《手工测算》显示\n《估算名称》为《测试》"),
        "https://x.test")
    ui = [o for o in case["oracles"] if o["proof"] == "ui"]
    assert ui, case["oracles"]
    for oracle in ui:
        assert oracle["exec"]["kind"], oracle
        assert "value" in oracle["exec"]
        assert "expected" in oracle["exec"]
    plan_oracle = oracle_to_plan_oracle(ui[0])
    assert plan_oracle["kind"] == ui[0]["exec"]["kind"]
    assert plan_oracle["value"] == ui[0]["exec"]["value"]


def test_list_split_oracles_keep_exec_shape():
    case, _ = compile_case(
        raw(expected_text="展示：待审批/已审批"), "https://x.test")
    ui = [o for o in case["oracles"] if o["proof"] == "ui"]
    assert ui and all(o["exec"]["kind"] == "text_contains" for o in ui), case["oracles"]


# ── strictness gating ───────────────────────────────────────────────


def test_strict_operators_are_the_gate():
    assert STRICT_OPERATORS == {"equals", "not_equals", "matches", "gte", "lte", "in"}
    case = minimal_case(oracles=[
        {"id": "A-1", "subject": "估算名称", "operator": "equals",
         "expected": "测试", "proof": "ui"},
        {"id": "A-2", "subject": "手工测算", "operator": "exists",
         "expected": True, "proof": "ui"},
        {"id": "A-3", "subject": "/api/x", "operator": "exists",
         "expected": True, "proof": "api"},
    ])
    assert [o["id"] for o in strict_oracles(case)] == ["A-1"]
    assert [o["id"] for o in weak_oracles(case)] == ["A-2"]
    assert oracle_to_plan_oracle(case["oracles"][0])["gating"] is True
    assert oracle_to_plan_oracle(case["oracles"][1])["gating"] is False


def test_assertions_complete_ignores_weak_oracles():
    weak_ok = {"passed": True, "gating": False}
    weak_bad = {"passed": False, "gating": False}
    strict_ok = {"passed": True, "gating": True}
    strict_bad = {"passed": False, "gating": True}

    def complete(rows):
        return AgentRuntime._assertions_complete(SimpleNamespace(assertions=rows))

    assert complete([strict_ok, weak_bad]) is True
    assert complete([strict_bad, weak_ok]) is False
    # 只有弱断言 = 没有可判定的门禁,不能算完成(否则就是弱 Oracle 假通过)
    assert complete([weak_ok, weak_bad]) is False
    assert complete([]) is False
    # 缺省 gating(旧调用方)仍按门禁处理,向后兼容
    assert complete([{"passed": True}]) is True


# ── case -> plan ────────────────────────────────────────────────────


def test_build_plan_uses_steps_and_skips_prose_parser():
    case, _ = compile_case(
        raw(steps_text="1. 访问 /cost/baseline?pageNum=2&pageSize=10\n2. 观察页面恢复的筛选条件",
            expected_text="分页恢复为第2页、每页10条\n筛选条件恢复估算名称为「测试」"),
        "https://x.test")
    plan = build_plan_from_case(case)
    assert plan.url.startswith("https://x.test/cost/baseline")
    assert {"action": "observe", "target": "current_page"} in plan.actions
    assert any(item.get("kind") == "field_value_equals" and item.get("value") == "估算名称"
               for item in plan.oracles), plan.oracles
    # 编译产物不再携带散文未解析项去逼运行时 INCONCLUSIVE;问题保留在 case.issues 里
    assert plan.unresolved_expectations == []


def test_compiled_case_passes_v2_and_keeps_steps_in_projection():
    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline\n点击「筛选」",
            expected_text="分页恢复为第2页、每页10条"),
        "https://x.test")
    assert validate_v2(case) == [], validate_v2(case)
    projected = to_legacy_execution(case)
    assert projected["execution"]["steps"] == case["steps"]


def test_validate_v2_rejects_unknown_step_action():
    case = minimal_case(steps=[{"action": "teleport", "target": "moon"}])
    assert any("unsupported step action" in e for e in validate_v2(case)), validate_v2(case)


def test_validate_v2_rejects_fill_without_value():
    case = minimal_case(steps=[{"action": "fill", "target": "估算名称"}])
    assert any("step fill requires" in e for e in validate_v2(case)), validate_v2(case)


# ── loading compiled cases ──────────────────────────────────────────


def test_load_compiled_cases_reads_yaml_and_json():
    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline", expected_text="《手工测算》显示"),
        "https://x.test")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        import yaml
        (root / "TC06.yaml").write_text(
            yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
        (root / "pack.json").write_text(
            json.dumps({"schema_version": 1, "cases": [case]}), encoding="utf-8")
        loaded = load_compiled_cases(root)
        assert len(loaded) == 2
        assert {item["case_id"] for item in loaded} == {"TC06"}


def test_loaded_case_reaches_plan():
    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline\n点击「筛选」",
            expected_text="《手工测算》显示"),
        "https://x.test")
    plan = build_plan_from_case(case)
    # 弱断言 alone 不能形成门禁;plan 层如实把 gating 标成 False
    assert plan.oracles and all(item["gating"] is False for item in plan.oracles)


# ── case_run --compiled wiring ──────────────────────────────────────


def _run_compiled_with_fake(cases, status="PASSED"):
    from types import SimpleNamespace as NS
    import scripts.case_run as case_run

    seen = []

    def fake(req):
        seen.append(req)
        # 与真实 runtime 一致:v2_id/source 必须出现在断言结果里,
        # 验收门禁才能把结果对回预期台账。
        passed = status == "PASSED"
        assertions = [{"v2_id": item.get("v2_id"), "source": item.get("source"),
                       "gating": item.get("gating", False), "passed": True}
                      for item in req.plan.oracles if item.get("proof", "ui") == "ui"]
        if not assertions:
            assertions = [{"passed": True, "gating": False}]
        return {
            "status": status,
            "run_id": req.run_id,
            "execution": {
                "status": status,
                "actions": [{"action": row, "ok": True} for row in req.plan.actions],
                "assertions": assertions if passed else
                [{**row, "gating": False} for row in assertions],
            },
            "report_dir": "",
        }

    original = case_run.run_agent_test
    case_run.run_agent_test = fake
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiled = root / "compiled"
            compiled.mkdir()
            import yaml
            for case in cases:
                (compiled / f"{case['case_id']}.yaml").write_text(
                    yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
            args = NS(cases=str(compiled), url="", workspace=str(root / "ws"),
                      compiled=True, only=None, role="default", risk_policy="read_only",
                      allow_write=False, write_scope="", run_id="r1", max_steps=10,
                      headed=False, no_persist=True, no_session_refresh=True,
                      session=None, plan_only=False, source=None)
            out = case_run.execute(args)
            summary = json.loads((root / "ws" / "reports" / "case-runs" / "r1" / "summary.json")
                                 .read_text(encoding="utf-8"))
            report_ok = (Path(out["report_dir"]) / "report.html").is_file()
    finally:
        case_run.run_agent_test = original
    return out, summary, seen, report_ok


def test_case_run_compiled_injects_steps_plan():
    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline\n点击「筛选」",
            expected_text="筛选条件恢复估算名称为「测试」"),
        "https://x.test")
    out, summary, seen, report_ok = _run_compiled_with_fake([case])
    assert out["status"] == "PASSED", out
    assert len(seen) == 1
    request = seen[0]
    # 关键:执行的是编译后的 plan,不是再用散文去 build_agent_plan
    assert getattr(request, "plan", None) is not None
    assert request.instruction == "compiled:TC06"
    assert {"action": "click", "text": "筛选"} in request.plan.actions
    assert summary["mode"] == "compiled" and summary["pass"] == 1
    assert summary["cases"][0]["verdict"] == "PASS"
    assert not summary.get("report_error"), summary.get("report_error")
    assert report_ok


def test_case_run_compiled_weak_only_is_not_pass():
    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline", expected_text="《手工测算》显示"),
        "https://x.test")
    out, summary, _, _ = _run_compiled_with_fake([case], status="INCONCLUSIVE")
    assert out["status"] == "COMPLETED", out
    assert summary["cases"][0]["verdict"] == "INCONCLUSIVE"
    assert summary["pass"] == 0
    assert summary["cases"][0]["acceptance"]["coverage"] == 0.0
    assert summary["cases"][0]["acceptance"]["results"][0]["source"].startswith("弱·辅助")


def test_case_run_compiled_plan_only_does_not_execute():
    from types import SimpleNamespace as NS
    import scripts.case_run as case_run

    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline\n点击「筛选」",
            expected_text="筛选条件恢复估算名称为「测试」"),
        "https://x.test")
    called = []

    def fake(req):
        called.append(req)
        return {"status": "PASSED", "run_id": req.run_id, "execution": {}}

    original = case_run.run_agent_test
    case_run.run_agent_test = fake
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiled = root / "compiled"
            compiled.mkdir()
            import yaml
            (compiled / "TC06.yaml").write_text(
                yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
            args = NS(cases=str(compiled), url="", workspace=str(root / "ws"),
                      compiled=True, only=None, role="default", risk_policy="read_only",
                      allow_write=False, write_scope="", run_id="r2", max_steps=10,
                      headed=False, no_persist=True, no_session_refresh=True,
                      session=None, plan_only=True, source=None)
            out = case_run.execute(args)
    finally:
        case_run.run_agent_test = original
    assert out["status"] == "PLANNED", out
    assert not called, "plan-only 不应启动执行"
    assert out["coverage"]["total"] == 1


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("ALL PASS")


if __name__ == "__main__":
    main()


# ── v2 复杂控件:cascader / check_cascader / grid_cell ────────────────
def test_cascader_grid_step_mapping_and_validation():
    steps = [
        {"action": "cascader", "target": "类目", "path": ["一级", "二级"]},
        {"action": "check_cascader", "target": "地区", "path": ["浙江", "杭州"]},
        {"action": "grid_cell", "target": "单价", "value": "25", "row": 1},
    ]
    actions = steps_to_actions(steps)
    assert actions == [
        {"action": "cascader", "label": "类目", "path": ["一级", "二级"]},
        {"action": "check_cascader", "label": "地区", "path": ["浙江", "杭州"]},
        {"action": "grid_cell", "column": "单价", "value": "25", "row": 1},
    ]
    assert validate_v2(minimal_case(steps=steps)) == [], validate_v2(minimal_case(steps=steps))


def test_v2_cascader_requires_path_and_grid_requires_value():
    case = minimal_case(steps=[{"action": "cascader", "target": "类目"}])
    assert any("requires non-empty path" in e for e in validate_v2(case)), validate_v2(case)
    case = minimal_case(steps=[{"action": "grid_cell", "target": "单价"}])
    assert any("step grid_cell requires value" in e for e in validate_v2(case)), validate_v2(case)
