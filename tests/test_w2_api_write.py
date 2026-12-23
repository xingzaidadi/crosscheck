"""W2: API 层写用例编译 + 受控写 API 执行。

覆盖:
1. is_destructive_api:DELETE 或尾段在破坏性白名单(delete/remove/cancel/...)→ True;
   只读方法永不 destructive;
2. 步骤 body: 行 → 请求体(宽松解析:未加引号的标识符是 ${占位符},加引号是字面量),
   解析出的占位符必须有夹具值,否则 blocked_by_data,不编造取值;
3. 写 API 用例(方法非只读)按方法判 write/destructive;匹配 cleanup 契约(含
   marker_field/restore 透传)→ executable,api_calls 带 body;无契约 → CONTRACT_INVALID
   + needs_review,不产出 api_calls;作用于已有夹具且契约未声明 restore →
   WRITE_RESTORE_REQUIRED + needs_review;
4. "成功返回 true/false" → api_value 断言(严格算子 equals);
5. execute_api_calls 写闸门:默认拒绝(WriteBlockedError 是 ValueError 子类)、
   read_only/allow_write=False/空 scope 拒绝、DELETE 需 allow_destructive、
   被拒时 transport 一次都不被调用(整批预检,不留半截副作用);
6. 写请求 marker 注入:body 里的 ${marker} 替换 + 契约 marker_field 顶层字段注入;
   不声明 marker_field 不乱注;不修改调用方传入的 dict;
7. build_plan_from_case 透传 cleanup/case_id;scripts.agent_test 的 API-only 端到端:
   read_only → BLOCKED 且 transport 未调用;authorized_write → 请求体带
   AUTOTEST-<run>-<case> marker 并判 PASSED。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core.api_execution import WriteBlockedError, execute_api_calls
from core.case_execution import build_plan_from_case
from core.case_source import RawCase
from core.case_v2 import validate_v2
from core.casegen import PageProfile, generate_case
from core.oracle_kinds import is_destructive_api

ROOT = Path(__file__).resolve().parent.parent

WRITE_SCOPE = "environment=test; marker=AUTOTEST; actions=create"


def _profile(tmp_path: Path, *, fixtures: dict | None = None,
             placeholders: dict | None = None,
             contracts: list[dict] | None = None) -> PageProfile:
    data: dict = {
        "site": "unit-w2",
        "base_url": "https://x.test",
        "routes": [{"module_regex": "接口", "layer": "api", "url": ""}],
        "fixtures": fixtures if fixtures is not None else {
            "item_id": {"present": True, "value": "42"},
        },
    }
    if placeholders is not None:
        data["api_placeholders"] = placeholders
    if contracts is not None:
        contracts_path = tmp_path / "config" / "cleanup.yaml"
        contracts_path.parent.mkdir(parents=True, exist_ok=True)
        contracts_path.write_text(yaml.safe_dump({"contracts": contracts}, allow_unicode=True),
                                  encoding="utf-8")
        data["cleanup_contracts"] = "../config/cleanup.yaml"
    path = tmp_path / "profiles" / "page.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def _write_contract(**overrides) -> dict:
    contract = {
        "id": "unit-write",
        "module_regex": "接口",
        "allowed_tables": ["items"],
        "targets": [{"table": "items", "column": "name"}],
        "marker": "AUTOTEST-${run}-${case_id}",
        "marker_field": "name",
    }
    contract.update(overrides)
    return contract


def _case(profile: PageProfile, *, steps: str, expected: str, name: str = "TC-W2"):
    return generate_case(RawCase(name=name, module="接口", steps_text=steps,
                                 expected_text=expected), profile)


# ── 1. is_destructive_api ────────────────────────────────────────────


def test_destructive_api_detection():
    assert is_destructive_api("DELETE", "/api/items/42") is True
    assert is_destructive_api("POST", "/api/items/42/delete") is True
    assert is_destructive_api("PUT", "/api/items/42/remove") is True
    assert is_destructive_api("POST", "/api/items/42/cancel") is True
    assert is_destructive_api("GET", "/api/items/42/delete") is False
    assert is_destructive_api("POST", "/api/items/page") is False
    assert is_destructive_api("POST", "/api/items/42/submit") is False
    assert is_destructive_api("PUT", "/api/items/42") is False
    assert is_destructive_api("", "") is False


# ── 2. body 解析 ─────────────────────────────────────────────────────


def test_parse_body_text_shorthand_identifiers_become_placeholders(tmp_path):
    from core.casegen import _parse_body_text

    parsed = _parse_body_text("{ templates: [{templateCode, templateVersion}] }")
    assert parsed == {"templates": [{"templateCode": "${templateCode}",
                                     "templateVersion": "${templateVersion}"}]}
    assert _parse_body_text('{"a": 1, "b": [true, null], "c": "x"}') == {
        "a": 1, "b": [True, None], "c": "x"}
    assert _parse_body_text("{ name: 'AUTOTEST-${marker}', count: 2, ok: false }") == {
        "name": "AUTOTEST-${marker}", "count": 2, "ok": False}
    assert _parse_body_text("") is None


def test_body_line_attaches_to_api_call(tmp_path):
    profile = _profile(tmp_path, contracts=[_write_contract()])
    gen = _case(
        profile,
        steps=("1. POST /api/items/create\n"
               "2. body: { name: 'AUTOTEST-${marker}', kind: 'MANUAL' }"),
        expected="1. 成功返回 true",
    )
    call = gen.case.get("api_calls", [{}])[0] if gen.case.get("api_calls") else None
    assert call is not None, [i.code for i in gen.issues]
    assert call["body"] == {"name": "AUTOTEST-${marker}", "kind": "MANUAL"}
    assert call["params"] == {}


def test_body_placeholder_without_fixture_blocks_by_data(tmp_path):
    profile = _profile(tmp_path, contracts=[_write_contract()])
    gen = _case(
        profile,
        steps=("1. POST /api/items/create\n"
               "2. body: { templates: [{templateCode, templateVersion}] }"),
        expected="1. 返回 {id, estimationCode}",
    )
    assert gen.status == "blocked_by_data"
    assert "api_calls" not in gen.case
    missing = {item.key for item in gen.data if item.status == "missing"}
    assert {"templateCode", "templateVersion"} <= missing
    assert "CONTRACT_INVALID" not in {i.code for i in gen.issues}


# ── 3. 写 API 编译:契约匹配 / 缺失 / 已有夹具 ────────────────────────


def test_write_api_case_with_cleanup_contract_is_executable(tmp_path):
    profile = _profile(tmp_path, contracts=[_write_contract()])
    gen = _case(
        profile,
        steps=("1. POST /api/items/create\n"
               "2. body: { kind: 'MANUAL' }"),
        expected="1. 成功返回 true\n2. 必含字段：id/name",
        name="TC-W2-CREATE",
    )
    case = gen.case
    assert gen.status == "executable", [i.code for i in gen.issues]
    assert case["risk"] == "write" and case["write_risk"] is True
    assert case["destructive_risk"] is False
    assert case["intent"]["scenario"] == "write"
    assert case["cleanup"]["marker_field"] == "name"
    assert case["cleanup"]["contract"] == "unit-write"
    assert case["cleanup"]["marker"] == "AUTOTEST-${run}-${case_id}"
    assert case["api_calls"][0]["method"] == "POST"
    assert case["api_calls"][0]["path"] == "/api/items/create"
    assert case["api_calls"][0]["body"] == {"kind": "MANUAL"}
    kinds = [o["kind"] for o in case["oracles"]]
    assert kinds.count("api_value") == 1 and kinds.count("api_field") == 2
    value = next(o for o in case["oracles"] if o["kind"] == "api_value")
    assert value["operator"] == "equals" and value["expected"] is True
    assert value["exec"]["path_template"] == "/api/items/create"
    assert value["exec"]["method"] == "POST"
    assert "path" not in value["exec"]
    assert validate_v2(case) == []


def test_write_api_case_without_cleanup_contract_is_contract_invalid(tmp_path):
    profile = _profile(tmp_path)
    gen = _case(
        profile,
        steps="1. POST /api/items/create\n2. body: { kind: 'MANUAL' }",
        expected="1. 成功返回 true",
    )
    assert gen.status == "needs_review"
    codes = {i.code for i in gen.issues}
    assert "CONTRACT_INVALID" in codes
    assert "API_WRITE_UNSUPPORTED" not in codes
    assert "cleanup" not in gen.case
    assert "api_calls" not in gen.case
    assert gen.case["risk"] == "write"


def test_write_api_on_existing_fixture_requires_restore_declaration(tmp_path):
    profile = _profile(tmp_path, placeholders={"id": "item_id"},
                       contracts=[_write_contract()])
    gen = _case(
        profile,
        steps="1. POST /api/items/{id}/submit（无请求体）",
        expected="1. 成功返回 true",
    )
    assert gen.status == "needs_review"
    codes = {i.code for i in gen.issues}
    assert "WRITE_RESTORE_REQUIRED" in codes
    assert "CONTRACT_INVALID" not in codes
    assert "api_calls" not in gen.case
    assert gen.case["cleanup"]["marker_field"] == "name"
    assert validate_v2(gen.case) == []


def test_write_api_on_existing_fixture_runs_when_contract_declares_restore(tmp_path):
    contract = _write_contract(restore={"strategy": "snapshot"})
    profile = _profile(tmp_path, placeholders={"id": "item_id"}, contracts=[contract])
    gen = _case(
        profile,
        steps="1. POST /api/items/{id}/submit（无请求体）",
        expected="1. 成功返回 true",
    )
    assert gen.status == "executable", [i.code for i in gen.issues]
    assert gen.case["api_calls"][0]["path"] == "/api/items/42/submit"
    assert gen.case["cleanup"]["restore"] == {"strategy": "snapshot"}
    assert "WRITE_RESTORE_REQUIRED" not in {i.code for i in gen.issues}


def test_delete_api_call_marks_destructive(tmp_path):
    profile = _profile(tmp_path, contracts=[_write_contract()])
    gen = _case(
        profile,
        steps="1. DELETE /api/items/42\n2. 校验返回结果",
        expected="1. 成功返回 true",
    )
    case = gen.case
    assert gen.status == "executable", [i.code for i in gen.issues]
    assert case["risk"] == "write"
    assert case["destructive_risk"] is True
    assert case["api_calls"][0]["method"] == "DELETE"
    assert validate_v2(case) == []


def test_readonly_api_case_keeps_readonly_risk_and_no_cleanup(tmp_path):
    profile = _profile(tmp_path, placeholders={"id": "item_id"})
    gen = _case(
        profile,
        steps="1. GET /api/items/{id}",
        expected="1. 返回 IItemDetail 结构\n2. 必含字段：id/name",
    )
    assert gen.status == "executable"
    assert gen.case["risk"] == "read_only" and gen.case["write_risk"] is False
    assert "cleanup" not in gen.case
    assert "body" not in gen.case["api_calls"][0]


def test_build_plan_from_case_carries_cleanup_and_case_id(tmp_path):
    profile = _profile(tmp_path, contracts=[_write_contract()])
    case = _case(
        profile,
        steps="1. POST /api/items/create\n2. body: { kind: 'MANUAL' }",
        expected="1. 成功返回 true",
        name="TC-W2-PLAN",
    ).case
    plan = build_plan_from_case(case, url=case["action"]["inputs"]["url"])
    assert plan.case_id == "TC-W2-PLAN"
    assert plan.cleanup["marker_field"] == "name"
    assert plan.cleanup["marker"] == "AUTOTEST-${run}-${case_id}"
    assert plan.api_calls[0]["body"] == {"kind": "MANUAL"}
    restored = type(plan).from_dict(plan.to_dict())
    assert restored.cleanup["marker_field"] == "name"
    assert restored.case_id == "TC-W2-PLAN"


# ── 5. execute_api_calls 写闸门 ──────────────────────────────────────


def _recorder():
    seen: list[dict] = []

    def transport(method, url, *, json_body=None, headers=None, timeout=None):
        seen.append({"method": method, "url": url, "json_body": json_body})
        return {"status": 200, "headers": {"Content-Type": "application/json"},
                "text": json.dumps({"success": True}), "url": url}

    return seen, transport


def _write_call(path="/api/items/create", **extra):
    call = {"method": "POST", "path": path, "params": {}}
    call.update(extra)
    return call


def test_write_call_blocked_without_write_authorization():
    seen, transport = _recorder()
    assert issubclass(WriteBlockedError, ValueError)
    cases = [
        {},
        {"policy": "read_only", "allow_write": True, "write_scope": WRITE_SCOPE},
        {"policy": "authorized_write", "allow_write": False, "write_scope": WRITE_SCOPE},
        {"policy": "authorized_write", "allow_write": True, "write_scope": ""},
        {"policy": "authorized_write", "allow_write": True, "write_scope": "   "},
    ]
    for kwargs in cases:
        with pytest.raises(WriteBlockedError) as info:
            execute_api_calls([_write_call()], base_url="https://x.test",
                              transport=transport, **kwargs)
        assert "写" in str(info.value)
    assert seen == []


def test_write_call_is_sent_with_authorized_write_and_scope():
    seen, transport = _recorder()
    outcome = execute_api_calls(
        [_write_call()], base_url="https://x.test", transport=transport,
        policy="authorized_write", allow_write=True, write_scope=WRITE_SCOPE)
    assert len(seen) == 1
    assert seen[0]["method"] == "POST"
    assert seen[0]["url"] == "https://x.test/api/items/create"
    assert seen[0]["json_body"] == {}
    assert outcome["calls"] == [{"method": "POST", "url": "https://x.test/api/items/create",
                                 "status": 200, "ok": True}]


def test_delete_call_needs_allow_destructive():
    seen, transport = _recorder()
    call = {"method": "DELETE", "path": "/api/items/42", "params": {}}
    with pytest.raises(WriteBlockedError) as info:
        execute_api_calls([call], base_url="https://x.test", transport=transport,
                          policy="authorized_write", allow_write=True,
                          write_scope=WRITE_SCOPE)
    assert "破坏性" in str(info.value) or "destructive" in str(info.value).lower()
    assert seen == []
    execute_api_calls([call], base_url="https://x.test", transport=transport,
                      policy="authorized_write", allow_write=True,
                      write_scope=WRITE_SCOPE, allow_destructive=True)
    assert [item["method"] for item in seen] == ["DELETE"]


def test_blocked_write_in_batch_prevents_earlier_calls_from_sending():
    seen, transport = _recorder()
    calls = [{"method": "GET", "path": "/api/items/42", "params": {}},
             _write_call()]
    with pytest.raises(WriteBlockedError):
        execute_api_calls(calls, base_url="https://x.test", transport=transport,
                          policy="read_only", allow_write=False)
    assert seen == []


def test_put_and_patch_params_are_sent_as_json_body():
    seen, transport = _recorder()
    execute_api_calls(
        [{"method": "PUT", "path": "/api/items/42", "params": {"kind": "X"}},
         {"method": "PATCH", "path": "/api/items/42", "params": {"kind": "Y"}}],
        base_url="https://x.test", transport=transport,
        policy="authorized_write", allow_write=True, write_scope=WRITE_SCOPE)
    assert [item["json_body"] for item in seen] == [{"kind": "X"}, {"kind": "Y"}]


# ── 6. marker 注入 ───────────────────────────────────────────────────


def test_write_body_marker_placeholder_and_marker_field_injection():
    seen, transport = _recorder()
    body = {"name": "${marker}", "kind": "MANUAL"}
    call = _write_call(body=body)
    execute_api_calls([call], base_url="https://x.test", transport=transport,
                      policy="authorized_write", allow_write=True,
                      write_scope=WRITE_SCOPE, marker="AUTOTEST-run1-TC1")
    assert seen[-1]["json_body"] == {"name": "AUTOTEST-run1-TC1", "kind": "MANUAL"}
    assert call["body"] == {"name": "${marker}", "kind": "MANUAL"}

    execute_api_calls([_write_call(body={"kind": "MANUAL"})], base_url="https://x.test",
                      transport=transport, policy="authorized_write", allow_write=True,
                      write_scope=WRITE_SCOPE, marker="AUTOTEST-run1-TC1",
                      marker_field="name")
    assert seen[-1]["json_body"] == {"kind": "MANUAL", "name": "AUTOTEST-run1-TC1"}

    # 契约没声明 marker_field、body 也没占位 → 不乱注字段
    execute_api_calls([_write_call(body={"kind": "MANUAL"})], base_url="https://x.test",
                      transport=transport, policy="authorized_write", allow_write=True,
                      write_scope=WRITE_SCOPE, marker="AUTOTEST-run1-TC1")
    assert seen[-1]["json_body"] == {"kind": "MANUAL"}


def test_readonly_calls_never_get_marker_injected():
    seen, transport = _recorder()
    execute_api_calls([{"method": "POST", "path": "/api/items/page",
                        "params": {"pageNum": 1}}],
                      base_url="https://x.test", transport=transport,
                      marker="AUTOTEST-run1-TC1", marker_field="name")
    assert seen[-1]["json_body"] == {"pageNum": 1}


# ── 7. scripts.agent_test API-only 端到端(写策略 + marker) ───────────


def test_api_only_write_plan_blocks_under_read_only_and_sends_marker_when_authorized(
        tmp_path, monkeypatch):
    from core import api_execution
    from core.workspace import set_workspace, workspace_root
    from scripts.agent_test import run as run_agent_test

    workspace = tmp_path / "workspace"
    (workspace / "profiles").mkdir(parents=True)
    (workspace / "config").mkdir(parents=True)
    (workspace / "config" / "cleanup.yaml").write_text(
        yaml.safe_dump({"contracts": [_write_contract()]}, allow_unicode=True),
        encoding="utf-8")
    (workspace / "profiles" / "e2e-w2.yaml").write_text(yaml.safe_dump({
        "site": "e2e-w2", "base_url": "https://x.test",
        "routes": [{"module_regex": "接口", "layer": "api", "url": ""}],
        "fixtures": {}, "cleanup_contracts": "../config/cleanup.yaml",
    }, allow_unicode=True), encoding="utf-8")
    profile = PageProfile.load(workspace / "profiles" / "e2e-w2.yaml")
    case = _case(profile,
                 steps="1. POST /api/items/create\n2. body: { kind: 'MANUAL' }",
                 expected="1. 成功返回 true\n2. 必含字段：id",
                 name="TC-W2-E2E").case
    assert case.get("api_calls"), [i["code"] for i in case["issues"]]
    plan = build_plan_from_case(case, url=case["action"]["inputs"]["url"])
    state = workspace / "state.json"
    state.write_text(json.dumps({"cookies": [
        {"name": "sid", "value": "ok", "domain": "x.test", "path": "/"}],
        "origins": []}), encoding="utf-8")

    sent: list[dict] = []

    def fake_transport(method, url, *, json_body=None, headers=None, timeout=None):
        sent.append({"method": method, "url": url, "json_body": json_body})
        return {"status": 200, "headers": {"Content-Type": "application/json"},
                "text": json.dumps({"success": True, "id": 7}), "url": url}

    monkeypatch.setattr(api_execution, "_default_transport", fake_transport)
    previous = workspace_root()
    try:
        def _args(**overrides):
            values = dict(url="https://x.test", instruction=plan.source_instruction,
                          answer=None, workspace=str(workspace), role="default",
                          site="e2e-w2", session=str(state), risk_policy="read_only",
                          allow_write=False, write_scope="", allow_destructive=False,
                          run_id="w2-run-1", max_steps=10, headed=False, no_persist=True,
                          no_session_refresh=True, interactive_login=False,
                          browser="chromium", plan=plan)
            values.update(overrides)
            return SimpleNamespace(**values)

        blocked = run_agent_test(_args())
        assert blocked["status"] == "BLOCKED", blocked.get("execution")
        assert sent == []
        assert "写" in (blocked["execution"]["error"] or "")
        assert blocked["layers"]["api"]["status"] == "NEEDS_CONFIG"

        report = run_agent_test(_args(risk_policy="authorized_write", allow_write=True,
                                      write_scope=WRITE_SCOPE, run_id="w2-run-2"))
        assert report["status"] == "PASSED", report.get("execution")
        assert len(sent) == 1
        assert sent[0]["method"] == "POST"
        assert sent[0]["url"] == "https://x.test/api/items/create"
        assert sent[0]["json_body"] == {
            "kind": "MANUAL", "name": "AUTOTEST-w2-run-2-TC-W2-E2E"}
        assert report["layers"]["api"]["status"] == "PASSED"
    finally:
        set_workspace(previous)
