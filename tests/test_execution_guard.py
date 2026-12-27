"""B5 执行守卫:默认执行链路强制门禁,前置未过不得进入 execute。

链路:preflight → readiness → session_ensure → snapshot_before → execute
      → verify → cleanup → evidence_sufficiency → verdict
"""
from __future__ import annotations

import json
from pathlib import Path

from core.execution_guard import (GATE_STAGES, POST_STAGES, STAGES, preflight_outcome,
                                  readiness_outcome, run_guard, session_outcome,
                                  write_guard_manifest)


def _ok(_ctx):
    return {"ok": True}


def _fail(reason="未通过", **extra):
    def fn(_ctx):
        return {"ok": False, "reason": reason, **extra}
    return fn


def _all_ok(**overrides):
    stages = {name: _ok for name in POST_STAGES}
    stages.update({"preflight": _ok, "readiness": _ok,
                   "session_ensure": _ok, "snapshot_before": _ok})
    stages.update(overrides)
    return stages


def test_stage_lists_cover_documented_chain():
    assert STAGES == ("preflight", "readiness", "session_ensure", "snapshot_before",
                      "execute", "verify", "cleanup", "evidence_sufficiency", "verdict")
    assert GATE_STAGES == ("preflight", "readiness", "session_ensure", "snapshot_before")
    assert POST_STAGES == ("execute", "verify", "cleanup", "evidence_sufficiency")


def test_preflight_failure_blocks_execute_and_marks_env_error():
    called = []

    def execute(_ctx):
        called.append("execute")
        return {"ok": True}

    stages = _all_ok(preflight=_fail("preflight 未通过维度: db"), execute=execute)
    out = run_guard({"case_id": "TC-1"}, stages=stages, run_id="run-1")

    assert out["verdict"] == "ENV_ERROR"
    assert out["failure_class"] == "ENV_ERROR"
    assert out["passed"] is False
    assert out["entered_execute"] is False
    assert out["stopped_at"] == "preflight"
    assert called == []
    statuses = {item["stage"]: item["status"] for item in out["stages"]}
    assert statuses["preflight"] == "failed"
    for stage in STAGES[1:]:
        assert statuses[stage] == "not_run"
    assert [item["stage"] for item in out["stages"]] == list(STAGES)
    guard = out["run_manifest"]["execution_guard"]
    assert guard["verdict"] == "ENV_ERROR"
    assert guard["passed"] is False
    assert guard["stopped_at"] == "preflight"
    assert [item["stage"] for item in guard["stages"]] == list(STAGES)


def test_readiness_failure_blocks_with_spec_error():
    called = []
    stages = _all_ok(readiness=_fail("用例 TC-1 未就绪: route"),
                     execute=lambda ctx: called.append("execute") or {"ok": True})
    out = run_guard({}, stages=stages)
    assert out["verdict"] == "BLOCKED"
    assert out["failure_class"] == "SPEC_ERROR"
    assert out["stopped_at"] == "readiness"
    assert called == []
    assert out["entered_execute"] is False


def test_session_ensure_failure_blocks_with_auth_failed():
    called = []
    stages = _all_ok(session_ensure=_fail("会话续期失败: migou: 登录失效"),
                     execute=lambda ctx: called.append("execute") or {"ok": True})
    out = run_guard({}, stages=stages)
    assert out["verdict"] == "BLOCKED"
    assert out["failure_class"] == "AUTH_FAILED"
    assert out["stopped_at"] == "session_ensure"
    assert called == []


def test_snapshot_before_failure_blocks_with_env_error():
    called = []
    stages = _all_ok(snapshot_before=_fail("快照比对不一致"),
                     execute=lambda ctx: called.append("execute") or {"ok": True})
    out = run_guard({}, stages=stages)
    assert out["verdict"] == "ENV_ERROR"
    assert out["failure_class"] == "ENV_ERROR"
    assert out["stopped_at"] == "snapshot_before"
    assert called == []


def test_all_gates_pass_runs_full_chain_in_order():
    order = []

    def stage(name):
        def fn(_ctx):
            order.append(name)
            return {"ok": True}
        return fn

    stages = {name: stage(name) for name in STAGES if name != "verdict"}
    out = run_guard({"case_id": "TC-2"}, stages=stages, run_id="run-2")

    assert order == ["preflight", "readiness", "session_ensure", "snapshot_before",
                     "execute", "verify", "cleanup", "evidence_sufficiency"]
    assert out["verdict"] == "PASS"
    assert out["passed"] is True
    assert out["entered_execute"] is True
    assert out["stopped_at"] == ""
    assert [item["stage"] for item in out["stages"]] == list(STAGES)
    assert all(item["status"] == "passed" for item in out["stages"])
    assert out["attribution"] is None
    assert out["review_required"] is False


def test_cleanup_failure_wins_over_execute_failure_and_all_post_stages_run():
    calls = []

    def stage(name, outcome):
        def fn(_ctx):
            calls.append(name)
            return outcome
        return fn

    stages = _all_ok(
        execute=stage("execute", {"ok": False, "verdict": "FAIL", "reason": "断言失败"}),
        verify=stage("verify", {"ok": False, "reason": "校验失败"}),
        cleanup=stage("cleanup", {"ok": False, "reason": "清理残留 2 条"}),
        evidence_sufficiency=stage("evidence", {"ok": True}),
    )
    out = run_guard({}, stages=stages)

    assert calls == ["execute", "verify", "cleanup", "evidence"]
    assert out["verdict"] == "FAIL"
    assert out["failure_class"] == "CLEANUP_FAILED"
    assert out["stopped_at"] == "cleanup"
    assert out["entered_execute"] is True


def test_verify_failure_maps_to_target_fail():
    stages = _all_ok(execute=lambda ctx: {"ok": True, "verdict": "PASS"},
                     verify=_fail("断言失败: 期望 A 实际 B", verdict="FAIL"))
    out = run_guard({}, stages=stages)
    assert out["verdict"] == "FAIL"
    assert out["failure_class"] == "TARGET_FAIL"
    assert out["stopped_at"] == "verify"


def test_evidence_sufficiency_inconclusive_sets_verdict():
    stages = _all_ok(
        execute=lambda ctx: {"ok": True, "verdict": "PASS"},
        evidence_sufficiency=_fail("缺少 db 层证据", verdict="INCONCLUSIVE"))
    out = run_guard({}, stages=stages)
    assert out["verdict"] == "INCONCLUSIVE"
    assert out["failure_class"] == "UNKNOWN"
    assert "证据" in out["reason"]


def test_stage_exception_is_captured_and_classified():
    def boom(_ctx):
        raise TimeoutError("slow")

    out = run_guard({}, stages=_all_ok(session_ensure=boom))
    assert out["verdict"] == "BLOCKED"
    assert out["failure_class"] == "TIMEOUT"
    assert out["stopped_at"] == "session_ensure"
    session_record = next(item for item in out["stages"] if item["stage"] == "session_ensure")
    assert session_record["status"] == "failed"
    assert "异常" in session_record["reason"]


def test_non_blocking_gate_failure_does_not_stop_chain():
    calls = []
    stages = _all_ok(
        preflight=lambda ctx: {"ok": False, "blocking": False, "reason": "告警"},
        execute=lambda ctx: calls.append("execute") or {"ok": True})
    out = run_guard({}, stages=stages)
    assert calls == ["execute"]
    assert out["verdict"] == "PASS"
    preflight_record = next(item for item in out["stages"] if item["stage"] == "preflight")
    assert preflight_record["status"] == "failed"


def test_missing_callbacks_are_recorded_as_skipped():
    out = run_guard({}, stages={"preflight": _ok})
    statuses = {item["stage"]: item["status"] for item in out["stages"]}
    assert statuses["preflight"] == "passed"
    assert statuses["execute"] == "skipped"
    assert out["entered_execute"] is False
    assert out["verdict"] == "PASS"


def test_verdict_callback_can_override_final_verdict():
    stages = _all_ok(verdict=lambda ctx: {"ok": True, "verdict": "PARTIAL_PASS",
                                          "reason": "自定义结论"})
    out = run_guard({}, stages=stages)
    assert out["verdict"] == "PARTIAL_PASS"
    assert out["attribution"] is None
    assert out["passed"] is True
    verdict_record = out["stages"][-1]
    assert verdict_record["stage"] == "verdict"
    assert verdict_record["verdict"] == "PARTIAL_PASS"


def test_failed_guard_without_evidence_requires_manual_review():
    stages = _all_ok(execute=_fail("断言失败", verdict="FAIL"))
    out = run_guard({}, stages=stages)
    assert out["verdict"] == "FAIL"
    assert out["failure_class"] == "TARGET_FAIL"
    assert out["attribution"]["bucket"] == "product_bug"
    assert out["attribution"]["insufficient_evidence"] is True
    assert out["review_required"] is True
    assert out["verdict_confidence"] < 0.7


def test_failed_guard_with_evidence_is_confident_and_not_queued():
    evidence = {"failed_requests": [{"url": "/api/submit", "status": 500}],
                "api_diff": [{"path": "status", "expect": "WAITING", "actual": "DRAFT"}]}
    stages = _all_ok(execute=_fail("接口数据不一致", verdict="FAIL"))
    out = run_guard({"evidence": evidence, "artifacts": {"screenshot": "s.png"}},
                    stages=stages)
    assert out["attribution"]["bucket"] == "product_bug"
    assert out["attribution"]["confidence"] >= 0.7
    assert out["review_required"] is False
    assert out["verdict_confidence"] == out["attribution"]["confidence"]


def test_confidence_threshold_is_configurable():
    evidence = {"failed_requests": [{"url": "/api/submit", "status": 500}],
                "api_diff": [{"path": "status", "expect": "WAITING", "actual": "DRAFT"}]}
    stages = _all_ok(execute=_fail("接口数据不一致", verdict="FAIL"))
    out = run_guard({"evidence": evidence}, stages=stages, confidence_threshold=0.99)
    assert out["attribution"]["threshold"] == 0.99
    assert out["review_required"] is True


def test_write_guard_manifest_persists_guard_result(tmp_path):
    out = run_guard({}, stages={"preflight": _fail("preflight 挂了")}, run_id="r1")
    path = write_guard_manifest(out, tmp_path / "run_manifest.json")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert data["execution_guard"]["verdict"] == "ENV_ERROR"
    assert data["execution_guard"]["run_id"] == "r1"
    assert data["execution_guard"]["case_id"] == ""


def test_run_manifest_merges_existing_manifest():
    out = run_guard({}, stages=_all_ok(), manifest={"schema_version": 1, "suite": "migou"})
    manifest = out["run_manifest"]
    assert manifest["schema_version"] == 1
    assert manifest["suite"] == "migou"
    assert manifest["execution_guard"]["verdict"] == "PASS"


def test_preflight_outcome_reports_failed_dimensions():
    ok = preflight_outcome({"steps": {"db": {"ok": True}, "api": {"ok": True},
                                      "site": {"ok": True}}})
    assert ok["ok"] is True
    bad = preflight_outcome({"steps": {"db": {"ok": True},
                                       "api": {"ok": False, "missing": "x"}}})
    assert bad["ok"] is False
    assert "api" in bad["reason"]
    assert bad["detail"]["failed"] == ["api"]
    assert preflight_outcome({"steps": {}})["ok"] is False
    assert preflight_outcome({})["ok"] is False


def test_readiness_outcome_checks_case_ready_flag():
    ready = readiness_outcome({"TC-1": {"ready": True, "blocked_by": [], "note": "ok"}}, "TC-1")
    assert ready["ok"] is True
    blocked = readiness_outcome({"TC-1": {"ready": False, "blocked_by": ["route"], "note": ""}},
                                "TC-1")
    assert blocked["ok"] is False
    assert "route" in blocked["reason"]
    assert readiness_outcome({}, "TC-1")["ok"] is False


def test_session_outcome_reports_errors_only():
    assert session_outcome([{"site": "migou", "action": "ensured"}])["ok"] is True
    assert session_outcome([{"site": "migou", "action": "skip-manual"}])["ok"] is True
    bad = session_outcome([{"site": "migou", "action": "error", "error": "登录失效"}])
    assert bad["ok"] is False
    assert "登录失效" in bad["reason"]


def test_guard_wires_real_adapters_into_gate_stages():
    stages = {
        "preflight": lambda ctx: preflight_outcome(ctx["preflight"]),
        "readiness": lambda ctx: readiness_outcome(ctx["readiness"], "TC-1"),
        "session_ensure": lambda ctx: session_outcome(ctx["sessions"]),
        "snapshot_before": _ok,
        "execute": _ok,
        "verify": _ok,
        "cleanup": _ok,
        "evidence_sufficiency": _ok,
    }
    ctx = {"preflight": {"steps": {"site": {"ok": True}}},
           "readiness": {"TC-1": {"ready": True, "blocked_by": []}},
           "sessions": [{"site": "migou", "action": "ensured"}]}
    assert run_guard(ctx, stages=stages)["verdict"] == "PASS"
    ctx["readiness"] = {"TC-1": {"ready": False, "blocked_by": ["route"]}}
    out = run_guard(ctx, stages=stages)
    assert out["verdict"] == "BLOCKED"
    assert out["stopped_at"] == "readiness"
