"""预期台账:业务用例的每条预期都必须有去向,未覆盖项折算成通用能力需求。"""
import csv
from pathlib import Path

from core.case_execution import to_report_case
from core.expectation_ledger import (
    aggregate_expectation_ledgers,
    build_expectation_ledger,
    classify_expectation,
    split_expectations,
)


def case_with(expected: str, oracles: list[dict], case_id: str = "TC-LEDGER") -> dict:
    return {
        "schema_version": 2,
        "case_id": case_id,
        "title": "台账用例",
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": oracles,
        "issues": [],
        "risk": "read_only",
        "source": {"steps": "", "expected": expected},
    }


def ui_oracle(source: str, *, operator: str = "equals", kind: str = "field_value_equals") -> dict:
    return {"id": "A-001", "proof": "ui", "operator": operator, "strength": "L2",
            "kind": kind, "source": source,
            "exec": {"kind": kind, "value": "x", "expected": True}}


def layer_oracle(source: str, *, proof: str, kind: str) -> dict:
    return {"id": "A-002", "proof": proof, "operator": "exists", "strength": "L3",
            "kind": kind, "source": source, "exec": {"kind": kind}}


def manual_oracle(source: str) -> dict:
    return {"id": "A-003", "proof": "manual", "operator": "exists", "strength": "L1",
            "expected": True, "source": source}


def test_split_expectations_strips_step_numbers_and_blank_lines():
    text = "1. 状态变为已完成\n\n- 金额等于 10\n  2) 提示“必填”\n"
    assert split_expectations(text) == ["状态变为已完成", "金额等于 10", "提示“必填”"]


def test_classifier_maps_to_generic_capabilities():
    assert classify_expectation("提示“请选择数据”")["class"] == "validation_prompt"
    assert classify_expectation("按钮置灰不可点击")["class"] == "control_state"
    assert classify_expectation("金额等于单价×数量，保留2位小数")["class"] == "numeric_formula"
    assert classify_expectation("页面展示第2页，每页10条")["class"] == "paging"
    assert classify_expectation("审核通过后状态变为已完成")["class"] == "state_flow"
    assert classify_expectation("随便一句无法归类的话")["class"] == "other"


def test_ledger_puts_every_expectation_in_exactly_one_bucket():
    expected = "\n".join([
        "1. 审批状态变为 APPROVED",
        "2. POST /api/x 调用成功",
        "3. 《手工测算》显示",
        "4. 提示“保存成功”",
        "5. 置灰不可编辑",
    ])
    ledger = build_expectation_ledger(case_with(expected, [
        ui_oracle("审批状态变为 APPROVED"),
        layer_oracle("POST /api/x 调用成功", proof="api", kind="api_request"),
        ui_oracle("《手工测算》显示", operator="exists", kind="visibility"),
        manual_oracle("提示“保存成功”"),
    ]))

    assert ledger["total"] == 5
    assert ledger["by_status"] == {"strict": 1, "cross_layer": 1, "weak": 1,
                                   "manual": 1, "unmatched": 1}
    assert ledger["covered"] == 4          # 有人管(含弱/人工)
    assert ledger["judgeable"] == 2        # 严格 + 跨层 typed
    assert ledger["unresolved"] == 2       # 人工 + 完全没断言
    assert ledger["coverage"] == 0.8
    assert ledger["strict_coverage"] == 0.4
    assert {item["class"] for item in ledger["capability_demand"]} == {
        "display_format", "validation_prompt", "control_state"}
    assert len(ledger["rows"]) == 5


def test_observed_layer_oracle_is_not_counted_as_judgeable():
    ledger = build_expectation_ledger(case_with(
        "返回数据按筛选条件过滤",
        [layer_oracle("返回数据按筛选条件过滤", proof="api", kind="api_observed")]))
    assert ledger["by_status"] == {"observed": 1}
    assert ledger["judgeable"] == 0
    assert ledger["unresolved"] == 0  # 已路由,缺预期值由 NEEDS_CONFIG 承担


def test_ledger_without_expectations_reports_none_not_zero():
    ledger = build_expectation_ledger({"case_id": "TC0", "source": {}, "oracles": []})
    assert ledger["total"] == 0
    assert ledger["coverage"] is None
    assert ledger["strict_coverage"] is None
    assert ledger["capability_demand"] == []


def test_aggregate_sums_cases_and_ranks_capability_demand():
    first = build_expectation_ledger(case_with(
        "提示“请选择数据”\n状态变为已完成", [], case_id="TC1"))
    second = build_expectation_ledger(case_with(
        "提示“请输入名称”\n《手工测算》显示", [], case_id="TC2"))
    summary = aggregate_expectation_ledgers([first, second])

    assert summary["cases"] == 2
    assert summary["total"] == 4
    assert summary["covered"] == 0
    assert summary["unresolved"] == 4
    assert summary["coverage"] == 0.0
    demand = {item["class"]: item["count"] for item in summary["capability_demand"]}
    assert demand["validation_prompt"] == 2
    assert demand["state_flow"] == 1
    assert demand["display_format"] == 1
    # 能力需求带状态分解:补了弱断言后仍能看清还剩多少条完全没断言。
    prompt = next(item for item in summary["capability_demand"]
                  if item["class"] == "validation_prompt")
    assert prompt["by_status"] == {"unmatched": 2}


def test_report_case_surfaces_unresolved_expectations_without_changing_gate_coverage():
    expected = "提示“请选择数据”\n审批状态变为 APPROVED"
    case = case_with(expected, [
        ui_oracle("审批状态变为 APPROVED"),
        manual_oracle("提示“请选择数据”"),
    ])
    result = {"status": "PASSED",
              "execution": {"status": "PASSED",
                            "assertions": [{"passed": True, "gating": True}]}}

    item = to_report_case(case, result)
    acceptance = item["acceptance"]

    # 门禁覆盖率语义不变:至少一条严格断言通过。
    assert acceptance["coverage"] == 1.0
    assert acceptance["expectation_coverage"] == 1.0
    assert acceptance["strict_coverage"] == 0.5
    assert acceptance["expectations"]["total"] == 2
    assert acceptance["unresolved"] == ["提示“请选择数据”"]
    assert acceptance["capability_demand"][0]["class"] == "validation_prompt"
    assert acceptance["capability_demand"][0]["status"] == "manual"


def test_prompt_line_now_has_executable_validation_message():
    """能力闭环示例:校验提示已严格化为 equals(整段文案相等),台账记 strict。"""
    from types import SimpleNamespace

    from core.case_compile import compile_case

    raw = SimpleNamespace(name="TC9-提示", case_id="TC9", preconditions="",
                          steps_text="1. 打开页面",
                          expected_text="1. 提示“请先选择数据”\n2. 按钮“重试”不出现",
                          module="列表")
    case, _ = compile_case(raw, "https://x.test")

    message = next(o for o in case["oracles"]
                   if (o.get("exec") or {}).get("kind") == "validation_message")
    assert message["exec"]["value"] == "请先选择数据"
    assert message["operator"] == "equals" and message["strength"] == "L1"

    ledger = build_expectation_ledger(case)
    row = next(item for item in ledger["rows"] if "请先选择数据" in item["line"])
    assert row["status"] == "strict"
    assert row["kinds"] == ["validation_message"]


def test_compile_report_counts_every_expectation(tmp_path: Path):
    from scripts import case_compile

    cases_file = tmp_path / "cases.csv"
    with open(cases_file, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["用例名称", "步骤描述", "预期结果"])
        writer.writerow(["TC01-提示与状态", "1. 打开预算列表",
                         "1. 提示“请选择数据”\n2. 提交后状态变为 APPROVED"])
    report = case_compile.run(cases_file, "https://x.test",
                              tmp_path / "out", tmp_path / "compiled")

    expectations = report["expectations"]
    assert expectations["total"] == 2
    assert expectations["covered"] == 2
    assert expectations["judgeable"] == 2      # 提示语已严格化为 equals;状态是跨层 typed
    assert expectations["unresolved"] == 0
    assert expectations["coverage"] == 1.0
    assert report["cases"][0]["expectation_total"] == 2
    assert report["cases"][0]["expectation_unresolved"] == 0
    demand = {item["class"]: item for item in expectations["capability_demand"]}
    assert "validation_prompt" not in demand  # 提示语已是严格断言,不再计入能力缺口


def test_report_renders_expectation_ledger_and_capability_demand(tmp_path: Path):
    import json

    from scripts.render_ui_report import render_summary

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    summary = {
        "run_id": "ledger-test",
        "cases": [{
            "case_id": "TC1", "title": "台账", "verdict": "INCONCLUSIVE",
            "execution": {"technical_verdict": "PASS", "actions_replayed": []},
            "acceptance": {
                "verdict": "INCONCLUSIVE", "coverage": 0.0,
                "results": [], "unresolved": ["提示“请选择数据”"],
                "expectations": {"total": 2, "covered": 1, "judgeable": 1,
                                 "unresolved": 1},
                "capability_demand": [{
                    "line": "提示“请选择数据”", "status": "unmatched",
                    "class": "validation_prompt", "label": "校验提示/报错文案",
                    "suggestion": "validation_message 断言:触发后读取提示并比对",
                }],
            },
            "evidence": {},
        }],
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False),
                                          encoding="utf-8")

    report = render_summary(run_dir).read_text(encoding="utf-8")

    assert "预期台账（框架能力缺口）" in report
    assert "预期覆盖 1/2" in report and "可判定 1" in report
    assert "提示“请选择数据”" in report
    assert "校验提示/报错文案" in report and "validation_message" in report


# ── A1 台账归一:编码/空白差异可匹配,语义差异仍不可判定 ─────────────────


def test_key_collapses_width_and_invisible_characters():
    from core.expectation_ledger import _key

    assert _key("ＵＡＴ０３７ 导出") == _key("UAT037 导出")
    assert _key("导出　18 列") == _key("导出 18 列")
    assert _key("状态​变为⁠完­成") == _key("状态变为完成")
    # 归一化不做语义模糊:改一个词仍是不同的键。
    assert _key("状态变为完成") != _key("状态变为已完成")


def test_ledger_matches_full_width_and_whitespace_variants():
    expected = "１． 导出文件包含 18 列表头"
    ledger = build_expectation_ledger(case_with(expected, [
        ui_oracle("导出文件包含 18 列表头"),
    ], case_id="TC-NORM"))
    assert ledger["rows"][0]["status"] == "strict"
    assert ledger["unresolved"] == 0


def test_ledger_still_rejects_semantic_differences():
    expected = "导出文件包含 18 列表头"
    ledger = build_expectation_ledger(case_with(expected, [
        ui_oracle("导出文件包含 19 列表头"),
    ], case_id="TC-DIFF"))
    assert ledger["rows"][0]["status"] == "unmatched"


def test_source_expected_map_overrides_to_oracle_id():
    case = case_with("1. 表头完整", [ui_oracle("页面显示导出按钮")], case_id="TC-MAP")
    case["source"]["expected_map"] = {"表头完整": "A-001"}
    ledger = build_expectation_ledger(case)
    assert ledger["rows"][0]["status"] == "strict"
    assert ledger["rows"][0]["oracle_ids"] == ["A-001"]


def test_source_expected_map_can_point_to_oracle_source_text():
    case = case_with("表头完整", [ui_oracle("页面显示导出按钮")], case_id="TC-MAP2")
    case["source"]["expected_map"] = {"表头完整": "页面显示导出按钮"}
    ledger = build_expectation_ledger(case)
    assert ledger["rows"][0]["status"] == "strict"
