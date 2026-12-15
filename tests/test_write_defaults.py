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
