"""二.6 成功规则(success_rule)+ pass_policy 扩展 + case explain 单测。

覆盖:
- normalize_pass_policy: mode 别名、min_strict_ratio / required_evidence /
  block_on_cleanup_fail 仅在显式声明时进入输出、非法输入报错;
- evaluate_acceptance: required_evidence 缺失 → INCONCLUSIVE;
  min_strict_ratio 不达标 → FAIL/INCONCLUSIVE;block_on_cleanup_fail=false 豁免;
  all / any / weighted / critical / threshold / 权重和≠1 / 空断言 / 全 pending;
- normalize_success_rule / explain_rule / explain_assertions / explain_case;
- scripts/case_explain.py 与 CLI `case-explain` 转发。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from core.acceptance_gate import evaluate_acceptance, normalize_pass_policy
from core.case_v2 import validate_v2
from core.success_rule import (
    explain_assertions,
    explain_case,
    explain_rule,
    format_explain_text,
    normalize_success_rule,
)

ROOT = Path(__file__).resolve().parent.parent


def _oracle(oid, line, *, proof="ui", operator="equals", kind="field_value_equals",
            provenance=None, evidence_required=None):
    oracle = {"id": oid, "proof": proof, "operator": operator, "kind": kind,
              "subject": "list.rows", "source": line,
              "exec": {"kind": kind, "value": "x", "expected": True}}
    if provenance is not None:
        oracle["provenance"] = provenance
    if evidence_required is not None:
        oracle["evidence_required"] = evidence_required
    return oracle


def _case(lines, oracles, *, risk="read_only", pass_policy=None, cleanup=None,
          business_oracles=None, approval=None):
    case = {
        "schema_version": 2,
        "case_id": "TC-SUCCESS",
        "title": "成功规则用例",
        "traceability": {},
        "intent": {"under_test": "success_rule"},
        "preconditions": [],
        "action": {"capability": "open_list"},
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
    if business_oracles is not None:
        case["business_oracles"] = business_oracles
    if approval is not None:
        case["approval"] = approval
    return case


def _result(status, assertions=(), layers=None, cleanup=None, evidence=None):
    result = {"status": status,
              "execution": {"status": status, "assertions": list(assertions)},
              "layers": layers or {}}
    if cleanup is not None:
        result["cleanup"] = cleanup
    if evidence is not None:
        result["evidence"] = evidence
    return result


def _ui(oid, line, passed=True, gating=True):
    return {"v2_id": oid, "source": line, "passed": passed, "gating": gating}


# ───────────────────── normalize_pass_policy 扩展 ─────────────────────


def test_normalize_pass_policy_mode_alias_and_legacy_shape():
    assert normalize_pass_policy(None) is None
    # 未声明扩展字段时输出与旧版逐字段一致
    assert normalize_pass_policy({"mode": "weighted"}) == {
        "type": "weighted", "threshold": 0.8, "critical": [], "weights": {}}
    assert normalize_pass_policy({"mode": "any", "type": "any"})["type"] == "any"
    with pytest.raises(ValueError):
        normalize_pass_policy({"type": "all", "mode": "weighted"})
    with pytest.raises(ValueError):
        normalize_pass_policy({"mode": "bogus"})


def test_normalize_pass_policy_extended_fields_only_when_declared():
    policy = normalize_pass_policy({
        "mode": "weighted", "threshold": 0.9,
        "critical": ["A-1"],
        "weights": {"A-1": 0.5, "A-2": 0.5},
        "min_strict_ratio": 0.8,
        "required_evidence": ["screenshot", "dom", "screenshot", "api_response"],
        "block_on_cleanup_fail": False,
    })
    assert policy["type"] == "weighted"
    assert policy["min_strict_ratio"] == 0.8
    assert policy["required_evidence"] == ["screenshot", "dom", "api_response"]
    assert policy["block_on_cleanup_fail"] is False
    assert "min_strict_ratio" not in normalize_pass_policy({"type": "all"})
    assert "required_evidence" not in normalize_pass_policy({"type": "all"})
    assert "block_on_cleanup_fail" not in normalize_pass_policy({"type": "all"})

    for bad in ({"min_strict_ratio": -0.1}, {"min_strict_ratio": 1.1},
                {"min_strict_ratio": True}, {"min_strict_ratio": "x"},
                {"required_evidence": "screenshot"}, {"required_evidence": [""]},
                {"required_evidence": [1]}, {"block_on_cleanup_fail": "no"},
                {"threshold": 0}, {"threshold": 1.5}):
        with pytest.raises(ValueError):
            normalize_pass_policy({"type": "weighted", **bad})


def test_validate_v2_accepts_extended_pass_policy_and_rejects_bad_values():
    base = _case(["列表显示 1 行"], [_oracle("A-1", "列表显示 1 行")])
    ok = {**base, "pass_policy": {
        "mode": "weighted", "threshold": 0.9, "critical": ["A-1"],
        "weights": {"A-1": 1.0}, "min_strict_ratio": 0.8,
        "required_evidence": ["screenshot", "dom"], "block_on_cleanup_fail": True}}
    assert validate_v2(ok) == []
    bad = {**base, "pass_policy": {"mode": "weighted", "min_strict_ratio": 2}}
    assert any("min_strict_ratio" in msg for msg in validate_v2(bad))
    unknown = {**base, "pass_policy": {"type": "all", "magic": 1}}
    assert any("magic" in msg for msg in validate_v2(unknown))
    # critical / weights 可引用 business_oracle id
    with_bo = {**base,
               "business_oracles": [{"id": "bo_status", "type": "object_state",
                                     "target": "t.status", "expect": "WAITING"}],
               "pass_policy": {"mode": "weighted", "threshold": 0.9,
                               "critical": ["bo_status"],
                               "weights": {"bo_status": 0.6, "A-1": 0.4}}}
    assert validate_v2(with_bo) == []
    missing = {**base, "pass_policy": {"type": "all", "critical": ["NOPE"]}}
    assert any("NOPE" in msg for msg in validate_v2(missing))


# ───────────────────── success_rule 解析与解释 ─────────────────────


def test_normalize_success_rule_defaults_and_declared():
    default = normalize_success_rule(None)
    assert default == {"declared": False, "type": "all", "threshold": None,
                       "critical": [], "weights": {}, "min_strict_ratio": None,
                       "required_evidence": [], "block_on_cleanup_fail": True}
    rule = normalize_success_rule({"mode": "weighted", "threshold": 0.9,
                                   "critical": ["A-1"], "weights": {"A-1": 0.5},
                                   "min_strict_ratio": 0.8,
                                   "required_evidence": ["screenshot"],
                                   "block_on_cleanup_fail": False})
    assert rule["declared"] is True and rule["type"] == "weighted"
    assert rule["threshold"] == 0.9 and rule["min_strict_ratio"] == 0.8
    assert rule["required_evidence"] == ["screenshot"]
    assert rule["block_on_cleanup_fail"] is False
    with pytest.raises(ValueError):
        normalize_success_rule({"type": "nope"})


def test_explain_rule_weighted_critical_and_partial_conditions():
    case = _case(["a", "b", "c"],
                 [_oracle("A-1", "a"), _oracle("A-2", "b"), _oracle("A-3", "c")],
                 pass_policy={"mode": "weighted", "threshold": 0.9,
                              "critical": ["A-1"],
                              "weights": {"A-1": 0.5, "A-2": 0.5},
                              "min_strict_ratio": 0.8,
                              "required_evidence": ["screenshot", "dom"]})
    rule = explain_rule(case)
    assert rule["type"] == "weighted" and rule["threshold"] == 0.9
    assert rule["must_pass"] == ["A-1"] and rule["critical"] == ["A-1"]
    items = {item["id"]: item for item in rule["weighted_items"]}
    assert items["A-1"]["weight"] == 0.5 and items["A-1"]["critical"] is True
    assert items["A-2"]["weight"] == 0.5
    assert items["A-3"]["weight"] == 1.0  # 未配权重默认 1.0
    assert rule["weight_sum"] == pytest.approx(2.0)
    assert any("PARTIAL_PASS" in text for text in rule["partial_pass_conditions"])
    assert any("90%" in text for text in rule["partial_pass_conditions"])
    assert rule["release_gate_allowed"] is True
    assert any("清理" in text for text in rule["hard_constraints"])
    assert rule["min_strict_ratio"] == 0.8
    assert rule["required_evidence"] == ["screenshot", "dom"]
    assert "weighted" in rule["summary"]


def test_explain_rule_all_any_and_default_warnings():
    oracles = [_oracle("A-1", "a"), _oracle("A-2", "b")]
    default_rule = explain_rule(_case(["a", "b"], oracles))
    assert default_rule["declared"] is False and default_rule["type"] == "all"
    assert default_rule["threshold"] is None
    assert any("默认" in w for w in default_rule["warnings"])
    assert any("PARTIAL_PASS" in t for t in default_rule["partial_pass_conditions"])

    any_rule = explain_rule(_case(["a", "b"], oracles,
                                  pass_policy={"mode": "any", "reason": "探索性验证"}))
    assert any_rule["type"] == "any"
    assert any_rule["release_gate_allowed"] is False
    assert any("any" in w for w in any_rule["warnings"])

    all_rule = explain_rule(_case(["a", "b"], oracles,
                                  pass_policy={"type": "all", "threshold": 0.5}))
    assert all_rule["type"] == "all" and all_rule["release_gate_allowed"] is True

    # 引用了不存在的权重/临界项 → 给出告警(explain 不抛错)
    stale = explain_rule(_case(["a"], [_oracle("A-1", "a")],
                               pass_policy={"type": "weighted", "threshold": 0.8,
                                            "critical": ["GHOST"],
                                            "weights": {"GHOST": 1.0}}))
    assert any("GHOST" in w for w in stale["warnings"])

    # block_on_cleanup_fail=false 的硬约束文案改变
    waived = explain_rule(_case(["a"], [_oracle("A-1", "a")],
                                pass_policy={"type": "all",
                                             "block_on_cleanup_fail": False}))
    assert any("cleanup_waived" in text or "不阻断" in text
               for text in waived["hard_constraints"])


def test_explain_assertions_includes_strength_provenance_and_business_oracles():
    case = _case(
        ["列表显示 1 行", "提示不能为空"],
        [
            _oracle("A-1", "列表显示 1 行",
                    provenance={"origin": "requirement", "requirement_id": "REQ-1",
                                "source_quote": "列表默认展示待处理基线",
                                "author": "liusixing", "approver": "alice"}),
            _oracle("A-2", "提示不能为空", operator="contains", kind="text_contains"),
        ],
        business_oracles=[
            {"id": "bo_status", "type": "object_state",
             "target": {"layer": "db", "table": "t", "field": "status"},
             "expect": "WAITING"},
        ])
    rows = explain_assertions(case)
    by_id = {row["id"]: row for row in rows}
    strict = by_id["A-1"]
    assert strict["strict"] is True and strict["origin"] == "oracle"
    assert "严格" in strict["strength"]
    assert strict["who"] == "alice"
    assert strict["why"] == "列表默认展示待处理基线"
    assert strict["provenance"]["requirement_id"] == "REQ-1"
    assert strict["evidence_required"] == ["screenshot", "dom"]
    assert "PROVEN" in strict["judgment"]
    weak = by_id["A-2"]
    assert weak["strict"] is False and "弱" in weak["strength"]
    assert "INCONCLUSIVE" in weak["judgment"]
    # business_oracle 编译产物也出现在断言清单里
    bo_rows = [row for row in rows if row["origin"] == "business_oracle"]
    assert {row["id"] for row in bo_rows} == {"bo_status:db", "bo_status:api"}
    db_row = next(row for row in bo_rows if row["id"] == "bo_status:db")
    assert db_row["layer"] == "db" and db_row["layer_authority"] == "authoritative"
    assert db_row["evidence_required"] == ["sql"]
    assert db_row["strict"] is True
    api_row = next(row for row in bo_rows if row["id"] == "bo_status:api")
    assert api_row["layer_authority"] == "corroborating"


def test_explain_case_aggregates_rule_assertions_ledger_and_approval():
    line = "列表显示 1 行"
    case = _case([line], [_oracle("A-1", line)],
                 pass_policy={"mode": "weighted", "threshold": 0.8, "critical": ["A-1"]},
                 approval={"status": "human_verified", "reviewer": "alice",
                           "content_hash": "deadbeef"})
    report = explain_case(case)
    assert report["case_id"] == "TC-SUCCESS"
    assert report["rule"]["type"] == "weighted"
    assert report["assertion_summary"]["total"] == 1
    assert report["assertion_summary"]["strict"] == 1
    assert report["assertion_summary"]["weak"] == 0
    assert report["ledger"]["total"] == 1
    assert report["ledger"]["judgeable"] == 1
    assert report["ledger"]["by_status"] == {"strict": 1}
    assert report["approval"]["status"] == "human_verified"
    assert report["approval"]["reviewer"] == "alice"
    assert report["approval"]["hash_match"] is False  # 与当前 content_hash 不一致
    assert isinstance(report["warnings"], list)
    text = format_explain_text(report)
    assert "TC-SUCCESS" in text and "weighted" in text and "A-1" in text

    # 无 approval 时 hash_match 为 None
    bare = explain_case(_case([line], [_oracle("A-1", line)]))
    assert bare["approval"]["hash_match"] is None
    assert bare["approval"]["status"] == ""

    # 非法 business_oracle 的编译错误进入 warnings
    broken = explain_case(_case([line], [_oracle("A-1", line)],
                                business_oracles=[{"id": "bad", "type": "nope"}]))
    assert broken["business_oracles"]["errors"]
    assert any("business_oracle" in w or "bad" in w for w in broken["warnings"])


# ───────────────────── acceptance_gate 扩展语义 ─────────────────────


def test_required_evidence_missing_downgrades_pass_to_inconclusive():
    line = "列表显示 1 行"
    case = _case([line], [_oracle("A-1", line)],
                 pass_policy={"type": "all",
                              "required_evidence": ["screenshot", "dom", "api_response"]})
    ok = evaluate_acceptance(case, _result(
        "PASSED", [_ui("A-1", line)],
        evidence=[{"type": "screenshot"}, {"type": "dom"}, {"type": "api_call"}]))
    assert ok["verdict"] == "PASS"
    assert ok["pass_policy"]["required_evidence"] == ["screenshot", "dom", "api_response"]

    missing = evaluate_acceptance(case, _result(
        "PASSED", [_ui("A-1", line)], evidence=[{"type": "screenshot"}]))
    assert missing["verdict"] == "INCONCLUSIVE"
    assert "dom" in missing["reason"] and "api_response" in missing["reason"]

    # 未声明 required_evidence 时不做证据门禁(旧行为)
    plain = _case([line], [_oracle("A-1", line)], pass_policy={"type": "all"})
    assert evaluate_acceptance(plain, _result("PASSED", [_ui("A-1", line)]))["verdict"] == "PASS"


def test_min_strict_ratio_fail_and_inconclusive_and_met():
    lines = ["a", "b", "c"]
    oracles = [_oracle(f"A-{i}", line) for i, line in enumerate(lines, 1)]
    case = _case(lines, oracles, pass_policy={
        "mode": "weighted", "threshold": 0.5, "min_strict_ratio": 0.8})
    # 2 过 1 挂:weighted 0.667 ≥ 0.5 本应 PARTIAL_PASS,严格通过率 0.667 < 0.8 → FAIL
    gate = evaluate_acceptance(case, _result(
        "PASSED", [_ui("A-1", "a"), _ui("A-2", "b"), _ui("A-3", "c", passed=False)]))
    assert gate["verdict"] == "FAIL"
    assert "严格通过率" in gate["reason"]

    # 2 过 1 未执行:严格通过率 0.667 < 0.8,但最大可达 1.0 → INCONCLUSIVE
    pending = evaluate_acceptance(case, _result(
        "PASSED", [_ui("A-1", "a"), _ui("A-2", "b")]))
    assert pending["verdict"] == "INCONCLUSIVE"
    assert "严格通过率" in pending["reason"]

    # 4 条过 3 条(0.75) ≥ 0.75 → PARTIAL_PASS
    lines4 = ["a", "b", "c", "d"]
    oracles4 = [_oracle(f"A-{i}", line) for i, line in enumerate(lines4, 1)]
    case4 = _case(lines4, oracles4, pass_policy={
        "mode": "weighted", "threshold": 0.5, "min_strict_ratio": 0.75})
    ok = evaluate_acceptance(case4, _result(
        "PASSED", [_ui("A-1", "a"), _ui("A-2", "b"), _ui("A-3", "c"),
                   _ui("A-4", "d", passed=False)]))
    assert ok["verdict"] == "PARTIAL_PASS"


def test_block_on_cleanup_fail_false_waives_cleanup_failure():
    line = "写入成功"
    cleanup = {"action": "delete_by_marker", "table": "t", "marker": "AUTOTEST_1"}
    base = _case([line], [_oracle("A-1", line)], risk="write", cleanup=cleanup,
                 pass_policy={"type": "all"})
    result = _result("PASSED", [_ui("A-1", line)],
                     cleanup={"status": "FAILED", "residue": 2})
    blocked = evaluate_acceptance(base, result)
    assert blocked["verdict"] == "FAIL"
    assert "cleanup_waived" not in blocked

    waived_case = _case([line], [_oracle("A-1", line)], risk="write", cleanup=cleanup,
                        pass_policy={"type": "all", "block_on_cleanup_fail": False})
    waived = evaluate_acceptance(waived_case, result)
    assert waived["verdict"] == "PASS"
    assert waived["cleanup_waived"] is True
    # 未核实仍 INCONCLUSIVE(豁免只针对明确失败,不针对缺证据)
    unverified = evaluate_acceptance(
        waived_case, _result("PASSED", [_ui("A-1", line)]))
    assert unverified["verdict"] == "INCONCLUSIVE"


def test_policy_boundaries_empty_all_pending_weights_not_summing_to_one():
    # 空断言:无可判定 → INCONCLUSIVE
    empty = evaluate_acceptance(_case([], [], pass_policy={"type": "weighted", "threshold": 0.5}),
                                _result("PASSED"))
    assert empty["verdict"] == "INCONCLUSIVE"

    lines = ["a", "b"]
    oracles = [_oracle("A-1", "a"), _oracle("A-2", "b")]
    # 全 pending → INCONCLUSIVE
    all_pending = evaluate_acceptance(
        _case(lines, oracles, pass_policy={"mode": "weighted", "threshold": 0.5}),
        _result("PASSED", []))
    assert all_pending["verdict"] == "INCONCLUSIVE"

    # 权重和≠1(0.6 + 0.6):按归一化比例计算 → 0.5 < 0.8 → FAIL
    case = _case(lines, oracles, pass_policy={
        "mode": "weighted", "threshold": 0.8,
        "weights": {"A-1": 0.6, "A-2": 0.6}})
    half = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", "a"),
                                                        _ui("A-2", "b", passed=False)]))
    assert half["verdict"] == "FAIL"
    assert "50.00%" in half["reason"]

    # 临界项失败 → FAIL;临界项未执行 → INCONCLUSIVE
    critical = _case(lines, oracles, pass_policy={
        "mode": "weighted", "threshold": 0.5, "critical": ["A-2"],
        "weights": {"A-1": 0.9, "A-2": 0.1}})
    cf = evaluate_acceptance(critical, _result("PASSED", [_ui("A-1", "a"),
                                                           _ui("A-2", "b", passed=False)]))
    assert cf["verdict"] == "FAIL" and "A-2" in cf["reason"]
    cp = evaluate_acceptance(critical, _result("PASSED", [_ui("A-1", "a")]))
    assert cp["verdict"] == "INCONCLUSIVE" and "A-2" in cp["reason"]


def test_policy_any_rule_and_threshold_boundary():
    lines = ["a", "b"]
    oracles = [_oracle("A-1", "a"), _oracle("A-2", "b")]
    case = _case(lines, oracles, pass_policy={"mode": "any"})
    partial = evaluate_acceptance(case, _result("PASSED", [_ui("A-1", "a"),
                                                            _ui("A-2", "b", passed=False)]))
    assert partial["verdict"] == "PARTIAL_PASS"
    assert partial["met_items"] and partial["unmet_items"]

    # threshold=1.0 边界:加权全过 → PASS;任一失败 → FAIL
    exact = _case(lines, oracles, pass_policy={
        "mode": "weighted", "threshold": 1.0, "weights": {"A-1": 0.3, "A-2": 0.7}})
    assert evaluate_acceptance(exact, _result(
        "PASSED", [_ui("A-1", "a"), _ui("A-2", "b")]))["verdict"] == "PASS"
    assert evaluate_acceptance(exact, _result(
        "PASSED", [_ui("A-1", "a"), _ui("A-2", "b", passed=False)]))["verdict"] == "FAIL"


def test_expectation_ledger_rows_carry_provenance_and_evidence_required():
    from core.expectation_ledger import build_expectation_ledger

    line = "列表显示 1 行"
    case = _case([line], [
        _oracle("A-1", line, provenance={"origin": "requirement", "requirement_id": "REQ-1",
                                         "source_quote": "列表默认展示"}),
        _oracle("A-2", line, proof="api", kind="api_field"),
    ])
    row = build_expectation_ledger(case)["rows"][0]
    assert row["evidence_required"] == ["screenshot", "dom", "api_call"]
    assert row["provenance"]["origin"] == "requirement"
    assert row["provenance"]["requirement_id"] == "REQ-1"
    unmatched = build_expectation_ledger(
        _case(["另一条预期"], [_oracle("A-1", line)]))["rows"][0]
    assert "evidence_required" not in unmatched


# ───────────────────── CLI 与脚本 ─────────────────────


def test_cli_case_explain_dispatches_to_script(monkeypatch):
    import crosscheck_app.cli as cli

    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    argv = ["case-explain", "TC-1", "--cases", "cases_dir", "--json", "--output", "out.json"]
    assert cli.dispatch(cli.build_parser().parse_args(argv)) == 0
    assert captured["script"] == "scripts/case_explain.py"
    args = captured["arguments"]
    assert "TC-1" in args
    assert args[args.index("--cases") + 1] == "cases_dir"
    assert "--json" in args
    assert args[args.index("--output") + 1] == "out.json"


def test_case_explain_script_end_to_end(tmp_path):
    line = "列表显示 1 行"
    case = _case([line], [_oracle("A-1", line,
                                  provenance={"origin": "requirement",
                                              "source_quote": "列表默认展示待处理基线"})],
                 pass_policy={"mode": "weighted", "threshold": 0.8, "critical": ["A-1"]})
    case_file = tmp_path / "TC-SUCCESS.yaml"
    case_file.write_text(yaml.safe_dump(case, allow_unicode=True), encoding="utf-8")

    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    found = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "case_explain.py"), "TC-SUCCESS",
         "--cases", str(tmp_path), "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=ROOT)
    assert found.returncode == 0, found.stderr
    payload = json.loads(found.stdout)
    assert payload["cases"][0]["case_id"] == "TC-SUCCESS"
    assert payload["cases"][0]["rule"]["critical"] == ["A-1"]
    assert payload["cases"][0]["assertions"][0]["why"] == "列表默认展示待处理基线"

    text = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "case_explain.py"), "TC-SUCCESS",
         "--cases", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=ROOT)
    assert text.returncode == 0, text.stderr
    assert "TC-SUCCESS" in text.stdout and "weighted" in text.stdout

    missing = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "case_explain.py"), "NO-SUCH",
         "--cases", str(tmp_path), "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=ROOT)
    assert missing.returncode == 2
