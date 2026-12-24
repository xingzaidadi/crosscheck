"""增量 B:可解释 risk_score(P0–P3)与 --top/--min-priority 过滤。

覆盖规划 B1–B4 与 4 条验收:
① 同输入多次运行 risk_score 完全一致;
② 带 level: P3 的用例 priority 保持 P3,risk_priority 另给建议;
③ --top 5 只执行 5 条且是分数最高的 5 条;
④ 不传新参数时 plan 只多出 risk_score/risk_priority 字段,无行为变化。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.case_orchestration import build_case_plans
from core.case_source import RawCase
from core.risk_score import (
    load_risk_config,
    normalize_priority,
    priority_for,
    score_case,
    score_v2_case,
    select_cases,
)
from core.suite_plan import build_suite_plan, classify_case


def _raw(**overrides) -> RawCase:
    base = dict(name="TC01 查询列表", module="基础/查询", tags="",
                steps_text="打开列表页面并查看列表", expected_text="页面显示列表",
                level="")
    base.update(overrides)
    return RawCase(**base)


# ── 1. 确定性 ──────────────────────────────────────────────────────────


def test_same_input_scores_identically_across_runs():
    case = _raw(module="核心/审批", tags="权限, 幂等", level="P1",
                steps_text="提交审批并流转状态，调用 POST /api/submit，查库订单表",
                expected_text="页面显示成功")
    first = score_case(case)
    second = score_case(case)
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        second, ensure_ascii=False, sort_keys=True)
    assert classify_case(case)["risk_score"] == classify_case(case)["risk_score"]


def test_score_has_one_reason_per_factor():
    result = score_case(_raw(steps_text="新增记录，调用 POST /api/save，查库表"))
    assert set(result) == {"score", "priority", "reasons", "factors"}
    assert result["priority"] in {"P0", "P1", "P2", "P3"}
    assert len(result["reasons"]) == 5
    assert set(result["factors"]) == {
        "module_criticality", "complexity", "scenario", "defect_density", "cross_layer"}
    assert all(isinstance(reason, str) and reason for reason in result["reasons"])


# ── 2. 公式因子:模块关键度 × 复杂度 × 场景 × 历史缺陷 × 跨层 ──────────


def test_formula_multiplies_all_five_factors():
    case = _raw(module="核心/审批", tags="权限",
                steps_text="提交审批，流转状态，调用 POST /api/submit，查库表",
                expected_text="成功")
    result = score_case(case, module_criticality={"核心": "high"},
                        defect_history={"核心": 2})
    factors = result["factors"]
    assert factors["module_criticality"]["level"] == "high"
    assert factors["module_criticality"]["multiplier"] == pytest.approx(1.3)
    # write + permission + workflow → 1 + 0.30 + 0.20 + 0.25 = 1.75
    assert factors["complexity"]["multiplier"] == pytest.approx(1.75)
    # 权限场景权重 1.5
    assert factors["scenario"]["type"] == "permission"
    assert factors["scenario"]["multiplier"] == pytest.approx(1.5)
    # 历史缺陷 2 条 → 1 + 0.2
    assert factors["defect_density"]["multiplier"] == pytest.approx(1.2)
    # ui+api+db → 非 ui 层 2 层 → 1 + 0.3
    assert factors["cross_layer"]["multiplier"] == pytest.approx(1.3)
    expected = round(50.0 * 1.3 * 1.75 * 1.5 * 1.2 * 1.3, 2)
    assert result["score"] == expected
    assert result["priority"] == priority_for(expected)


def test_low_medium_high_critical_module_table():
    happy = _raw(steps_text="打开列表页面查看列表", expected_text="页面显示列表")
    scores = {}
    for level in ("low", "medium", "high", "critical"):
        result = score_case(happy, module_criticality={"基础": level})
        scores[level] = result["score"]
    assert scores["low"] < scores["medium"] < scores["high"] < scores["critical"]
    # 中文配置别名同样生效
    assert score_case(happy, module_criticality={"基础": "高"})["score"] == scores["high"]


def test_unknown_criticality_level_is_rejected():
    with pytest.raises(ValueError, match="关键度"):
        score_case(_raw(), module_criticality={"基础": "超关键"})


def test_scenario_type_weights():
    base = dict(module="基础", expected_text="成功")
    happy = score_case(_raw(steps_text="打开列表页面查看列表", **base), module_criticality={})
    negative = score_case(_raw(steps_text="打开列表页面查看列表", tags="negative", **base))
    boundary = score_case(_raw(steps_text="打开列表页面查看列表", tags="boundary", **base))
    permission = score_case(_raw(steps_text="打开列表页面查看列表", tags="permission", **base))
    idempotency = score_case(_raw(steps_text="打开列表页面查看幂等结果", tags="idempotency", **base))
    assert happy["factors"]["scenario"]["type"] == "happy"
    assert negative["factors"]["scenario"]["type"] == "negative"
    assert boundary["factors"]["scenario"]["type"] == "boundary"
    assert permission["factors"]["scenario"]["type"] == "permission"
    assert idempotency["factors"]["scenario"]["type"] == "idempotency"
    assert (happy["score"] < boundary["score"] < idempotency["score"] < negative["score"]
            < permission["score"])


# ── 3. 阈值边界 ────────────────────────────────────────────────────────


@pytest.mark.parametrize("score,expected", [
    (120.0, "P0"), (100.0, "P0"), (99.99, "P1"), (75.0, "P1"),
    (74.99, "P2"), (55.0, "P2"), (54.99, "P3"), (0.0, "P3"),
])
def test_priority_threshold_boundaries(score, expected):
    assert priority_for(score) == expected


def test_custom_thresholds_and_validation():
    assert priority_for(90.0, thresholds={"P0": 90, "P1": 60, "P2": 30}) == "P0"
    with pytest.raises(ValueError, match="P0"):
        priority_for(50.0, thresholds={"P4": 10})
    with pytest.raises(ValueError, match="threshold"):
        priority_for(50.0, thresholds={"P0": 10, "P1": 20, "P2": 30})
    assert score_case(_raw(), thresholds={"P0": 900, "P1": 800, "P2": 700})["priority"] == "P3"


# ── 4. 人工 level 永远优先 ─────────────────────────────────────────────


def test_manual_level_wins_and_risk_priority_is_only_a_suggestion():
    case = _raw(name="TC-W 新建提交", module="核心/审批", level="P3",
                steps_text="提交审批，流转状态，调用 POST /api/submit，查库表",
                expected_text="成功")
    classified = classify_case(case)
    assert classified["priority"] == "P3"
    assert classified["risk_priority"] in {"P0", "P1"}
    assert classified["risk_score"]["priority"] == classified["risk_priority"]

    plan = build_case_plans([case], "https://example.test")[0]
    assert plan.priority == "P3"
    assert plan.risk_priority in {"P0", "P1"}
    assert plan.risk_score["score"] > 100
    data = plan.to_dict()
    assert data["priority"] == "P3"
    assert data["risk_priority"] == plan.risk_priority
    assert data["risk_score"]["reasons"]


def test_without_manual_level_priority_fallback_is_unchanged():
    case = _raw(name="TC02 查看", steps_text="打开列表页面查看", expected_text="页面显示列表")
    tied = classify_case(case)
    assert tied["priority"] == ""
    assert tied["risk_priority"] in {"P0", "P1", "P2", "P3"}
    plan = build_case_plans([case], "https://example.test")[0]
    # 旧行为:无 level 时 priority 仍回落 P2,不因新评分改变
    assert plan.priority == "P2"
    assert plan.risk_priority in {"P0", "P1", "P2", "P3"}


# ── 5. 缺失可选输入时走默认值 ─────────────────────────────────────────


def test_missing_optional_inputs_use_documented_defaults():
    result = score_case(_raw(steps_text="打开列表页面查看列表", expected_text="页面显示列表"))
    factors = result["factors"]
    assert factors["module_criticality"]["level"] == "medium"
    assert factors["module_criticality"]["multiplier"] == pytest.approx(1.0)
    assert "默认" in factors["module_criticality"].get("source", "")
    assert factors["defect_density"]["multiplier"] == pytest.approx(1.0)
    assert factors["defect_density"].get("source") == "default"
    assert any("默认" in reason for reason in result["reasons"])


def test_defect_history_multiplier_is_capped():
    case = _raw(module="基础/查询", steps_text="打开列表页面查看列表")
    assert score_case(case, defect_history={"基础": 1})["factors"]["defect_density"][
        "multiplier"] == pytest.approx(1.1)
    assert score_case(case, defect_history={"基础": 99})["factors"]["defect_density"][
        "multiplier"] == pytest.approx(1.5)
    # 支持按 case_id 精确命中
    assert score_case(case, defect_history={case.case_id: 3})["factors"]["defect_density"][
        "count"] == 3


def test_load_risk_config_defaults_and_file(tmp_path: Path):
    assert load_risk_config(None) == {"module_criticality": {}, "defect_history": {}}
    config = tmp_path / "risk.yaml"
    config.write_text(
        "module_criticality:\n  核心: high\ndefect_history:\n  核心: 4\n", encoding="utf-8")
    loaded = load_risk_config(config)
    assert loaded["module_criticality"] == {"核心": "high"}
    assert loaded["defect_history"] == {"核心": 4}
    with pytest.raises(FileNotFoundError):
        load_risk_config(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_risk_config(bad)


# ── 6. select_cases:--top / --min-priority ────────────────────────────


def _sample_cases():
    cases = [
        _raw(name="TC-A 查看", module="基础/查询", steps_text="打开列表页面查看列表"),
        _raw(name="TC-B 边界", module="基础/查询", tags="boundary",
             steps_text="打开列表页面查看列表"),
        _raw(name="TC-C 写", module="基础/查询",
             steps_text="新增记录，调用 POST /api/save，查库表"),
        _raw(name="TC-D 权限", module="基础/查询", tags="permission",
             steps_text="切换角色查看权限页面"),
        _raw(name="TC-E 写审批", module="核心/审批", level="P3",
             steps_text="提交审批，流转状态，调用 POST /api/submit，查库表"),
        _raw(name="TC-F 幂等", module="基础/查询", tags="idempotency",
             steps_text="重复提交保存"),
        _raw(name="TC-G 负向", module="基础/查询", tags="negative",
             steps_text="打开列表页面查看"),
        _raw(name="TC-H 混合", module="核心/审批",
             steps_text="提交审批，调用 POST /api/submit，查库表"),
    ]
    scores = [classify_case(case)["risk_score"] for case in cases]
    return cases, scores


def test_top_selects_highest_scores_and_keeps_original_order():
    cases, scores = _sample_cases()
    selected = select_cases(cases, scores, top=5)
    ranked = sorted(range(len(cases)), key=lambda i: (-scores[i]["score"], i))[:5]
    assert {case.name for case in selected} == {cases[i].name for i in ranked}
    assert [case.name for case in selected] == [
        case.name for i, case in enumerate(cases) if i in set(ranked)]
    assert [scores[i]["score"] for i in ranked] == sorted(
        (item["score"] for item in scores), reverse=True)[:5]
    threshold = sorted((item["score"] for item in scores), reverse=True)[4]
    assert all(scores[cases.index(case)]["score"] >= threshold for case in selected)


def test_top_ties_are_stable_and_keep_input_order():
    cases = [_raw(name=f"TC-{i} 查看", module="基础/查询",
                  steps_text="打开列表页面查看列表") for i in range(4)]
    scores = [classify_case(case)["risk_score"] for case in cases]
    assert [case.name for case in select_cases(cases, scores, top=2)] == [
        "TC-0 查看", "TC-1 查看"]


def test_min_priority_filters_by_effective_priority_manual_level_wins():
    cases, scores = _sample_cases()
    kept = select_cases(cases, scores, min_priority="P1")
    # 人工 level=P3 的 TC-E 即使分数很高也被 min-priority P1 排除(人工优先)
    names = [case.name for case in kept]
    assert "TC-E 写审批" not in names
    for index, case in enumerate(cases):
        if case.name in names:
            effective = normalize_priority(case.level) or scores[index]["priority"]
            assert effective in {"P0", "P1"}
    assert "TC-E 写审批" in [case.name for case in select_cases(
        cases, scores, min_priority="P3")]


def test_invalid_filter_arguments_raise_value_error():
    cases, scores = _sample_cases()
    with pytest.raises(ValueError, match="top"):
        select_cases(cases, scores, top=0)
    with pytest.raises(ValueError, match="top"):
        select_cases(cases, scores, top="5")
    with pytest.raises(ValueError, match="min-priority"):
        select_cases(cases, scores, min_priority="PX")


# ── 7. 规划入口接入:suite_plan / case_orchestration ───────────────────


def test_classify_and_suite_plan_only_add_risk_fields():
    case = RawCase(name="TC01 查询", level="P1", module="基础/查询",
                   steps_text="打开列表页面查看", expected_text="页面显示列表")
    classified = classify_case(case)
    legacy = {"case_id", "title", "module", "priority", "intents",
              "required_layers", "three_layer_required"}
    assert set(classified) == legacy | {"risk_score", "risk_priority"}
    assert classified["priority"] == "P1"
    assert classified["required_layers"] == ["ui"]

    plan = build_suite_plan([case], [], "cases.xlsx")
    assert plan["total"] == 1
    row = plan["cases"][0]
    assert row["priority"] == "P1"
    assert row["risk_priority"] in {"P0", "P1", "P2", "P3"}
    assert row["risk_score"]["score"] >= 0


def test_build_suite_plan_supports_top_and_min_priority_and_config():
    cases = [
        _raw(name="TC01 查看", module="基础/查询", steps_text="打开列表页面查看"),
        _raw(name="TC02 写", module="核心/审批",
             steps_text="提交审批，调用 POST /api/submit，查库表"),
        _raw(name="TC03 权限", module="基础/查询", tags="permission",
             steps_text="切换角色查看权限页面"),
    ]
    plan = build_suite_plan(cases, [], "cases.xlsx", top=1,
                            module_criticality={"核心": "critical"})
    assert plan["total"] == 1
    assert plan["cases"][0]["case_id"] == "TC02"
    filtered = build_suite_plan(cases, [], "cases.xlsx", min_priority="P1",
                                module_criticality={"核心": "critical"})
    assert {row["case_id"] for row in filtered["cases"]} == {"TC02", "TC03"}


def test_build_case_plans_supports_top_and_min_priority():
    cases = [
        _raw(name="TC01 查看", module="基础/查询", steps_text="打开列表页面查看",
             expected_text="页面显示列表"),
        _raw(name="TC02 写", module="核心/审批", expected_text="提交成功",
             steps_text="提交审批，调用 POST /api/submit，查库表"),
        _raw(name="TC03 权限", module="基础/查询", tags="permission",
             steps_text="切换角色查看权限页面", expected_text="无权限提示"),
    ]
    plans = build_case_plans(cases, "https://example.test", top=1)
    assert [plan.case_id for plan in plans] == ["TC02"]
    plans = build_case_plans(cases, "https://example.test", min_priority="P1",
                             module_criticality={"核心": "critical"})
    assert {plan.case_id for plan in plans} == {"TC02", "TC03"}


# ── 8. compiled v2 用例评分 ────────────────────────────────────────────


def test_score_v2_case_is_deterministic_and_uses_risk_and_layers():
    case = {
        "case_id": "TC-V2", "title": "提交审批", "module": "核心/审批",
        "risk": "write", "write_risk": True, "level": "P3",
        "steps": [{"action": "click", "target": "提交"}],
        "oracles": [{"proof": "db", "operator": "equals", "expected": 1}],
    }
    first = score_v2_case(case)
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        score_v2_case(case), ensure_ascii=False, sort_keys=True)
    assert first["factors"]["complexity"]["write"] is True
    assert first["factors"]["cross_layer"]["layers"] == ["api", "db"] or \
        "db" in first["factors"]["cross_layer"]["layers"]
    assert first["priority"] in {"P0", "P1"}
    # 编译用例的 risk_score 也带建议优先级;人工 level 仍由调用方保留
    assert first["priority"] == priority_for(first["score"])


# ── 9. CLI 入口:case_run --top / --min-priority / --risk-config ───────


def _case_run_args(tmp_path: Path, **overrides) -> argparse.Namespace:
    base = dict(
        cases=str(tmp_path / "cases.csv"), url="https://example.test/list",
        workspace=str(tmp_path / "ws"), compiled=False, source=None, only=None,
        role="default", risk_policy="read_only", allow_write=False, write_scope="",
        allow_destructive=False, run_id="r1", max_steps=10, headed=False,
        no_persist=True, no_session_refresh=True, interactive_login=True,
        plan_only=True, confirmations=None, session=None, ui_only=False,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _write_cases(path: Path) -> None:
    path.write_text(
        "name,level,module,tags,steps_text,expected_text\n"
        "TC01 查看,P3,基础/查询,,打开列表页面查看列表,页面显示列表\n"
        "TC02 写,,核心/审批,,提交审批并调用 POST /api/submit 查库表,提交成功\n"
        "TC03 权限,P1,基础/查询,permission,切换角色查看权限页面,显示无权限\n"
        "TC04 负向,,基础/查询,negative,打开列表页面查看异常提示,提示错误\n", encoding="utf-8")


def test_case_run_plan_only_adds_risk_fields_without_changing_behavior(tmp_path: Path):
    import scripts.case_run as case_run

    cases = tmp_path / "cases.csv"
    _write_cases(cases)
    result = case_run.execute(_case_run_args(tmp_path))
    assert result["status"] == "PLANNED"
    payload = json.loads((Path(result["report_dir"]) / "case_plan.json").read_text(
        encoding="utf-8"))
    assert len(payload["cases"]) == 4
    by_id = {row["case_id"]: row for row in payload["cases"]}
    # 人工 level 优先:TC01 level=P3 保持 P3,risk_priority 另给建议
    assert by_id["TC01"]["priority"] == "P3"
    assert by_id["TC01"]["risk_priority"] in {"P0", "P1", "P2", "P3"}
    # 无 level 仍保持旧回落 P2
    assert by_id["TC02"]["priority"] == "P2"
    for row in payload["cases"]:
        assert set(row["risk_score"]) == {"score", "priority", "reasons", "factors"}
        assert row["risk_priority"] == row["risk_score"]["priority"]
    assert result["coverage"]["case_count"] == 4


def test_case_run_top_and_min_priority_filter_before_plan(tmp_path: Path):
    import scripts.case_run as case_run

    cases = tmp_path / "cases.csv"
    _write_cases(cases)
    result = case_run.execute(_case_run_args(tmp_path, top=2, run_id="top2"))
    payload = json.loads((Path(result["report_dir"]) / "case_plan.json").read_text(
        encoding="utf-8"))
    assert len(payload["cases"]) == 2
    scores = {row["case_id"]: row["risk_score"]["score"] for row in payload["cases"]}
    # 未选中的两条分数都不高于选中项
    full = case_run.execute(_case_run_args(tmp_path, run_id="full"))
    full_rows = json.loads((Path(full["report_dir"]) / "case_plan.json").read_text(
        encoding="utf-8"))["cases"]
    full_scores = sorted((row["risk_score"]["score"] for row in full_rows), reverse=True)
    assert sorted(scores.values(), reverse=True) == full_scores[:2]

    only_p1 = case_run.execute(_case_run_args(tmp_path, min_priority="P1", run_id="p1"))
    kept = json.loads((Path(only_p1["report_dir"]) / "case_plan.json").read_text(
        encoding="utf-8"))["cases"]
    kept_ids = {row["case_id"] for row in kept}
    # TC01 人工 P3 被 min-priority P1 排除;其余按有效优先级过滤
    assert "TC01" not in kept_ids
    assert kept_ids <= {"TC02", "TC03", "TC04"}
    for row in kept:
        effective = row["priority"] if row["priority"] in {"P0", "P1"} else row["risk_priority"]
        assert effective in {"P0", "P1"}


def test_case_run_risk_config_file_drives_module_criticality(tmp_path: Path):
    import scripts.case_run as case_run

    cases = tmp_path / "cases.csv"
    cases.write_text(
        "name,module,steps_text,expected_text\n"
        "TC01 查看,基础/查询,打开列表页面查看列表,页面显示列表\n",
        encoding="utf-8")
    config = tmp_path / "risk.yaml"
    config.write_text(
        "module_criticality:\n  基础: critical\ndefect_history:\n  基础: 3\n", encoding="utf-8")
    result = case_run.execute(_case_run_args(tmp_path, risk_config=str(config)))
    payload = json.loads((Path(result["report_dir"]) / "case_plan.json").read_text(
        encoding="utf-8"))
    risk = payload["cases"][0]["risk_score"]
    assert risk["factors"]["module_criticality"]["level"] == "critical"
    assert risk["factors"]["defect_density"]["count"] == 3
