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
        # 多段 page 步骤必须按序真实导航(否则断言会落在第一页上)。
        {"action": "goto", "url": "https://x.test/list"},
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


def test_page_step_becomes_ordered_goto():
    actions = steps_to_actions([{"action": "page", "target": "https://x.test/a"}])
    assert actions == [{"action": "goto", "url": "https://x.test/a"}]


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
    # 文件内容算子带明确预期值,同样可以单独判绿;sheet_exists/columns_contains
    # 只证明"存在/出现",不作门禁。
    assert STRICT_OPERATORS == {"equals", "not_equals", "matches", "gte", "lte", "in",
                                "columns_equals", "columns_count_equals",
                                "rows_equals", "rows_equals_page_total",
                                "cell_equals"}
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


def _api_field_case(exec_shape):
    return minimal_case(oracles=[{
        "id": "api-1", "subject": "订单总数", "operator": "equals",
        "expected": 3, "proof": "api", "source": "接口返回总数",
        "exec": exec_shape,
    }])


def test_validate_v2_rejects_api_field_using_path_as_interface_scope():
    """api_field 的 path 是 JSON 字段路径;接口范围写成 path 会在执行期变成
    INCONCLUSIVE,必须在校验期就拒绝并指出正确写法。"""
    case = _api_field_case({"kind": "api_field", "method": "GET",
                            "path": "/api/orders", "field_path": "total", "value": 3})
    errors = validate_v2(case)
    assert errors, "api_field 用 path 声明接口范围必须在校验期拒绝"
    assert any("api_field" in e and "path_template" in e and "field_path" in e
               for e in errors), errors


def test_validate_v2_accepts_api_field_with_path_template_and_field_path():
    case = _api_field_case({"kind": "api_field", "method": "GET",
                            "path_template": "/api/orders", "field_path": "total",
                            "value": 3})
    assert validate_v2(case) == []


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


def test_steps_support_search_select_and_click_role():
    """供应商风险：风险类型是搜索型选择器；行内“状态履历”与表头同名，
    必须带 role=button 才能点中行内按钮而不是表头。"""
    actions = steps_to_actions([
        {"action": "search_select", "target": "风险类型", "value": "财务风险"},
        {"action": "click", "target": "状态履历", "role": "button"},
        {"action": "click", "target": "查询"},
    ])
    assert actions == [
        {"action": "search_select", "label": "风险类型", "value": "财务风险"},
        {"action": "click", "text": "状态履历", "role": "button"},
        {"action": "click", "text": "查询"},
    ]
    errors = validate_v2(minimal_case(steps=[
        {"action": "search_select", "target": "风险类型", "value": "财务风险"},
    ]))
    assert not [e for e in errors if "search_select" in e], errors


def test_ui_oracle_expected_survives_exec_flat():
    """v2 只写顶层 expected 时,扁平化 exec 也要带上;否则 dialog_open 等按默认值
    判定,把“弹框已关闭”误判成失败。"""
    plan = oracle_to_plan_oracle({
        "id": "o1", "proof": "ui", "source": "弹框已关闭",
        "exec": {"kind": "dialog_open", "value": "dialog"},
        "expected": False,
    })
    assert plan["expected"] is False
    plan = oracle_to_plan_oracle({
        "id": "o2", "proof": "ui", "source": "回到第 1 页",
        "exec": {"kind": "pagination_page", "value": "1"},
        "expected": True,
    })
    assert plan["expected"] is True
