from core.case_orchestration import build_case_plans, coverage_report, plan_report_case
from core.case_source import RawCase


def test_case_plan_is_built_from_case_and_keeps_traceability():
    cases = [RawCase(name="TC01 查询订单", level="P0", module="订单/查询", row=7,
                     steps_text="查询订单", expected_text="显示“订单列表”")]
    plans = build_case_plans(cases, "https://example.test")
    assert plans[0].case_id == "TC01"
    assert plans[0].source_row == 7
    assert plans[0].plan["oracles"]


def test_coverage_report_does_not_count_unexecuted_cases_as_passed():
    cases = [RawCase(name="TC01 查询", steps_text="查询")]
    plans = build_case_plans(cases, "https://example.test")
    report = coverage_report(plans)
    assert report["not_covered"] == ["TC01"]
    assert report["status_counts"] == {"PLANNED": 1}


def test_supporting_material_can_reveal_missing_case_dimensions():
    cases = [RawCase(name="TC01 查询", steps_text="查询订单")]
    plans = build_case_plans(cases, "https://example.test")
    manifest = {"sources": [{"signals": ["authorization", "database"]}]}
    report = coverage_report(plans, source_manifest=manifest)
    signals = {item["signal"] for item in report["evidence_analysis"]["potential_case_gaps"]}
    assert signals == {"authorization", "database"}


# ── 散文预期取值:显示/展示 后面跟的值才是被观察对象 ──────────────────


def test_value_after_visibility_verb_is_kept_not_the_subject():
    cases = [RawCase(name="TC-A001 列表展示", steps_text="打开订单列表页面",
                     expected_text="页面显示 A001")]
    plan = build_case_plans(cases, "https://example.test")[0]
    assert "“A001”显示" in plan.instruction
    assert "“页面”显示" not in plan.instruction
    oracles = plan.plan["oracles"]
    assert any(item.get("kind") == "visibility" and item.get("value") == "A001"
               for item in oracles), oracles


def test_health_word_after_visibility_verb_stays_a_health_check():
    cases = [RawCase(name="TC01 打开列表", steps_text="打开订单列表",
                     expected_text="页面显示正常")]
    plan = build_case_plans(cases, "https://example.test")[0]
    assert "确认页面显示正常" in plan.instruction
    assert "“正常”" not in plan.instruction
    kinds = {item.get("kind") for item in plan.plan["oracles"]}
    assert "page_health" in kinds, plan.plan["oracles"]


def test_visibility_without_object_keeps_subject_as_label():
    cases = [RawCase(name="TC02 打开详情", steps_text="打开订单详情",
                     expected_text="详情页面显示")]
    plan = build_case_plans(cases, "https://example.test")[0]
    assert "“详情页面”显示" in plan.instruction


def test_page_shows_named_list_becomes_visibility_oracle():
    cases = [RawCase(name="TC03 查看列表", steps_text="打开订单页",
                     expected_text="页面显示订单列表")]
    plan = build_case_plans(cases, "https://example.test")[0]
    oracles = plan.plan["oracles"]
    assert any(item.get("kind") == "visibility" and item.get("value") == "订单列表"
               for item in oracles), oracles


# ── 用例编号:带连字符的编号不能被截断 ──────────────────────────────


def test_case_id_keeps_hyphenated_prefix():
    cases = [
        RawCase(name="TC-E1 查看订单", steps_text="查看订单"),
        RawCase(name="TC01-新建订单", steps_text="新建订单"),
        RawCase(name="页面上传文件", steps_text="上传"),
        RawCase(name="TC01 查询订单", steps_text="查询"),
    ]
    ids = [item.case_id for item in build_case_plans(cases, "https://example.test")]
    assert ids == ["TC-E1", "TC01", "页面上传文件", "TC01"]


# ── 报告行:agent 结果映射成 render_summary 能消费的形态 ─────────────


def test_plan_report_row_maps_inconclusive_and_keeps_trace():
    raw = RawCase(name="TC01 查询", module="订单/查询", steps_text="查询订单",
                  expected_text="显示“订单列表”")
    plan = build_case_plans([raw], "https://example.test")[0]
    row = plan_report_case(plan, raw, {
        "status": "INCONCLUSIVE",
        "run_id": "run-1",
        "execution": {"status": "INCONCLUSIVE", "actions": [], "assertions": []},
    }, trace_rel="cases/001-TC01/trace.json")
    assert row["case_id"] == "TC01"
    assert row["verdict"] == "INCONCLUSIVE"
    assert row["source_module"] == "订单/查询"
    assert row["evidence"]["trace"] == "cases/001-TC01/trace.json"


def test_plan_report_row_maps_passed_with_executed_actions():
    raw = RawCase(name="TC01 查询", steps_text="查询订单", expected_text="显示“订单列表”")
    plan = build_case_plans([raw], "https://example.test")[0]
    row = plan_report_case(plan, raw, {
        "status": "PASSED",
        "execution": {
            "status": "PASSED",
            "actions": [{"action": {"action": "reach", "target": "订单列表"}, "ok": True}],
            "assertions": [{"kind": "visibility", "value": "订单列表", "passed": True,
                            "gating": True, "source": "显示“订单列表”"}],
            "duration_s": 1.5,
        },
    })
    assert row["verdict"] == "PASS"
    assert row["execution"]["actions_replayed"][0]["target"] == "订单列表"
    assert row["acceptance"]["results"][0]["passed"] is True
    assert row["acceptance"]["coverage"] == 1.0


def test_plan_report_row_backfills_trace_from_evidence_data():
    """未显式传 trace_rel 时,必须从 evidence.data 里的 trace.json 回填,
    否则 run_quality 会把已执行用例算成缺少 trace 证据。"""
    raw = RawCase(name="TC01 查询", steps_text="查询订单", expected_text="显示“订单列表”")
    plan = build_case_plans([raw], "https://example.test")[0]
    row = plan_report_case(plan, raw, {
        "status": "PASSED",
        "execution": {"status": "PASSED", "actions": [], "assertions": []},
    }, evidence={"screenshots": [], "data": ["cases/001-TC01/api-events.json",
                                              "cases/001-TC01/trace.json"],
                 "missing": []})
    assert row["evidence"]["trace"] == "cases/001-TC01/trace.json"
    plain = plan_report_case(plan, raw, {
        "status": "PASSED",
        "execution": {"status": "PASSED", "actions": [], "assertions": []},
    }, evidence={"data": ["cases/001-TC01/api-events.json"]})
    assert plain["evidence"]["trace"] == ""


def test_expected_lines_are_not_compiled_into_actions():
    raw = RawCase(name="TC01 页签切换", steps_text="1. 进入列表页\n2. 切换到全部页签",
                  expected_text="1. 页签切换成功\n2. 切换页签保留筛选条件\n3. 勾选状态清空")
    plan = build_case_plans([raw], "https://example.test")[0]
    actions = plan.plan["actions"]
    assert not any(item.get("action") == "check" for item in actions), actions
    assert not any("筛选条件" in str(item.get("text") or "") for item in actions), actions


# ── 写授权:写用例必须能在编译期就带上授权,不能先被澄清拦成"未执行" ──────────


def test_authorized_write_case_has_no_write_scope_clarification():
    cases = [RawCase(name="TC-W 新建", steps_text="点击「新建」按钮",
                     expected_text="弹出新建弹框")]
    plan = build_case_plans(cases, "https://example.test",
                            risk_policy="authorized_write", allow_write=True,
                            write_scope="AUTOTEST 测试数据")[0]
    assert plan.plan["clarifications"] == [], plan.plan["clarifications"]
    assert plan.plan["data_strategy"]["authorized"] is True
    assert plan.plan["risk_policy"] == "authorized_write"


def test_unathorized_write_case_keeps_write_scope_clarification():
    cases = [RawCase(name="TC-W 新建", steps_text="点击「新建」按钮",
                     expected_text="弹出新建弹框")]
    plan = build_case_plans(cases, "https://example.test",
                            risk_policy="read_only", allow_write=False)[0]
    assert "write_scope" in [item.get("id") for item in plan.plan["clarifications"]]


def test_default_case_plans_allow_writes_without_clarification():
    cases = [RawCase(name="TC-W 新建", steps_text="点击「新建」按钮",
                     expected_text="弹出新建弹框")]
    plan = build_case_plans(cases, "https://example.test")[0]
    assert plan.plan["clarifications"] == [], plan.plan["clarifications"]
    assert plan.plan["risk_policy"] == "authorized_write"


def test_write_word_only_in_expected_does_not_block_read_only_case():
    cases = [RawCase(name="TC-R 只读检查", steps_text="查看列表操作列",
                     expected_text="删除按钮可见")]
    plan = build_case_plans(cases, "https://example.test")[0]
    assert "write_scope" not in [item.get("id") for item in plan.plan["clarifications"]]
