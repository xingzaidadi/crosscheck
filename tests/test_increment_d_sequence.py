"""增量 D：suite `sequences` —— 多条用例串成长业务流。

覆盖规划 D1-D5 与四条验收口径：
① 2-3 条用例的序列端到端跑通并产出 sequence_plan.json + 每步独立证据；
② 中间步失败时后续步骤标 SKIPPED（绝不标 PASS）；
③ 未定义 sequences 的既有套件编译结果与现在完全一致；
④ 序列清理要求 PASSED + 残留 0 才允许序列通过。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core.mock_requirement import MockRequirementStore, build_pack
from core.suite_acceptance import evaluate_suite_acceptance
from core.suite_dsl import load_suite, score_suite, validate_suite
from core.suite_plan import build_suite_plan
from core.suite_sequence import (
    build_sequence_plan,
    evaluate_sequence_verdict,
    execute_sequence,
    make_case_step_executor,
    resolve_inputs,
    sequence_step_id,
    validate_sequences,
    write_sequence_plan,
)


def _valid_sequence(**overrides):
    sequence = {
        "sequence_id": "refund-flow",
        "goal": "已支付订单→退款→对账",
        "steps": [
            {"case_key": "create_order"},
            {"case_key": "pay_order", "inputs": {"order_id": "${seq.create_order.order_id}"}},
            {"case_key": "refund_order"},
        ],
        "fail_policy": "stop",
        "cleanup_scope": "sequence",
    }
    sequence.update(overrides)
    return sequence


def _suite_with(sequence=None, **suite_overrides):
    suite = {"schema_version": 1, "suite_id": "demo", "environment": "test"}
    if sequence is not None:
        suite["sequences"] = [sequence]
    suite.update(suite_overrides)
    return suite


def _keys(*keys):
    return set(keys)


# ── D1 DSL + 校验 ────────────────────────────────────────────────────────────


def test_validate_suite_absent_or_empty_sequences_is_noop():
    assert validate_sequences({}) == []
    assert validate_sequences({"sequences": None}) == []
    assert validate_sequences({"sequences": []}) == []
    assert validate_suite(_suite_with()) == []
    assert validate_suite({**_suite_with(), "sequences": []}) == []


def test_validate_suite_accepts_valid_sequence():
    suite = _suite_with(_valid_sequence())
    assert validate_sequences(suite, case_keys=_keys("create_order", "pay_order", "refund_order")) == []
    assert validate_suite(suite, case_keys=_keys("create_order", "pay_order", "refund_order")) == []


def test_validate_suite_rejects_unknown_case_key():
    suite = _suite_with(_valid_sequence())
    errors = validate_suite(suite, case_keys=_keys("create_order", "pay_order"))
    assert any("unknown case_key" in error and "refund_order" in error for error in errors), errors


def test_validate_sequences_rejects_missing_case_key_and_empty_steps():
    missing = _valid_sequence(steps=[{"inputs": {}}])
    assert any("case_key" in error for error in validate_sequences(_suite_with(missing)))
    empty = _valid_sequence(steps=[])
    assert any("steps" in error for error in validate_sequences(_suite_with(empty)))
    no_id = _valid_sequence(sequence_id="")
    assert any("sequence_id" in error for error in validate_sequences(_suite_with(no_id)))


def test_validate_sequences_rejects_duplicate_sequence_and_step_ids():
    suite = {"schema_version": 1, "suite_id": "demo", "environment": "test",
             "sequences": [_valid_sequence(), _valid_sequence()]}
    errors = validate_sequences(suite, case_keys=_keys("create_order", "pay_order", "refund_order"))
    assert any("duplicate sequence_id" in error for error in errors), errors

    dup = _valid_sequence(steps=[
        {"case_key": "create_order", "step_id": "same"},
        {"case_key": "pay_order", "step_id": "same"},
    ])
    errors = validate_sequences(_suite_with(dup), case_keys=_keys("create_order", "pay_order"))
    assert any("duplicate step id" in error for error in errors), errors

    derived_dup = _valid_sequence(steps=[{"case_key": "create_order"}, {"case_key": "create_order"}])
    errors = validate_sequences(_suite_with(derived_dup), case_keys=_keys("create_order"))
    assert any("duplicate step id" in error for error in errors), errors


def test_validate_sequences_rejects_self_and_forward_variable_reference():
    self_ref = _valid_sequence(steps=[
        {"case_key": "create_order", "inputs": {"order_id": "${seq.create_order.order_id}"}},
    ])
    errors = validate_sequences(_suite_with(self_ref), case_keys=_keys("create_order"))
    assert any("earlier step" in error and "create_order" in error for error in errors), errors

    forward = _valid_sequence(steps=[
        {"case_key": "create_order", "inputs": {"order_id": "${seq.pay_order.order_id}"}},
        {"case_key": "pay_order"},
    ])
    errors = validate_sequences(_suite_with(forward), case_keys=_keys("create_order", "pay_order"))
    assert any("earlier step" in error and "pay_order" in error for error in errors), errors


def test_validate_sequences_rejects_malformed_or_unknown_step_reference():
    malformed = _valid_sequence(steps=[{"case_key": "create_order", "inputs": {"x": "${seq.create_order}"}}])
    errors = validate_sequences(_suite_with(malformed), case_keys=_keys("create_order"))
    assert any("variable" in error for error in errors), errors

    unknown = _valid_sequence(steps=[
        {"case_key": "create_order"},
        {"case_key": "pay_order", "inputs": {"x": "${seq.nope.order_id}"}},
    ])
    errors = validate_sequences(_suite_with(unknown), case_keys=_keys("create_order", "pay_order"))
    assert any("earlier step" in error for error in errors), errors


def test_validate_sequences_rejects_bad_fail_policy_cleanup_scope_and_keys():
    errors = validate_sequences(_suite_with(_valid_sequence(fail_policy="abort")))
    assert any("fail_policy" in error for error in errors), errors
    errors = validate_sequences(_suite_with(_valid_sequence(cleanup_scope="global")))
    assert any("cleanup_scope" in error for error in errors), errors
    errors = validate_sequences(_suite_with(_valid_sequence(unknown_key=1)))
    assert any("unknown key" in error for error in errors), errors
    errors = validate_sequences({"schema_version": 1, "suite_id": "demo", "sequences": "nope"})
    assert any("sequences must be a list" in error for error in errors), errors
    step_extra = _valid_sequence(steps=[{"case_key": "create_order", "bad": 1}])
    errors = validate_sequences(_suite_with(step_extra))
    assert any("unknown key" in error for error in errors), errors


def test_validate_sequences_precondition_shape_is_checked():
    ok = _valid_sequence(preconditions=["已登录", "测试租户"])
    assert validate_sequences(_suite_with(ok)) == []
    bad = _valid_sequence(preconditions="not-a-list")
    assert any("preconditions" in error for error in validate_sequences(_suite_with(bad)))


def test_score_suite_reports_sequence_errors():
    suite = _suite_with(_valid_sequence())
    cases = [{"schema_version": 1, "case_id": "demo/create-1", "title": "创建", "suite_id": "demo",
              "status": "draft", "source": {"case_key": "create_order"},
              "layers": {"required": ["api"]}}]
    score = score_suite(suite, cases)
    assert any("unknown case_key" in error for error in score["suite_errors"])


def test_load_suite_rejects_unknown_sequence_case_key(tmp_path):
    suite_dir = tmp_path / "demo"
    (suite_dir / "cases").mkdir(parents=True)
    (suite_dir / "suite.yaml").write_text(yaml.safe_dump(_suite_with(_valid_sequence())), encoding="utf-8")
    (suite_dir / "cases" / "create.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "case_id": "demo/create-1", "title": "创建", "suite_id": "demo",
        "status": "draft", "source": {"case_key": "create_order"},
        "layers": {"required": ["api"]}, "assertions": {"api": []},
    }), encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_suite(suite_dir)
    assert "unknown case_key" in str(excinfo.value)


def test_load_suite_with_valid_sequence_and_no_sequences_both_load(tmp_path):
    suite_dir = tmp_path / "demo"
    (suite_dir / "cases").mkdir(parents=True)
    (suite_dir / "cases" / "create.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "case_id": "demo/create-1", "title": "创建", "suite_id": "demo",
        "status": "draft", "source": {"case_key": "create_order"},
        "layers": {"required": ["api"]}, "assertions": {"api": []},
    }), encoding="utf-8")
    sequence = _valid_sequence(steps=[{"case_key": "create_order"}])
    plain = _suite_with()
    (suite_dir / "suite.yaml").write_text(yaml.safe_dump(plain), encoding="utf-8")
    suite, cases = load_suite(suite_dir)
    assert "sequences" not in suite and len(cases) == 1
    (suite_dir / "suite.yaml").write_text(yaml.safe_dump(_suite_with(sequence)), encoding="utf-8")
    suite, cases = load_suite(suite_dir)
    assert suite["sequences"][0]["sequence_id"] == "refund-flow"


# ── D1/D3 规划接入 ────────────────────────────────────────────────────────────


def test_build_sequence_plan_marks_ready_blocked_and_invalid_steps():
    suite = _suite_with(_valid_sequence(), **{})
    suite["sequences"] = [_valid_sequence(steps=[
        {"case_key": "create_order"},
        {"case_key": "pay_order", "inputs": {"order_id": "${seq.create_order.order_id}"}},
        {"case_key": "missing_case"},
    ])]
    spec = SimpleNamespace(
        case_id="demo__create_order__abc", verify_status="human_verified", blocked="",
        raw={"canonical_case_key": "create_order", "canonical_case_id": "demo/create-1",
             "execution_source": "approved_canonical"},
    )
    plan = build_sequence_plan(suite, specs=[spec], case_keys=_keys("create_order", "pay_order"))
    assert plan["suite_id"] == "demo"
    assert any("unknown case_key" in error and "missing_case" in error for error in plan["errors"])
    steps = plan["sequences"][0]["steps"]
    assert [step["state"] for step in steps] == ["EXECUTION_READY", "BLOCKED", "INVALID"]
    assert steps[0]["case_id"] == "demo__create_order__abc"
    assert steps[0]["evidence_dir"] == "sequences/refund-flow/steps/00-create_order"
    assert steps[1]["depends_on"] == ["create_order"]
    assert steps[1]["evidence_dir"] == "sequences/refund-flow/steps/01-pay_order"
    assert "missing_case" in steps[2]["reason"]


def test_write_sequence_plan_creates_json_and_markdown(tmp_path):
    suite = _suite_with(_valid_sequence(steps=[{"case_key": "create_order"}]))
    plan = build_sequence_plan(suite, specs=[], case_keys=_keys("create_order"))
    path = write_sequence_plan(plan, tmp_path)
    assert path == tmp_path / "sequence_plan.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["sequences"][0]["sequence_id"] == "refund-flow"
    markdown = (tmp_path / "sequence_plan.md").read_text(encoding="utf-8")
    assert "refund-flow" in markdown and "create_order" in markdown
    explicit = tmp_path / "nested" / "custom_plan.json"
    assert write_sequence_plan(plan, explicit) == explicit
    assert explicit.is_file()


def test_build_execution_plan_without_sequences_has_no_sequence_fields(tmp_path):
    from core.suite_context import SuiteContext
    from core.suite_execution import build_execution_plan

    workspace = tmp_path / "workspace"
    suite_dir = workspace / "suites" / "demo"
    suite_dir.mkdir(parents=True)
    suite = {"schema_version": 1, "suite_id": "demo", "environment": "test"}
    (suite_dir / "suite.yaml").write_text(yaml.safe_dump(suite), encoding="utf-8")
    _, report = build_execution_plan(suite, [], SuiteContext.create(suite_dir, workspace), suite_dir)
    assert "sequences" not in report
    assert "sequence_errors" not in report


def test_build_execution_plan_includes_sequences_when_declared(tmp_path):
    from core.suite_context import SuiteContext
    from core.suite_execution import build_execution_plan

    workspace = tmp_path / "workspace"
    suite_dir = workspace / "suites" / "demo"
    suite_dir.mkdir(parents=True)
    suite = _suite_with(_valid_sequence(steps=[
        {"case_key": "create_order"},
        {"case_key": "pay_order", "inputs": {"order_id": "${seq.create_order.order_id}"}},
    ]))
    (suite_dir / "suite.yaml").write_text(yaml.safe_dump(suite), encoding="utf-8")
    case = {
        "schema_version": 1, "case_id": "demo/create-1", "title": "创建", "suite_id": "demo",
        "status": "draft", "source": {"case_key": "create_order"},
        "layers": {"required": ["ui"]}, "actions": {"ui": []}, "assertions": {"ui": []},
        "cleanup": {"targets": []}, "approval": {"status": "draft", "content_hash": ""},
    }
    _, report = build_execution_plan(suite, [case], SuiteContext.create(suite_dir, workspace), suite_dir)
    assert report["sequences"][0]["sequence_id"] == "refund-flow"
    steps = report["sequences"][0]["steps"]
    assert steps[0]["state"] == "BLOCKED"
    assert steps[1]["state"] == "INVALID"
    assert any("unknown case_key" in error for error in report["sequence_errors"])


def test_build_suite_plan_includes_sequences_only_when_suite_passed():
    raw = SimpleNamespace(case_id="create_order", name="创建订单", module="订单", tags="",
                          preconditions="", notes="", steps_text="打开页面点击创建", expected_text="成功",
                          level="P0")
    plain = build_suite_plan([raw], [], "cases.xlsx")
    assert "sequences" not in plain
    suite = _suite_with(_valid_sequence(steps=[{"case_key": "create_order"}]))
    planned = build_suite_plan([raw], [], "cases.xlsx", suite=suite)
    assert planned["sequence_errors"] == []
    assert planned["sequences"][0]["steps"][0]["state"] == "BLOCKED"
    assert planned["sequences"][0]["steps"][0]["evidence_dir"] == "sequences/refund-flow/steps/00-create_order"


# ── D2 变量传递 ───────────────────────────────────────────────────────────────


def test_resolve_inputs_substitutes_prior_outputs_and_reports_missing():
    resolved, missing = resolve_inputs(
        {"order_id": "${seq.create_order.order_id}", "note": "static", "count": 3},
        {"create_order": {"order_id": "ORD-1"}},
    )
    assert resolved == {"order_id": "ORD-1", "note": "static", "count": 3}
    assert missing == []

    resolved, missing = resolve_inputs(
        {"order_id": "${seq.create_order.order_id}"}, {"create_order": {}})
    assert resolved == {"order_id": "${seq.create_order.order_id}"}
    assert len(missing) == 1 and "order_id" in missing[0] and "create_order" in missing[0]

    _, missing = resolve_inputs({"order_id": "${seq.create_order.order_id}"}, {})
    assert len(missing) == 1 and "create_order" in missing[0]


def test_sequence_step_id_uses_explicit_or_derived():
    assert sequence_step_id({"case_key": "create_order"}, 0) == "create_order"
    assert sequence_step_id({"case_key": "create_order", "step_id": "create"}, 1) == "create"


# ── D3/D4 执行与判定 ──────────────────────────────────────────────────────────


def _recording_executor(verdicts=None, outputs=None, cleanups=None, calls=None):
    verdicts = verdicts or {}
    if outputs is None:
        outputs = {"create_order": {"order_id": "ORD-1"}}
    cleanups = cleanups or {}
    calls = calls if calls is not None else []

    def _execute(step, inputs, evidence_dir, prior_outputs):
        key = sequence_step_id(step, 0)
        calls.append({"step": key, "inputs": dict(inputs), "evidence_dir": str(evidence_dir)})
        (Path(evidence_dir) / "evidence.txt").write_text(f"{key}:ok", encoding="utf-8")
        result = {"verdict": verdicts.get(key, "PASS"), "outputs": outputs.get(key, {})}
        if key in cleanups:
            result["cleanup"] = cleanups[key]
        return result

    return _execute, calls


def _pass_cleanup(sequence, steps, seq_root):
    return {"status": "PASSED", "residue": 0, "message": "残留 0 行"}


def test_execute_sequence_three_steps_pass_and_each_step_has_evidence(tmp_path):
    sequence = _valid_sequence(steps=[
        {"case_key": "step_one", "step_id": "create_order"},
        {"case_key": "pay_order", "step_id": "pay_order", "inputs": {"order_id": "${seq.create_order.order_id}"}},
        {"case_key": "refund_order", "step_id": "refund_order",
         "inputs": {"order_id": "${seq.create_order.order_id}"}},
    ])
    executor, calls = _recording_executor(
        outputs={"create_order": {"order_id": "ORD-9"}})
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=_pass_cleanup)
    assert result["verdict"] == "PASS"
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "PASS", "PASS"]
    assert result["cleanup"]["status"] == "PASSED" and result["cleanup"]["residue"] == 0
    assert [call["step"] for call in calls] == ["create_order", "pay_order", "refund_order"]
    assert calls[1]["inputs"]["order_id"] == "ORD-9"
    evidence_dirs = [row["evidence_dir"] for row in result["steps"]]
    assert len(set(evidence_dirs)) == 3
    for row, call in zip(result["steps"], calls):
        step_dir = Path(call["evidence_dir"])
        assert step_dir.is_dir()
        assert (step_dir / "evidence.txt").is_file()
        assert (step_dir / "step.json").is_file()
        payload = json.loads((step_dir / "step.json").read_text(encoding="utf-8"))
        assert payload["step_id"] == row["step_id"]
        assert payload["verdict"] == "PASS"
        assert payload["inputs"] == row["inputs"]
    plan_path = tmp_path / "sequences" / "refund-flow" / "sequence_plan.json"
    assert plan_path.is_file()
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert plan["verdict"] == "PASS"
    assert [row["evidence_dir"] for row in plan["steps"]] == evidence_dirs
    assert (tmp_path / "sequences" / "refund-flow" / "sequence_report.md").is_file()


def test_execute_sequence_stop_policy_marks_following_skipped_never_pass(tmp_path):
    sequence = _valid_sequence(fail_policy="stop")
    executor, calls = _recording_executor(verdicts={"pay_order": "FAIL"})
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=_pass_cleanup)
    assert result["verdict"] == "FAIL"
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "FAIL", "SKIPPED"]
    assert [call["step"] for call in calls] == ["create_order", "pay_order"]
    assert "SKIPPED" in result["steps"][2]["reason"]
    assert any("pay_order" in reason for reason in result["reasons"])
    assert any("SKIPPED" in reason or "skipped" in reason for reason in result["reasons"])


def test_execute_sequence_continue_policy_runs_following_steps_but_fails(tmp_path):
    sequence = _valid_sequence(fail_policy="continue")
    executor, calls = _recording_executor(verdicts={"pay_order": "FAIL"})
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=_pass_cleanup)
    assert result["verdict"] == "FAIL"
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "FAIL", "PASS"]
    assert [call["step"] for call in calls] == ["create_order", "pay_order", "refund_order"]


def test_execute_sequence_missing_variable_blocks_step_without_guessing(tmp_path):
    sequence = _valid_sequence(fail_policy="continue")
    executor, calls = _recording_executor(outputs={"create_order": {}})
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=_pass_cleanup)
    assert result["verdict"] == "INCONCLUSIVE"
    assert result["steps"][0]["verdict"] == "PASS"
    assert result["steps"][1]["verdict"] == "BLOCKED"
    assert "order_id" in result["steps"][1]["reason"]
    assert "create_order" in result["steps"][1]["reason"]
    assert [call["step"] for call in calls] == ["create_order", "refund_order"]


def test_execute_sequence_missing_variable_under_stop_skips_rest(tmp_path):
    sequence = _valid_sequence(fail_policy="stop")
    executor, calls = _recording_executor(outputs={"create_order": {}})
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=_pass_cleanup)
    assert result["verdict"] == "INCONCLUSIVE"
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "BLOCKED", "SKIPPED"]
    assert [call["step"] for call in calls] == ["create_order"]


def test_execute_sequence_skips_blocked_step_outputs_for_later_steps(tmp_path):
    sequence = _valid_sequence(steps=[
        {"case_key": "create_order"},
        {"case_key": "pay_order", "inputs": {"order_id": "${seq.create_order.order_id}"}},
        {"case_key": "refund_order", "inputs": {"order_id": "${seq.pay_order.order_id}"}},
    ], fail_policy="continue")
    executor, calls = _recording_executor(outputs={"create_order": {"order_id": "ORD-1"}})
    # pay_order PASS but produces no order_id -> refund_order cannot resolve -> BLOCKED
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=_pass_cleanup)
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "PASS", "BLOCKED"]
    assert result["verdict"] == "INCONCLUSIVE"


def test_execute_sequence_cleanup_residue_downgrades_pass(tmp_path):
    executor, _ = _recording_executor()

    def dirty(sequence, steps, seq_root):
        return {"status": "FAILED", "residue": 2, "message": "残留 2 行"}

    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=dirty)
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "PASS", "PASS"]
    assert result["verdict"] == "FAIL"
    assert result["cleanup"]["residue"] == 2
    assert any("清理" in reason or "残留" in reason for reason in result["reasons"])

    def passed_with_residue(sequence, steps, seq_root):
        return {"status": "PASSED", "residue": 3, "message": "假 PASSED 但残留 3"}

    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=passed_with_residue)
    assert result["verdict"] == "FAIL"


def test_execute_sequence_cleanup_unverified_is_inconclusive(tmp_path):
    executor, _ = _recording_executor()

    def needs_config(sequence, steps, seq_root):
        return {"status": "NEEDS_CONFIG", "residue": None, "message": "缺少清理连接"}

    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=needs_config)
    assert result["verdict"] == "INCONCLUSIVE"
    assert any("清理" in reason for reason in result["reasons"])


def test_execute_sequence_cleanup_exception_is_not_pass(tmp_path):
    executor, _ = _recording_executor()

    def boom(sequence, steps, seq_root):
        raise RuntimeError("db down")

    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=boom)
    assert result["verdict"] != "PASS"
    assert result["cleanup"]["status"] == "FAILED"


def test_execute_sequence_without_cleanup_callback_requires_step_cleanups(tmp_path):
    executor, _ = _recording_executor(cleanups={"create_order": {"status": "PASSED", "residue": 0}})
    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path)
    assert result["cleanup"]["status"] == "PASSED"
    assert result["verdict"] == "PASS"

    executor, _ = _recording_executor(cleanups={"create_order": {"status": "PASSED", "residue": 1}})
    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path)
    assert result["verdict"] == "FAIL"

    executor, _ = _recording_executor(cleanups={"create_order": {"status": "FAILED", "residue": 0}})
    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path)
    assert result["verdict"] == "FAIL"

    executor, _ = _recording_executor(cleanups={"create_order": {"status": "NEEDS_CONFIG", "residue": None}})
    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path)
    assert result["verdict"] == "INCONCLUSIVE"


def test_execute_sequence_read_only_without_any_cleanup_can_pass(tmp_path):
    executor, _ = _recording_executor()
    result = execute_sequence(_valid_sequence(), step_executor=executor, evidence_root=tmp_path)
    assert result["cleanup"]["status"] == "NOT_REQUIRED"
    assert result["verdict"] == "PASS"


def test_execute_sequence_case_scope_cleanup_is_checked_per_step(tmp_path):
    sequence = _valid_sequence(cleanup_scope="case")
    executor, _ = _recording_executor(cleanups={
        "create_order": {"status": "PASSED", "residue": 0},
        "pay_order": {"status": "PASSED", "residue": 1},
    })
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path)
    assert result["verdict"] == "FAIL"
    assert any("pay_order" in reason for reason in result["reasons"])

    executor, _ = _recording_executor(cleanups={
        "create_order": {"status": "PASSED", "residue": 0},
        "pay_order": {"status": "PASSED", "residue": 0},
        "refund_order": {"status": "PASSED", "residue": 0},
    })
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path)
    assert result["verdict"] == "PASS"

    executor, _ = _recording_executor(cleanups={
        "create_order": {"status": "NEEDS_CONFIG", "residue": None},
    })
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path)
    assert result["verdict"] == "INCONCLUSIVE"


def test_execute_sequence_preserves_declared_order(tmp_path):
    sequence = _valid_sequence(steps=[
        {"case_key": "z_case", "step_id": "z"},
        {"case_key": "a_case", "step_id": "a"},
        {"case_key": "m_case", "step_id": "m"},
    ])
    executor, calls = _recording_executor()
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path,
                              sequence_cleanup=_pass_cleanup)
    assert [row["step_id"] for row in result["steps"]] == ["z", "a", "m"]
    assert [call["step"] for call in calls] == ["z", "a", "m"]
    assert [row["evidence_dir"] for row in result["steps"]] == [
        "sequences/refund-flow/steps/00-z",
        "sequences/refund-flow/steps/01-a",
        "sequences/refund-flow/steps/02-m",
    ]


def test_execute_sequence_executor_exception_is_fail_and_stops(tmp_path):
    def broken(step, inputs, evidence_dir, prior_outputs):
        raise RuntimeError("boom")

    result = execute_sequence(_valid_sequence(fail_policy="stop"), step_executor=broken,
                              evidence_root=tmp_path, sequence_cleanup=_pass_cleanup)
    assert result["verdict"] == "FAIL"
    assert [row["verdict"] for row in result["steps"]] == ["FAIL", "SKIPPED", "SKIPPED"]


def test_evaluate_sequence_verdict_without_steps_is_inconclusive():
    verdict = evaluate_sequence_verdict([], {"status": "PASSED", "residue": 0, "scope": "sequence"})
    assert verdict["verdict"] == "INCONCLUSIVE"


# ── D5 端到端：真实 local_case_runner + mock 能力包 ───────────────────────────


def _v2_case(case_id, title, capability, inputs, expected_state, api_status):
    return {
        "schema_version": 2, "case_id": case_id, "title": title,
        "traceability": {"requirements": ["R1"]}, "intent": {"under_test": capability},
        "preconditions": [], "action": {"capability": capability, "inputs": inputs},
        "actors": {"operator": {"role": "creator"}},
        "oracles": [
            {"id": "api", "subject": "api.status", "operator": "equals",
             "expected": api_status, "proof": "api"},
            {"id": "db", "subject": "db.state", "operator": "equals",
             "expected": expected_state, "proof": "db"},
        ],
        "layers": {"required": ["api", "db"]},
    }


def test_sequence_end_to_end_three_cases_with_plan_and_step_evidence(tmp_path):
    store = MockRequirementStore(tmp_path / "requirements.sqlite")
    pack = build_pack(store)
    cases_by_key = {
        "create": _v2_case("REQ-CREATE", "创建需求", "requirement.create",
                           {"amount": 10, "department": "采购", "marker": "M-SEQ"}, "DRAFT", 201),
        "submit": _v2_case("REQ-SUBMIT", "提交需求", "requirement.submit", {}, "SUBMITTED", 200),
        "approve": _v2_case("REQ-APPROVE", "审批需求", "requirement.approve", {}, "APPROVED", 200),
    }
    sequence = {
        "sequence_id": "requirement-flow",
        "goal": "创建→提交→审批",
        "steps": [
            {"case_key": "create"},
            {"case_key": "submit", "inputs": {"requirement_id": "${seq.create.requirement.id}"}},
            {"case_key": "approve", "inputs": {"requirement_id": "${seq.submit.requirement.id}"}},
        ],
        "fail_policy": "stop",
        "cleanup_scope": "sequence",
    }
    suite = {"schema_version": 1, "suite_id": "req-suite", "environment": "test",
             "sequences": [sequence]}
    assert validate_suite(suite, case_keys=set(cases_by_key)) == []

    evidence_root = tmp_path / "reports"
    plan = build_sequence_plan(suite, specs=[], case_keys=set(cases_by_key))
    write_sequence_plan(plan, evidence_root / "sequence_plan.json")
    assert (evidence_root / "sequence_plan.json").is_file()

    executor = make_case_step_executor(cases_by_key, pack)

    def cleanup_fn(sequence_cfg, steps, seq_root):
        deleted = store.cleanup("M-SEQ")
        residue = store.residue("M-SEQ")
        return {"status": "PASSED" if residue == 0 else "FAILED", "residue": residue,
                "message": f"delete={deleted}, residue={residue}"}

    result = execute_sequence(sequence, step_executor=executor, evidence_root=evidence_root,
                              sequence_cleanup=cleanup_fn)
    assert result["verdict"] == "PASS"
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "PASS", "PASS"]
    assert result["steps"][1]["inputs"]["requirement_id"].startswith("req-")
    assert result["steps"][2]["inputs"]["requirement_id"].startswith("req-")
    assert result["cleanup"]["status"] == "PASSED" and result["cleanup"]["residue"] == 0
    for row in result["steps"]:
        step_dir = evidence_root / row["evidence_dir"]
        assert (step_dir / "step.json").is_file()
        assert (step_dir / "case_result.json").is_file()
        case_result = json.loads((step_dir / "case_result.json").read_text(encoding="utf-8"))
        assert case_result["verdict"] == "PASS"
    assert len({row["evidence_dir"] for row in result["steps"]}) == 3
    stored = json.loads((evidence_root / "sequences" / "requirement-flow" / "sequence_plan.json")
                        .read_text(encoding="utf-8"))
    assert stored["verdict"] == "PASS"
    # 验收 ④：清理 PASSED + 残留 0 才通过；残留 > 0 时不能 PASS。
    store.create(amount=1, department="采购", marker="M-SEQ")
    residue = store.residue("M-SEQ")
    assert residue == 1
    bad_cleanup = {"status": "FAILED", "residue": residue}
    failed = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path / "reports2",
                              sequence_cleanup=lambda *_: bad_cleanup)
    assert failed["verdict"] == "FAIL"
    store.close()


def test_sequence_end_to_end_middle_case_failure_skips_remaining(tmp_path):
    store = MockRequirementStore(tmp_path / "requirements.sqlite")
    pack = build_pack(store)
    cases_by_key = {
        "create": _v2_case("REQ-CREATE", "创建需求", "requirement.create",
                           {"amount": 10, "department": "采购", "marker": "M-FAIL"}, "DRAFT", 201),
        # 故意写错预期状态：SUBMITTED 后实际是 SUBMITTED，但断言期望 APPROVED → FAIL
        "submit": _v2_case("REQ-SUBMIT", "错误预期的提交", "requirement.submit", {}, "APPROVED", 200),
        "approve": _v2_case("REQ-APPROVE", "审批需求", "requirement.approve", {}, "APPROVED", 200),
    }
    sequence = {
        "sequence_id": "req-fail-flow", "goal": "中间失败",
        "steps": [
            {"case_key": "create"},
            {"case_key": "submit", "inputs": {"requirement_id": "${seq.create.requirement.id}"}},
            {"case_key": "approve", "inputs": {"requirement_id": "${seq.create.requirement.id}"}},
        ],
        "fail_policy": "stop", "cleanup_scope": "sequence",
    }
    executor = make_case_step_executor(cases_by_key, pack)
    result = execute_sequence(sequence, step_executor=executor, evidence_root=tmp_path / "reports",
                              sequence_cleanup=lambda *_: {"status": "PASSED", "residue": 0})
    assert [row["verdict"] for row in result["steps"]] == ["PASS", "FAIL", "SKIPPED"]
    assert result["verdict"] == "FAIL"
    skipped = result["steps"][2]
    assert skipped["verdict"] == "SKIPPED" and skipped["verdict"] != "PASS"
    assert skipped["outputs"] == {}
    assert (tmp_path / "reports" / skipped["evidence_dir"] / "step.json").is_file()
    store.close()


# ── D4 验收汇总接入 ───────────────────────────────────────────────────────────


def _seq_summary(verdict="PASS", step_verdicts=None, cleanup=None):
    step_verdicts = step_verdicts or ["PASS", "PASS", "PASS"]
    steps = [{"step_id": f"s{index}", "case_key": f"c{index}", "verdict": value,
              "evidence_dir": f"sequences/flow/steps/{index:02d}-c{index}"}
             for index, value in enumerate(step_verdicts)]
    return {"sequence_id": "flow", "cleanup_scope": "sequence", "steps": steps,
            "cleanup": cleanup or {"scope": "sequence", "status": "PASSED", "residue": 0},
            "verdict": verdict}


def test_evaluate_suite_acceptance_accepts_sequence_only_pass():
    verdict = evaluate_suite_acceptance({"sequences": [_seq_summary()]})
    assert verdict["verdict"] == "PASS"
    assert verdict["reasons"] == []
    assert verdict["metrics"]["sequences"]["flow"] == "PASS"


def test_evaluate_suite_acceptance_sequence_fail_and_inconclusive():
    failed = evaluate_suite_acceptance({"sequences": [_seq_summary(
        verdict="FAIL", step_verdicts=["PASS", "FAIL", "SKIPPED"])]})
    assert failed["verdict"] == "FAIL"
    assert any("flow" in reason for reason in failed["reasons"])

    inconclusive = evaluate_suite_acceptance({"sequences": [_seq_summary(
        verdict="INCONCLUSIVE", step_verdicts=["PASS", "BLOCKED", "PASS"])]})
    assert inconclusive["verdict"] == "INCONCLUSIVE"

    dirty = evaluate_suite_acceptance({"sequences": [_seq_summary(
        cleanup={"scope": "sequence", "status": "FAILED", "residue": 1})]})
    assert dirty["verdict"] == "FAIL"


def test_evaluate_suite_acceptance_without_sequences_is_unchanged():
    summary = {
        "status": "PASSED", "total": 1, "pass": 1, "fail": 0, "needs_input": 0, "skip": 0,
        "coverage": {"total": 1, "strict_oracles": 2, "weak_oracles": 0, "strict_ratio": 1.0,
                     "expectations": {"total": 2, "judgeable": 2, "unresolved": 0, "coverage": 1.0}},
        "run_quality": {"score": 97.5, "grade": "A",
                        "facts": {"cross_layer_requested": 1, "executed_layers": 1}},
        "results": [{"case_id": "A", "status": "PASSED"}],
    }
    verdict = evaluate_suite_acceptance(summary)
    assert verdict["verdict"] == "PASS"
    assert "sequences" not in verdict["metrics"]
    empty = evaluate_suite_acceptance({})
    assert empty["verdict"] == "INCONCLUSIVE"
    assert empty["reasons"] == ["没有可验收的用例结果"]
