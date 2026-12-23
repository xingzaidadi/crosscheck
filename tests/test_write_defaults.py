"""写操作默认放开:默认 authorized_write + 默认 scope,显式开关关闭。"""
import argparse

from core.agent_test_intake import AgentTestRequest, validate_request
from core.ui_agent.risk_policy import assess_action
from core.write_policy import (
    DEFAULT_RISK_POLICY,
    DEFAULT_WRITE_SCOPE,
    effective_write_policy,
    normalize_write_args,
    validate_write_policy,
)


def _decide(policy, allow, scope, action, **kwargs):
    return assess_action(action, policy=policy, allow_write=allow,
                         write_scope=scope, **kwargs)


def test_defaults_authorize_writes_with_a_valid_scope():
    policy, allow, scope = effective_write_policy()
    assert policy == DEFAULT_RISK_POLICY == "authorized_write"
    assert allow is True
    assert scope == DEFAULT_WRITE_SCOPE
    assert validate_write_policy(scope) == []
    decision = _decide(policy, allow, scope,
                       {"action": "fill", "label": "名称", "value": "AUTOTEST-1"})
    assert decision.allowed, decision


def test_read_only_policy_explicitly_closes_writes():
    policy, allow, _ = effective_write_policy("read_only", True, "environment=test")
    assert (policy, allow) == ("read_only", False)
    decision = _decide(policy, allow, "", {"action": "click", "text": "提交"})
    assert not decision.allowed
    assert decision.level == "write"


def test_no_allow_write_closes_writes_even_with_authorized_policy():
    policy, allow, scope = effective_write_policy("authorized_write", False, "")
    assert policy == "authorized_write"
    assert allow is False
    assert scope == ""
    decision = _decide(policy, allow, scope, {"action": "click", "text": "保存"})
    assert not decision.allowed


def test_empty_scope_gets_the_default_scope_but_custom_scope_is_kept():
    _, _, defaulted = effective_write_policy("authorized_write", True, "")
    assert defaulted == DEFAULT_WRITE_SCOPE
    custom = "environment=test; marker=SHOP-42; actions=submit; cleanup=回滚"
    _, _, kept = effective_write_policy("authorized_write", True, custom)
    assert kept == custom


def test_destructive_actions_still_require_their_own_flag():
    policy, allow, scope = effective_write_policy()
    blocked = _decide(policy, allow, scope, {"action": "click", "text": "删除"})
    assert not blocked.allowed
    assert blocked.level == "destructive"
    allowed = _decide(policy, allow, scope, {"action": "click", "text": "删除"},
                      allow_destructive=True)
    assert allowed.allowed


def test_normalize_write_args_defaults_open_and_read_only_flag_closes():
    opened = normalize_write_args(argparse.Namespace())
    assert opened.risk_policy == "authorized_write"
    assert opened.allow_write is True
    assert validate_write_policy(opened.write_scope) == []

    closed = normalize_write_args(argparse.Namespace(read_only=True, allow_write=True))
    assert closed.risk_policy == "read_only"
    assert closed.allow_write is False

    no_write = normalize_write_args(argparse.Namespace(allow_write=False))
    assert no_write.allow_write is False


def test_agent_request_defaults_allow_writes():
    request = AgentTestRequest(url="https://example.test", instruction="提交订单")
    assert request.risk_policy == "authorized_write"
    assert request.allow_write is True
    assert validate_write_policy(request.write_scope) == []
    assert validate_request(request) == []


def test_explicit_empty_scope_still_fails_request_validation():
    request = AgentTestRequest(url="https://example.test", instruction="提交订单",
                               risk_policy="authorized_write", allow_write=True,
                               write_scope="")
    assert validate_request(request)[0]["field"] == "write_scope"


# ── W1: 各入口共享同一套默认(默认放开写,显式开关才关闭) ──────────────


def test_acceptance_run_parser_defaults_allow_writes():
    from scripts import acceptance_run

    parsed = acceptance_run._parser().parse_args(["--cases", "cases.yaml"])
    assert parsed.risk_policy == DEFAULT_RISK_POLICY
    assert parsed.allow_write is True
    assert parsed.read_only is False
    normalized = normalize_write_args(parsed)
    assert normalized.risk_policy == "authorized_write"
    assert validate_write_policy(normalized.write_scope) == []

    closed = normalize_write_args(
        acceptance_run._parser().parse_args(["--cases", "cases.yaml", "--read-only"]))
    assert (closed.risk_policy, closed.allow_write) == ("read_only", False)

    no_write = normalize_write_args(
        acceptance_run._parser().parse_args(["--cases", "cases.yaml", "--no-allow-write"]))
    assert no_write.allow_write is False


def test_run_acceptance_normalizes_write_args_before_execute(tmp_path, monkeypatch):
    from scripts import acceptance_run

    seen = {}

    def fake_execute(args):
        seen.update(risk_policy=args.risk_policy, allow_write=args.allow_write,
                    write_scope=args.write_scope)
        return {"status": "NEEDS_INPUT", "report_dir": str(tmp_path / "none")}

    monkeypatch.setattr(acceptance_run, "execute", fake_execute)
    args = argparse.Namespace(cases="x", run_id="r1", write_scope="",
                              allow_write=True, read_only=False)
    acceptance_run.run_acceptance(args)
    assert seen["risk_policy"] == "authorized_write"
    assert seen["allow_write"] is True
    assert validate_write_policy(seen["write_scope"]) == []


def test_golden_regression_acceptance_execute_defaults_allow_writes(tmp_path, monkeypatch):
    from scripts import acceptance_run, golden_regression

    captured = {}

    def fake_run_acceptance(args):
        captured.update(risk_policy=args.risk_policy, allow_write=args.allow_write,
                        write_scope=args.write_scope, allow_destructive=args.allow_destructive)
        return {"verdict": "INCONCLUSIVE", "report_dir": str(tmp_path / "none"),
                "execution_status": "NEEDS_INPUT"}

    monkeypatch.setattr(acceptance_run, "run_acceptance", fake_run_acceptance)
    golden_regression._acceptance_execute(tmp_path / "cases", {}, workspace=tmp_path, run_id="g1")
    assert captured["risk_policy"] == "authorized_write"
    assert captured["allow_write"] is True
    assert validate_write_policy(captured["write_scope"]) == []
    assert captured["allow_destructive"] is False

    golden_regression._acceptance_execute(
        tmp_path / "cases", {"risk_policy": "read_only"}, workspace=tmp_path, run_id="g2")
    assert (captured["risk_policy"], captured["allow_write"]) == ("read_only", False)


def test_real_ui_acceptance_defaults_allow_writes(tmp_path, monkeypatch):
    import json

    from scripts import real_ui_acceptance

    captured = []

    def fake_run(args):
        captured.append((args.risk_policy, args.allow_write, args.write_scope))
        return {"status": "PASSED", "execution": {"status": "PASSED"}}

    monkeypatch.setattr(real_ui_acceptance, "run", fake_run)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"scenarios": [
        {"id": "s1", "url": "https://example.test", "instruction": "查询列表"},
        {"id": "s2", "url": "https://example.test", "instruction": "查询列表", "read_only": True},
    ]}, ensure_ascii=False), encoding="utf-8")
    real_ui_acceptance.execute_manifest(manifest, tmp_path / "out", workspace=str(tmp_path))
    assert captured[0][0] == "authorized_write" and captured[0][1] is True
    assert validate_write_policy(captured[0][2]) == []
    assert (captured[1][0], captured[1][1]) == ("read_only", False)


def test_build_plan_from_case_defaults_allow_writes():
    from core.case_execution import build_plan_from_case

    case = {"case_id": "TC-W", "steps": [], "oracles": []}
    plan = build_plan_from_case(case)
    assert plan.risk_policy == "authorized_write"
    closed = build_plan_from_case(case, risk_policy="read_only")
    assert closed.risk_policy == "read_only"
    no_write = build_plan_from_case(case, allow_write=False)
    assert no_write.risk_policy == "authorized_write"


def test_build_case_plans_defaults_allow_writes():
    from core.case_orchestration import build_case_plans
    from core.case_source import RawCase

    cases = [RawCase(name="TC-W 新建", steps_text="点击「新建」按钮",
                     expected_text="弹出新建弹框")]
    plan = build_case_plans(cases, "https://example.test")[0]
    assert "write_scope" not in [item.get("id") for item in plan.plan["clarifications"]]
    assert plan.plan["risk_policy"] == "authorized_write"

    closed = build_case_plans(cases, "https://example.test",
                              risk_policy="read_only", allow_write=False)[0]
    assert "write_scope" in [item.get("id") for item in closed.plan["clarifications"]]


def test_make_ui_runner_defaults_allow_writes(tmp_path):
    from core.three_stage_wiring import make_ui_runner

    runner = make_ui_runner(evidence_root=tmp_path)
    assert runner.write_policy[0] == "authorized_write"
    assert runner.write_policy[1] is True
    assert validate_write_policy(runner.write_policy[2]) == []
    closed = make_ui_runner(evidence_root=tmp_path, risk_policy="read_only", allow_write=False)
    assert closed.write_policy[:2] == ("read_only", False)
