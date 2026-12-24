"""增量 C:风险 / 假设 / 疑问三清单结构化(clarifications)。

覆盖规划 C1–C5 与验收口径:
① 含模糊词、缺角色、写操作无清理的示例输入稳定产出三类清单且每条带 source_quote;
② --answer 后重启进程仍能看到 answered 状态(跨运行持久);
③ 有 blocking question 时用例不可执行、不可审批(返回明确 reason);
④ 报告/plan 显示假设列表。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core.agent_test_intake import AgentTestRequest, build_agent_plan
from core.case_auditor import audit_case, audit_cases
from core.case_orchestration import build_case_plans, plan_report_case
from core.case_review import review_case, review_files
from core.case_source import RawCase
from core.clarification_lists import (
    FIELDS,
    ClarificationStore,
    assumptions_from_items,
    blocking_open_questions,
    executable_block_reason,
    extract_items,
    generate_clarifications,
    make_item,
    normalize_item,
    overlay_items,
)

REPO = Path(__file__).resolve().parent.parent


# ── 1. 数据模型 C1 ─────────────────────────────────────────────────────


def test_make_item_has_exact_schema_and_defaults():
    item = make_item("q-1", "question", "请明确成功标准", severity="blocking",
                     source_quote="页面显示成功")
    assert set(item) == set(FIELDS)
    assert item == {
        "id": "q-1", "kind": "question", "text": "请明确成功标准",
        "severity": "blocking", "source_quote": "页面显示成功",
        "status": "open", "answer": "", "answered_by": "", "answered_at": "",
    }
    assert normalize_item({**item, "extra": "ignored"}) == item


@pytest.mark.parametrize("field_name,value", [
    ("kind", "unknown"), ("severity", "fatal"), ("status", "closed"),
])
def test_make_item_rejects_invalid_enums(field_name, value):
    params = {"kind": "risk", "severity": "info", "status": "open"}
    params[field_name] = value
    with pytest.raises(ValueError, match=field_name):
        make_item("x", params["kind"], "t", severity=params["severity"],
                  source_quote="q", status=params["status"])


def test_make_item_rejects_unknown_kind():
    with pytest.raises(ValueError, match="kind"):
        make_item("x", "other", "t", severity="info", source_quote="q")


# ── 2. 生成规则 C2 ─────────────────────────────────────────────────────


def _clean_case(**overrides):
    base = {
        "case_id": "TC-CLEAN",
        "title": "查询订单列表",
        "role": "buyer",
        "steps_text": "打开订单列表页面并查看",
        "expected_text": "列表共 48 条",
        "preconditions": "存在 48 条订单数据",
        "cleanup": {},
    }
    base.update(overrides)
    return base


def test_three_kinds_generated_with_source_quote_and_deterministic():
    sample = {
        "case_id": "TC-MIX",
        "title": "提交审批",
        "role": "",
        "steps_text": "点击提交审批按钮并等待处理",
        "expected_text": "页面正常显示成功",
        "preconditions": "",
        "write_risk": True,
        "cleanup": {},
    }
    first = generate_clarifications(sample, required_facts=["环境域名"], facts={})
    second = generate_clarifications(sample, required_facts=["环境域名"], facts={})
    assert first == second, "同输入生成结果必须稳定"
    assert {item["kind"] for item in first} == {"risk", "assumption", "question"}
    assert all(str(item.get("source_quote") or "").strip() for item in first)
    assert len({item["id"] for item in first}) == len(first)
    for item in first:
        assert set(item) == set(FIELDS)
        assert item["status"] == "open"


def test_ambiguous_terms_produce_risk_and_blocking_question_with_quote():
    items = generate_clarifications({
        "title": "提交申请", "role": "buyer",
        "steps_text": "打开页面点击提交",
        "expected_text": "页面正常显示成功",
        "preconditions": "存在申请单", "cleanup": {"targets": ["apply"]},
    })
    questions = [item for item in items
                 if item["kind"] == "question" and "ambiguous" in item["id"]]
    risks = [item for item in items
             if item["kind"] == "risk" and "ambiguous" in item["id"]]
    assert questions and risks
    assert all(item["severity"] == "blocking" for item in questions)
    assert any("成功" in item["source_quote"] or "正常" in item["source_quote"]
               for item in questions)
    assert all("正常显示" in item["source_quote"] for item in questions)


def test_concrete_expected_has_no_ambiguity_items():
    assert generate_clarifications(_clean_case()) == []


def test_missing_role_generates_risk_and_default_role_assumption():
    items = generate_clarifications(_clean_case(role=""))
    kinds = {(item["kind"], item["id"]) for item in items}
    assert ("risk", "r:missing_role") in kinds
    assert ("assumption", "a:default_role") in kinds
    assumption = next(item for item in items if item["id"] == "a:default_role")
    assert "default" in assumption["text"]
    assert assumption["source_quote"]
    # 角色给了就不产生缺失风险与默认假设
    clean = generate_clarifications(_clean_case(role="buyer"))
    assert not any(item["id"] == "r:missing_role" for item in clean)
    assert not any(item["id"] == "a:default_role" for item in clean)


def test_missing_precondition_generates_risk():
    items = generate_clarifications(_clean_case(preconditions=""))
    assert any(item["kind"] == "risk" and item["id"] == "r:missing_data_precondition"
               for item in items)
    with_pre = generate_clarifications(_clean_case(preconditions="订单列表已初始化"))
    assert not any(item["id"] == "r:missing_data_precondition" for item in with_pre)


def test_missing_state_transition_generates_risk_only_when_states_absent():
    bad = generate_clarifications(_clean_case(
        title="审批流转", steps_text="提交审批并流转状态", expected_text="页面展示结果",
        cleanup={"targets": ["approval"]}))
    assert any(item["id"] == "r:missing_state_transition" for item in bad)
    good = generate_clarifications(_clean_case(
        title="审批流转", steps_text="提交审批并流转状态",
        expected_text="状态从待审核变为已审核",
        cleanup={"targets": ["approval"]}))
    assert not any(item["id"] == "r:missing_state_transition" for item in good)


def test_write_without_cleanup_contract_generates_risk():
    bad = generate_clarifications(_clean_case(
        title="提交订单", steps_text="点击提交按钮保存订单",
        expected_text="提示订单已生成", write_risk=True, cleanup={}))
    risk = next(item for item in bad if item["id"] == "r:write_without_cleanup")
    assert risk["kind"] == "risk" and risk["source_quote"]
    good = generate_clarifications(_clean_case(
        title="提交订单", steps_text="点击提交按钮保存订单",
        expected_text="提示订单已生成", write_risk=True,
        cleanup={"targets": ["orders"]}))
    assert not any(item["id"] == "r:write_without_cleanup" for item in good)


def test_tool_defaults_become_explicit_assumptions():
    items = generate_clarifications(_clean_case(), defaults={"等待时长": "10s", "租户": "default"})
    assumptions = [item for item in items if item["kind"] == "assumption"]
    assert len(assumptions) == 2
    joined = "\n".join(item["text"] for item in assumptions)
    assert "等待时长" in joined and "10s" in joined
    assert "租户" in joined and "default" in joined
    assert all("默认" in item["source_quote"] or item["source_quote"]
               for item in assumptions)


def test_wait_default_assumption_auto_detected():
    items = generate_clarifications(_clean_case(steps_text="打开页面并等待列表刷新"))
    assert any(item["id"] == "a:default_wait" for item in items)
    with_time = generate_clarifications(_clean_case(steps_text="打开页面并等待 30 秒"))
    assert not any(item["id"] == "a:default_wait" for item in with_time)


def test_missing_required_fact_becomes_blocking_question_and_is_removable():
    items = generate_clarifications(_clean_case(), required_facts=["环境域名", "测试账号"],
                                    facts={"环境域名": "https://example.test"})
    fact_questions = [item for item in items
                      if item["kind"] == "question" and item["id"].startswith("q:fact:")]
    assert len(fact_questions) == 1
    assert fact_questions[0]["severity"] == "blocking"
    assert "测试账号" in fact_questions[0]["text"]
    assert "测试账号" in fact_questions[0]["source_quote"]
    resolved = generate_clarifications(_clean_case(), required_facts=["环境域名"],
                                       facts={"环境域名": "https://example.test"})
    assert not any(item["id"].startswith("q:fact:") for item in resolved)


def test_missing_expected_result_and_open_questions_become_questions():
    no_expected = generate_clarifications(_clean_case(expected_text=""))
    assert any(item["id"] == "q:expected_result" and item["severity"] == "blocking"
               for item in no_expected)
    with_open = generate_clarifications(_clean_case(open_questions=["审批人是谁"]))
    question = next(item for item in with_open
                    if item["kind"] == "question" and item["id"].startswith("q:open_question:"))
    assert question["text"] == "审批人是谁"
    assert question["source_quote"] == "审批人是谁"


def test_assumptions_and_blocking_views():
    items = [
        make_item("a-1", "assumption", "工具默认使用当前租户", source_quote="默认决策: tenant=current"),
        make_item("q-block", "question", "请明确成功标准", severity="blocking", source_quote="成功"),
        make_item("q-info", "question", "页面标题是否固定", severity="info", source_quote="标题"),
        make_item("q-done", "question", "口径已确认", severity="blocking", source_quote="口径",
                  status="answered", answer="口径为订单号非空", answered_by="alice",
                  answered_at="2026-12-24T10:00:00"),
        make_item("q-accept", "question", "保持现状", severity="blocking", source_quote="现状",
                  status="accepted", answer="接受风险", answered_by="bob",
                  answered_at="2026-12-24T10:01:00"),
    ]
    blocking = blocking_open_questions(items)
    assert [item["id"] for item in blocking] == ["q-block"]
    assumptions = assumptions_from_items(items)
    assert "工具默认使用当前租户" in assumptions
    assert any("已答复" in text and "口径为订单号非空" in text for text in assumptions)
    assert any("已接受" in text and "bob" in text for text in assumptions)
    # 非 blocking 的 open question 不阻断
    assert blocking_open_questions([items[2]]) == []
    reason = executable_block_reason(items)
    assert "q-block" in reason and "阻断" in reason


def test_extract_items_skips_legacy_clarifications_without_kind():
    case = {
        "clarification_list": [make_item("r-1", "risk", "风险", source_quote="q")],
        "clarifications": [
            {"id": "target_or_expected_result", "question": "旧澄清", "examples": []},
            make_item("a-1", "assumption", "默认角色", source_quote="默认决策: role=default"),
        ],
    }
    extracted = extract_items(case)
    assert [item["id"] for item in extracted] == ["r-1", "a-1"]


# ── 3. 跨运行持久化与 --answer 回填 C1/C3 ─────────────────────────────


def test_store_persists_across_instances_and_merges_by_id(tmp_path: Path):
    root = tmp_path / "clarifications"
    store = ClarificationStore(root)
    r1 = make_item("r-1", "risk", "写操作无清理", severity="blocking", source_quote="提交")
    q1 = make_item("q-1", "question", "请明确成功标准", severity="blocking", source_quote="成功")
    merged = store.merge("TC01", [q1, r1])
    assert [item["id"] for item in merged] == ["q-1", "r-1"]
    assert (root / "TC01.yaml").is_file()

    store.answer("TC01", "q-1", "页面显示订单号", answered_by="alice")
    # 模拟重启:重新实例化 store 从磁盘读取
    reloaded = ClarificationStore(root)
    items = reloaded.load("TC01")
    answered = next(item for item in items if item["id"] == "q-1")
    assert answered["status"] == "answered"
    assert answered["answer"] == "页面显示订单号"
    assert answered["answered_by"] == "alice"
    assert answered["answered_at"]
    assert blocking_open_questions(items) == []

    # 再次按 id 合并(例如重新生成 open 状态清单)不覆盖已 answered 的进度
    a2 = make_item("a-1", "assumption", "默认租户", source_quote="默认决策: tenant=current")
    again = reloaded.merge("TC01", [
        make_item("q-1", "question", "请明确成功标准", severity="blocking",
                  source_quote="成功(重新生成)"),
        r1, a2,
    ])
    assert [item["id"] for item in again] == ["q-1", "r-1", "a-1"]
    kept = next(item for item in again if item["id"] == "q-1")
    assert kept["status"] == "answered"
    assert kept["answer"] == "页面显示订单号"
    assert kept["answered_by"] == "alice"


def test_store_accept_requires_signature_and_unblocks(tmp_path: Path):
    store = ClarificationStore(tmp_path / "clarifications")
    store.merge("TC01", [make_item("q-1", "question", "保留现状?", severity="blocking",
                                   source_quote="现状")])
    with pytest.raises(ValueError, match="署名"):
        store.accept("TC01", "q-1")
    accepted = store.accept("TC01", "q-1", answered_by="carol", note="接受该风险")
    assert accepted["status"] == "accepted"
    assert accepted["answered_by"] == "carol"
    assert accepted["answered_at"]
    reloaded = ClarificationStore(tmp_path / "clarifications").load("TC01")
    assert reloaded[0]["status"] == "accepted"
    assert blocking_open_questions(reloaded) == []


def test_store_answer_validation(tmp_path: Path):
    store = ClarificationStore(tmp_path / "clarifications")
    store.merge("TC01", [make_item("q-1", "question", "问题", severity="blocking",
                                   source_quote="q")])
    with pytest.raises(KeyError):
        store.answer("TC01", "missing", "x")
    with pytest.raises(ValueError, match="answer"):
        store.answer("TC01", "q-1", "   ")


def test_overlay_items_applies_stored_answer_to_embedded_open_items():
    embedded = [make_item("q-1", "question", "请明确成功标准", severity="blocking",
                          source_quote="成功")]
    stored = [make_item("q-1", "question", "请明确成功标准", severity="blocking",
                        source_quote="成功", status="answered", answer="页面出现订单号",
                        answered_by="alice", answered_at="2026-12-24T10:00:00")]
    overlaid = overlay_items(embedded, stored)
    assert overlaid[0]["status"] == "answered"
    assert overlaid[0]["answer"] == "页面出现订单号"
    assert blocking_open_questions(overlaid) == []
    # 未 answered 时仍为 open
    assert blocking_open_questions(overlay_items(embedded, [])) == [
        blocking_open_questions(embedded)[0]]


# ── 4. 审批 / 执行门禁 C4 ──────────────────────────────────────────────


def _v2_case(case_id: str = "TC01", clarifications: list[dict] | None = None) -> dict:
    case = {
        "schema_version": 2, "case_id": case_id, "title": "查询订单",
        "traceability": {"requirements": []}, "intent": {"under_test": "查询订单"},
        "actors": ["buyer"],
        "preconditions": [{"object": "订单1001"}], "action": {"capability": "ui_run"},
        "steps": [],
        "oracles": [{"id": "o1", "proof": "ui", "operator": "exists",
                     "subject": "订单号", "expected": "订单号"}],
        "approval": {"status": "draft"},
    }
    if clarifications is not None:
        case["clarification_list"] = clarifications
    return case


def test_blocking_open_question_blocks_accept_with_clear_reason():
    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking",
                  source_quote="页面显示成功"),
        make_item("a-1", "assumption", "默认使用当前租户", source_quote="默认决策: tenant=current"),
    ])
    with pytest.raises(ValueError, match="q-1"):
        review_case(case, decision="accept", reviewer="alice")
    with pytest.raises(ValueError, match="阻断"):
        review_case(case, decision="accept", reviewer="alice")
    # 驳回不被阻断
    rejected = review_case(case, decision="reject", reviewer="alice", note="先补口径")
    assert rejected["approval"]["status"] == "rejected"


def test_non_blocking_question_does_not_block_accept_review_or_audit():
    case = _v2_case(clarifications=[
        make_item("q-info", "question", "页面标题是否固定", severity="info", source_quote="标题"),
        make_item("a-1", "assumption", "默认使用当前租户", source_quote="默认决策: tenant=current"),
    ])
    accepted = review_case(case, decision="accept", reviewer="alice")
    assert accepted["approval"]["status"] == "human_verified"
    report = audit_case(case)
    assert report["ready"] is True, report["issues"]
    assert not any(issue["kind"] == "blocking_question" for issue in report["issues"])
    assert "默认使用当前租户" in report["assumptions"]


def test_answered_or_accepted_question_unblocks_and_becomes_assumption():
    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking",
                  source_quote="页面显示成功", status="answered",
                  answer="页面出现订单号", answered_by="alice",
                  answered_at="2026-12-24T10:00:00"),
    ])
    accepted = review_case(case, decision="accept", reviewer="alice")
    assert accepted["approval"]["status"] == "human_verified"
    report = audit_case(case)
    assert report["ready"] is True
    assert any("已答复" in text and "页面出现订单号" in text
               for text in report["assumptions"])


def test_auditor_blocks_blocking_question_and_shows_assumptions():
    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking",
                  source_quote="页面显示成功"),
        make_item("a-1", "assumption", "默认使用当前租户", source_quote="默认决策: tenant=current"),
    ])
    report = audit_case(case)
    assert report["ready"] is False
    blocking = [issue for issue in report["issues"] if issue["kind"] == "blocking_question"]
    assert len(blocking) == 1
    assert blocking[0]["severity"] == "error"
    assert "q-1" in blocking[0]["message"] and "阻断" in blocking[0]["message"]
    assert report["assumptions"] == ["默认使用当前租户"]


def test_audit_cases_reads_external_clarification_store(tmp_path: Path):
    root = tmp_path / "clarifications"
    store = ClarificationStore(root)
    store.merge("TC01", [make_item("q-1", "question", "请明确成功标准",
                                   severity="blocking", source_quote="成功")])
    case = _v2_case()
    before = audit_cases([case], clarifications_dir=root)
    assert before["ready"] == 0
    assert any(issue["kind"] == "blocking_question" for issue in before["cases"][0]["issues"])
    store.answer("TC01", "q-1", "页面出现订单号", answered_by="alice")
    after = audit_cases([case], clarifications_dir=root)
    assert after["ready"] == 1
    assert after["cases"][0]["ready"] is True


def test_review_files_marks_blocked_without_writing_approval(tmp_path: Path):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking", source_quote="成功"),
        make_item("a-1", "assumption", "默认租户", source_quote="默认决策: tenant=current"),
    ])
    path = cases_dir / "TC01.yaml"
    path.write_text(yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    report = review_files([path], accept=["TC01"], reviewer="alice")
    assert report["accepted"] == []
    assert report["blocked"] == ["TC01"]
    row = report["cases"][0]
    assert row["decision"] == "blocked"
    assert "阻断" in row["reason"] and "q-1" in row["reason"]
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert loaded["approval"]["status"] == "draft", "blocked 时不可写回 human_verified"


def test_compiled_execution_gate_reports_blocking_question():
    from scripts.case_run import _blocking_issues

    blocked_case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking", source_quote="成功")])
    issues = _blocking_issues(blocked_case, allow_write=True, write_scope="AUTOTEST")
    blocking = [issue for issue in issues if issue.get("code") == "BLOCKING_QUESTION"]
    assert len(blocking) == 1
    assert "q-1" in blocking[0]["message"] and "阻断" in blocking[0]["message"]

    info_case = _v2_case(clarifications=[
        make_item("q-info", "question", "标题是否固定", severity="info", source_quote="标题")])
    assert [issue for issue in _blocking_issues(info_case, allow_write=True, write_scope="AUTOTEST")
            if issue.get("code") == "BLOCKING_QUESTION"] == []


def test_suite_plan_marks_case_with_blocking_question_not_executable():
    from core.suite_plan import build_suite_plan

    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking", source_quote="成功")])
    spec = SimpleNamespace(
        case_id="TC01", verify_status="human_verified", mode="ui", ui={"url_pattern": "/orders"},
        request={}, assertions={}, db="", feature="", needs_review=[], blocked="",
        raw={"raw_v2": case},
    )
    plan = build_suite_plan([SimpleNamespace(
        case_id="TC01", name="查询订单", module="订单", level="P1",
        preconditions="", notes="", tags="", steps_text="打开页面查看订单",
        expected_text="列表显示订单", category="订单", role="", test_data="", risk="")], [spec],
        "cases.xlsx")
    row = plan["cases"][0]
    assert row["executable"] is False
    assert "q-1" in row["blocked"] and "阻断" in row["blocked"]
    assert plan["executable"] == 0


# ── 5. 报告 / plan 展示假设列表 C4 ─────────────────────────────────────


def test_agent_plan_exposes_clarification_list_and_assumptions_without_changing_legacy():
    request = AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单列表页面，确认页面正常显示成功",
    )
    plan = build_agent_plan(request)
    assert plan.clarifications == [], "legacy clarifications 语义保持不变"
    assert plan.clarification_list
    kinds = {item["kind"] for item in plan.clarification_list}
    assert "question" in kinds and "risk" in kinds
    assert any(item["id"] == "a:default_role" for item in plan.clarification_list)
    assert plan.assumptions == assumptions_from_items(plan.clarification_list)
    assert plan.assumptions
    data = plan.to_dict()
    assert data["assumptions"] == plan.assumptions
    assert data["clarification_list"] == plan.clarification_list


def test_case_plan_and_report_show_assumptions():
    raw = RawCase(name="TC01 查看订单", module="订单", steps_text="打开订单列表页面查看",
                  expected_text="列表显示订单号", preconditions="存在订单")
    plans = build_case_plans([raw], "https://example.test")
    plan = plans[0]
    assert plan.plan["assumptions"], "plan 必须带假设列表"
    assert plan.assumptions == plan.plan["assumptions"]
    row = plan_report_case(plan, raw, {"status": "PASSED", "execution": {"assertions": []}})
    assert row["assumptions"] == plan.assumptions
    assert row["clarifications"] == plan.plan["clarification_list"]


def test_compiled_case_plan_and_report_show_assumptions():
    from core.case_execution import build_plan_from_case, to_report_case

    case = _v2_case(clarifications=[
        make_item("a-1", "assumption", "工具默认使用当前租户",
                  source_quote="默认决策: tenant=current")])
    compiled = build_plan_from_case(case)
    assert compiled.assumptions == ["工具默认使用当前租户"]
    assert compiled.to_dict()["assumptions"] == ["工具默认使用当前租户"]
    row = to_report_case(case, {"status": "PASSED", "execution": {}})
    assert row["assumptions"] == ["工具默认使用当前租户"]
    assert [item["id"] for item in row["clarifications"]] == ["a-1"]


# ── 6. CLI：--answer / --accept-clarification 往返 ─────────────────────


def test_case_review_cli_answer_persists_across_process_restart(tmp_path: Path):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    case_path = cases_dir / "TC01.yaml"
    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking",
                  source_quote="页面显示成功"),
        make_item("a-1", "assumption", "默认使用当前租户",
                  source_quote="默认决策: tenant=current"),
    ])
    case_path.write_text(yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    clar_dir = tmp_path / "clarifications"
    script = REPO / "scripts" / "case_review.py"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")

    first = subprocess.run(
        [sys.executable, str(script), "--cases", str(case_path),
         "--clarifications", str(clar_dir), "--reviewer", "alice",
         "--answer", "q-1=页面出现订单号"],
        cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8")
    assert first.returncode == 0, first.stderr
    first_report = json.loads(first.stdout)
    assert any(item["id"] == "q-1" and item["status"] == "answered"
               for item in first_report["clarifications"]["TC01"])

    # 第二个独立进程：从磁盘读到 answered 状态，accept 不再被阻断
    second = subprocess.run(
        [sys.executable, str(script), "--cases", str(case_path),
         "--clarifications", str(clar_dir), "--reviewer", "alice", "--accept", "TC01"],
        cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8")
    assert second.returncode == 0, second.stderr
    second_report = json.loads(second.stdout)
    assert second_report["accepted"] == ["TC01"]
    assert second_report["blocked"] == []
    answered = next(item for item in second_report["clarifications"]["TC01"]
                    if item["id"] == "q-1")
    assert answered["status"] == "answered"
    assert answered["answer"] == "页面出现订单号"
    assert answered["answered_by"] == "alice"
    assert answered["answered_at"]
    loaded = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    assert loaded["approval"]["status"] == "human_verified"


def test_case_review_run_supports_answer_and_accept_clarification(tmp_path: Path):
    from scripts import case_review

    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    case_path = cases_dir / "TC01.yaml"
    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking",
                  source_quote="成功"),
        make_item("q-2", "question", "是否保留旧字段", severity="blocking",
                  source_quote="旧字段"),
    ])
    case_path.write_text(yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    clar_dir = tmp_path / "clarifications"

    blocked = case_review.run(cases_dir, accept=["TC01"], reviewer="alice",
                              clarifications=clar_dir)
    assert blocked["blocked"] == ["TC01"]
    assert blocked["accepted"] == []

    answered = case_review.run(cases_dir, clarifications=clar_dir,
                               answers=["q-1=页面出现订单号"], reviewer="alice")
    assert any(item["id"] == "q-1" and item["status"] == "answered"
               for item in answered["clarifications"]["TC01"])
    still_blocked = case_review.run(cases_dir, accept=["TC01"], reviewer="alice",
                                    clarifications=clar_dir)
    assert still_blocked["blocked"] == ["TC01"]
    assert "q-2" in still_blocked["cases"][0]["reason"]

    accepted_clar = case_review.run(cases_dir, clarifications=clar_dir,
                                    accept_clarifications=["q-2=bob"], reviewer="alice")
    items = {item["id"]: item for item in accepted_clar["clarifications"]["TC01"]}
    assert items["q-2"]["status"] == "accepted"
    assert items["q-2"]["answered_by"] == "bob"
    done = case_review.run(cases_dir, accept=["TC01"], reviewer="alice",
                           clarifications=clar_dir)
    assert done["accepted"] == ["TC01"]
    assert done["blocked"] == []


def test_case_review_cli_errors_when_blocked_or_answer_without_store(tmp_path: Path):
    from scripts import case_review

    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    case_path = cases_dir / "TC01.yaml"
    case = _v2_case(clarifications=[
        make_item("q-1", "question", "请明确成功标准", severity="blocking",
                  source_quote="成功")])
    case_path.write_text(yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    with pytest.raises(ValueError, match="clarifications"):
        case_review.run(cases_dir, answers=["q-1=页面出现订单号"])
