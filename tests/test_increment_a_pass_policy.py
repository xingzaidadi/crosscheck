"""增量 A `pass_policy`:自定义成功规则 + PARTIAL_PASS。

固定口径:
- 不写 `pass_policy` 时输出与旧版逐字段一致(不新增 met/unmet 字段);
- `all` = 现行为(默认);`any` = 至少 1 条 gating 严格/跨层断言通过;
  `weighted` = 通过权重 / 可判定权重 >= threshold 且 critical 全通过;
- hard 约束不变:cleanup FAILED/残留 → FAIL;清理未验证 → INCONCLUSIVE;
  零可判定断言/仅弱断言 → INCONCLUSIVE(PARTIAL_PASS 永不出现);
- PARTIAL_PASS 必带 met_items / unmet_items;报告能看到达标/未达标清单。
"""
from __future__ import annotations

import json

import pytest

from core.acceptance_gate import evaluate_acceptance, normalize_pass_policy
from core.case_v2 import validate_v2
from core.run_quality import score_run
from core.suite_acceptance import evaluate_suite_acceptance

LEGACY_KEYS = {
    "verdict", "promoted", "reason", "risk", "policy", "min_judgeable",
    "expectations", "judgeable", "judgeable_ratio", "passed", "failed",
    "pending", "ignored", "rows",
}


def _oracle(oid, line, *, proof="ui", operator="equals", kind="field_value_equals"):
    return {"id": oid, "proof": proof, "operator": operator, "kind": kind,
            "source": line, "exec": {"kind": kind, "value": "x", "expected": True}}


def _case(lines, oracles, *, risk="read_only", pass_policy=None, cleanup=None):
    case = {
        "schema_version": 2,
        "case_id": "TC-POLICY",
        "title": "成功规则用例",
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": oracles,
        "issues": [],
        "risk": risk,
        "source": {"steps": "", "expected": "\n".join(lines)},
    }
    if pass_policy is not None:
        case["pass_policy"] = pass_policy
    if cleanup is not None:
        case["cleanup"] = cleanup
    return case


def _result(status, assertions=(), layers=None, cleanup=None):
    result = {"status": status,
              "execution": {"status": status, "assertions": list(assertions)},
              "layers": layers or {}}
    if cleanup is not None:
        result["cleanup"] = cleanup
    return result


def _ui(oid, line, passed=True, gating=True):
    return {"v2_id": oid, "source": line, "passed": passed, "gating": gating}


def _api(oid, line, status="PASSED"):
    return {"id": oid, "source": line, "status": status, "proof": "api"}


def _write_cleanup(status="PASSED", residue=0):
    return {"status": status, "residue": residue, "marker": "m", "targets": []}


# ───────────────────── 默认(不写 pass_policy)逐字节兼容 ─────────────────────


def test_absent_pass_policy_keeps_legacy_output_shape():
    line = "列表显示 1 行"
    case = _case([line], [_oracle("A-1", line)])
    result = _result("PASSED", [_ui("A-1", line)])
    gate = evaluate_acceptance(case, result)
    assert set(gate) == LEGACY_KEYS
    assert gate["verdict"] == "PASS"
    assert "met_items" not in gate and "unmet_items" not in gate
    assert "pass_policy" not in gate
    # 两次调用输出完全一致
    assert json.dumps(gate, ensure_ascii=False, sort_keys=True) == json.dumps(
        evaluate_acceptance(case, result), ensure_ascii=False, sort_keys=True)


def test_absent_pass_policy_default_all_semantics():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles)

    passed = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1])]))
    assert passed["verdict"] == "PASS"

    failed = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1], False)]))
    assert failed["verdict"] == "FAIL"

    pending = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])]))
    assert pending["verdict"] == "INCONCLUSIVE"


# ─────────────────────────────── all 策略 ───────────────────────────────


def test_explicit_all_matches_default_and_never_partial_pass():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, pass_policy={"type": "all"})

    ok = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1])]))
    assert ok["verdict"] == "PASS"
    assert ok["pass_policy"]["type"] == "all"
    assert len(ok["met_items"]) == 2 and ok["unmet_items"] == []

    failed = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1], False)]))
    assert failed["verdict"] == "FAIL"          # all 不会给 PARTIAL_PASS
    assert len(failed["met_items"]) == 1 and len(failed["unmet_items"]) == 1
    assert failed["unmet_items"][0]["outcome"] == "failed"

    pending = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])]))
    assert pending["verdict"] == "INCONCLUSIVE"
    assert pending["unmet_items"][0]["outcome"] == "pending"


# ─────────────────────────────── any 策略 ───────────────────────────────


def test_any_policy_partial_pass_when_one_passed_one_failed():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1], False)]))
    assert gate["verdict"] == "PARTIAL_PASS"
    assert [item["oracle_ids"] for item in gate["met_items"]] == [["A-1"]]
    assert [item["oracle_ids"] for item in gate["unmet_items"]] == [["A-2"]]
    assert gate["unmet_items"][0]["outcome"] == "failed"
    assert gate["pass_policy"]["type"] == "any"


def test_any_policy_pass_when_all_passed():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1])]))
    assert gate["verdict"] == "PASS"
    assert gate["unmet_items"] == []


def test_any_policy_partial_pass_when_other_assertion_pending():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])]))
    assert gate["verdict"] == "PARTIAL_PASS"
    assert gate["unmet_items"][0]["outcome"] == "pending"


def test_any_policy_cross_layer_pass_counts():
    line = "列表与接口一致"
    oracles = [_oracle("A-1", line, proof="api", operator="exists", kind="api_request")]
    case = _case([line], oracles, pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("INCONCLUSIVE", layers={"api": {"status": "PASSED", "results": [_api("A-1", line)]}}))
    assert gate["verdict"] == "PASS"
    assert gate["met_items"][0]["status"] == "cross_layer"


def test_any_policy_inconclusive_when_nothing_passed_but_pending():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0], False)]))
    assert gate["verdict"] == "INCONCLUSIVE"
    assert {item["outcome"] for item in gate["unmet_items"]} == {"failed", "pending"}


def test_any_policy_fail_when_all_failed():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0], False), _ui("A-2", lines[1], False)]))
    assert gate["verdict"] == "FAIL"
    assert gate["met_items"] == []


def test_any_policy_weak_only_stays_inconclusive():
    line = "页面存在 相关按钮"
    weak = _oracle("W-1", line, operator="exists", kind="visibility")
    case = _case([line], [weak], pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("INCONCLUSIVE", [_ui("W-1", line, True, gating=False)]))
    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["judgeable"] == 0
    assert gate["met_items"] == []


def test_any_policy_zero_gate_rows_stays_inconclusive():
    line = "列表显示 1 行"
    case = _case([line], [_oracle("A-1", line)], pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("PASSED"))
    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["met_items"] == []


def test_any_policy_cleanup_failed_is_fail_never_partial():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "any"}
    case = _case(lines, oracles, risk="write", pass_policy=policy)
    cleanup = _write_cleanup(status="FAILED", residue=1)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])], cleanup=cleanup))
    assert gate["verdict"] == "FAIL"
    assert "清理" in gate["reason"]


def test_any_policy_cleanup_residue_is_fail():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, risk="write", pass_policy={"type": "any"})
    cleanup = _write_cleanup(status="PASSED", residue=2)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])], cleanup=cleanup))
    assert gate["verdict"] == "FAIL"


def test_any_policy_cleanup_unverified_is_inconclusive_never_partial():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, risk="write", pass_policy={"type": "any"})
    cleanup = {"status": "PASSED"}              # 缺 residue 数字 → 未验证
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])], cleanup=cleanup))
    assert gate["verdict"] == "INCONCLUSIVE"
    assert gate["verdict"] != "PARTIAL_PASS"


def test_write_case_with_policy_and_no_cleanup_evidence_is_inconclusive():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    cleanup_contract = {"mode": "marker", "marker_field": "marker", "max_rows": 5}
    case = _case(lines, oracles, risk="write", pass_policy={"type": "any"}, cleanup=cleanup_contract)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1])]))
    assert gate["verdict"] == "INCONCLUSIVE"
    assert "清理" in gate["reason"]


def test_any_policy_verified_cleanup_allows_pass():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, risk="write", pass_policy={"type": "any"})
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])], cleanup=_write_cleanup()))
    assert gate["verdict"] == "PARTIAL_PASS"


# ───────────────────────────── weighted 策略 ─────────────────────────────


def test_weighted_threshold_exactly_met_is_partial_pass():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "weighted", "threshold": 0.8, "weights": {"A-1": 8, "A-2": 2}}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1], False)]))
    assert gate["verdict"] == "PARTIAL_PASS"
    assert gate["met_items"][0]["weight"] == pytest.approx(8.0)
    assert gate["unmet_items"][0]["weight"] == pytest.approx(2.0)


def test_weighted_threshold_just_below_gives_fail():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "weighted", "threshold": 0.81, "weights": {"A-1": 8, "A-2": 2}}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1], False)]))
    assert gate["verdict"] == "FAIL"


def test_weighted_pending_could_still_reach_threshold_is_inconclusive():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "weighted", "threshold": 0.8, "weights": {"A-1": 8, "A-2": 2}}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-2", lines[1])]))
    assert gate["verdict"] == "INCONCLUSIVE"


def test_weighted_all_passed_is_pass():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "weighted", "threshold": 0.8, "weights": {"A-1": 8, "A-2": 2}}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1])]))
    assert gate["verdict"] == "PASS"
    assert gate["unmet_items"] == []


def test_weighted_default_weights_are_equal():
    lines = ["列表显示 1 行", "列表显示 2 行", "列表显示 3 行", "列表显示 4 行"]
    oracles = [_oracle(f"A-{i}", line) for i, line in enumerate(lines, start=1)]
    policy = {"type": "weighted", "threshold": 0.75}
    case = _case(lines, oracles, pass_policy=policy)
    assertions = [_ui("A-1", lines[0]), _ui("A-2", lines[1]), _ui("A-3", lines[2]),
                  _ui("A-4", lines[3], False)]
    gate = evaluate_acceptance(case, _result("PASSED", assertions))
    assert gate["verdict"] == "PARTIAL_PASS"


def test_weighted_critical_failed_overrides_high_total_weight():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "weighted", "threshold": 0.5, "weights": {"A-1": 1, "A-2": 9},
              "critical": ["A-1"]}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0], False), _ui("A-2", lines[1])]))
    assert gate["verdict"] == "FAIL"
    assert "关键" in gate["reason"]


def test_weighted_critical_pending_is_inconclusive_even_if_ratio_met():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "weighted", "threshold": 0.5, "weights": {"A-1": 1, "A-2": 9},
              "critical": ["A-1"]}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-2", lines[1])]))
    assert gate["verdict"] == "INCONCLUSIVE"
    assert "关键" in gate["reason"]


def test_weighted_unknown_critical_id_is_inconclusive():
    lines = ["列表显示 1 行"]
    oracles = [_oracle("A-1", lines[0])]
    policy = {"type": "weighted", "threshold": 0.5, "critical": ["A-404"]}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])]))
    assert gate["verdict"] == "INCONCLUSIVE"


def test_weighted_critical_passed_and_threshold_met_is_pass():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    policy = {"type": "weighted", "threshold": 0.5, "weights": {"A-1": 5, "A-2": 5},
              "critical": ["A-1"]}
    case = _case(lines, oracles, pass_policy=policy)
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1], False)]))
    assert gate["verdict"] == "PARTIAL_PASS"
    assert gate["met_items"][0]["critical"] is True


def test_weighted_cleanup_unverified_never_partial_pass():
    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, risk="write",
                 pass_policy={"type": "weighted", "threshold": 0.5})
    gate = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", lines[0])],
                                             cleanup={"status": "PASSED"}))
    assert gate["verdict"] == "INCONCLUSIVE"


# ───────────────────────────── validate_v2 ─────────────────────────────


def _v2_base():
    return {
        "schema_version": 2,
        "case_id": "T-1",
        "title": "t",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "list"},
        "preconditions": [],
        "action": {"capability": "ui_run"},
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": [
            {"id": "A-1", "subject": "list", "operator": "equals", "expected": 1,
             "proof": "ui", "source": "line1"},
            {"id": "A-2", "subject": "list", "operator": "equals", "expected": 1,
             "proof": "ui", "source": "line2"},
        ],
    }


@pytest.mark.parametrize("policy", [
    {"type": "all"},
    {"type": "any"},
    {"type": "weighted", "threshold": 0.8, "weights": {"A-1": 2, "A-2": 1},
     "critical": ["A-1"]},
])
def test_validate_v2_accepts_valid_pass_policy(policy):
    case = {**_v2_base(), "pass_policy": policy}
    assert validate_v2(case) == []


@pytest.mark.parametrize("policy, needle", [
    ("any", "对象"),
    ({"type": "most"}, "type"),
    ({"type": "weighted", "threshold": 0}, "threshold"),
    ({"type": "weighted", "threshold": 1.2}, "threshold"),
    ({"type": "weighted", "threshold": "abc"}, "threshold"),
    ({"type": "weighted", "weights": {"A-1": -1}}, "weights"),
    ({"type": "weighted", "weights": {"A-9": 1}}, "weights"),
    ({"type": "weighted", "critical": ["A-404"]}, "critical"),
    ({"type": "any", "unknown_key": 1}, "unknown_key"),
])
def test_validate_v2_rejects_bad_pass_policy(policy, needle):
    case = {**_v2_base(), "pass_policy": policy}
    errors = validate_v2(case)
    assert errors and any(needle in error for error in errors), errors


def test_normalize_pass_policy_defaults_and_errors():
    assert normalize_pass_policy(None) is None
    policy = normalize_pass_policy({"type": "weighted"})
    assert policy == {"type": "weighted", "threshold": 0.8, "critical": [], "weights": {}}
    with pytest.raises(ValueError):
        normalize_pass_policy({"type": "bogus"})


# ───────────────────────── suite_acceptance 统计 ─────────────────────────


def _suite_summary(**overrides):
    base = {
        "status": "PASSED",
        "total": 2,
        "pass": 2,
        "fail": 0,
        "needs_input": 0,
        "skip": 0,
        "partial_pass": 0,
        "coverage": {
            "total": 2, "strict_oracles": 4, "weak_oracles": 0, "strict_ratio": 1.0,
            "expectations": {"total": 4, "judgeable": 4, "unresolved": 0, "coverage": 1.0},
        },
        "run_quality": {"score": 97.0, "grade": "A",
                        "facts": {"cross_layer_requested": 0, "executed_layers": 0}},
        "results": [{"case_id": "A", "status": "PASSED"},
                    {"case_id": "B", "status": "PASSED"}],
    }
    base.update(overrides)
    return base


def test_suite_acceptance_counts_partial_pass_and_rejects_by_default():
    summary = _suite_summary()
    summary.update({"pass": 1, "partial_pass": 1,
                    "results": [{"case_id": "A", "status": "PASSED", "verdict": "PASS"},
                                {"case_id": "B", "status": "PASSED", "verdict": "PARTIAL_PASS"}]})
    verdict = evaluate_suite_acceptance(summary)
    assert verdict["metrics"]["partial_pass"] == 1
    assert verdict["verdict"] == "INCONCLUSIVE"
    assert any("PARTIAL_PASS" in reason for reason in verdict["reasons"])
    allowed = evaluate_suite_acceptance(summary, allow_partial_pass=True)
    assert allowed["verdict"] == "PASS"


def test_suite_acceptance_counts_partial_pass_from_results_when_summary_omits_field():
    summary = _suite_summary()
    summary.pop("partial_pass", None)
    summary.update({"pass": 1, "skip": 1,
                    "results": [{"case_id": "A", "status": "PASSED", "verdict": "PASS"},
                                {"case_id": "B", "status": "PASSED", "verdict": "PARTIAL_PASS"}]})
    verdict = evaluate_suite_acceptance(summary)
    assert verdict["metrics"]["partial_pass"] == 1


def test_suite_acceptance_without_partial_pass_unchanged():
    verdict = evaluate_suite_acceptance(_suite_summary())
    assert verdict["verdict"] == "PASS"
    assert verdict["metrics"]["partial_pass"] == 0


# ───────────────────────── run_quality / ui_report ─────────────────────────


def test_run_quality_reports_partial_pass_fact_and_penalty():
    base_case = {
        "case_id": "A", "status": "PASSED", "verdict": "PASS",
        "strict_oracles": 1, "weak_oracles": 0,
        "execution": {"status": "PASSED", "assertions": [{"passed": True, "gating": True}],
                      "actions_replayed": [{"action": "click", "ok": True}]},
        "acceptance": {"verdict": "PASS", "results": [{"passed": True, "gating": True}],
                       "gate": {"passed": 1, "failed": 0},
                       "expectations": {"total": 1, "judgeable": 1}},
        "evidence": {"trace": "trace.json"},
    }
    partial_case = {**base_case, "case_id": "B", "verdict": "PARTIAL_PASS",
                    "acceptance": {"verdict": "PARTIAL_PASS",
                                   "gate": {"passed": 1, "failed": 1,
                                            "met_items": [{"oracle_ids": ["A-1"]}],
                                            "unmet_items": [{"oracle_ids": ["A-2"]}]},
                                   "results": [{"passed": True, "gating": True}],
                                   "expectations": {"total": 1, "judgeable": 1}}}
    summary = {"cases": [base_case, partial_case],
               "coverage": {"strict_oracles": 2, "weak_oracles": 0}}
    quality = score_run(summary)
    assert quality["facts"]["verdicts"]["partial_pass"] == 1
    assert any(item["kind"] == "partial_pass" for item in quality["penalties"])
    baseline = score_run({"cases": [base_case], "coverage": {"strict_oracles": 1}})
    assert quality["score"] <= baseline["score"]


def test_ui_report_renders_met_and_unmet_lists(tmp_path):
    from core.reporting.ui_report import render_summary
    from core.case_execution import to_report_case

    lines = ["列表显示 1 行", "列表显示 2 行"]
    oracles = [_oracle("A-1", lines[0]), _oracle("A-2", lines[1])]
    case = _case(lines, oracles, pass_policy={"type": "any"})
    row = to_report_case(case, _result("PASSED", [_ui("A-1", lines[0]), _ui("A-2", lines[1], False)]))
    assert row["verdict"] == "PARTIAL_PASS"
    summary = {
        "run_id": "run-partial", "generated_at": "2026-12-24 00:00:00", "total": 1,
        "pass": 0, "fail": 0, "partial_pass": 1, "skip": 0, "needs_input": 0,
        "cases": [row], "results": [], "coverage": {"total": 1, "strict_oracles": 2,
                                                     "weak_oracles": 0, "strict_ratio": 1.0},
    }
    (tmp_path / "summary.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    html = render_summary(tmp_path).read_text(encoding="utf-8")
    assert "PARTIAL_PASS" in html
    assert "达标" in html and "未达标" in html
    assert "A-1" in html and "A-2" in html
