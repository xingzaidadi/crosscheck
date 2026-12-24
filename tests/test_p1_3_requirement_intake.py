"""P1-3:requirement_intake 单测 —— PRD 规则抽取/候选校验/用例草稿/覆盖统计。

覆盖:
  * 4 类规则(must_show / must_not / only_when / conditional)命中与 source_line/source_quote;
  * role / data_preconditions / page_facts / priority 抽取;
  * 缺页面事实或角色 → NEEDS_INPUT + blocking open_question + needs_input;
  * 其余缺失信息 → info open_question,不进入 needs_input;
  * ingest_candidates 强制校验 source_quote 子串引用;
  * draft_cases 仅转 ready 条目且全部通过 validate_v2;
  * 草稿可接入 case_auditor / case_review 审批链路;
  * coverage_report / render_coverage_markdown / write_coverage_report;
  * 确定性。
"""
from __future__ import annotations

import json

from core.case_auditor import audit_case, audit_cases
from core.case_review import review_case
from core.case_v2 import content_hash, validate_v2
from core.requirement_intake import (
    RULE_PATTERNS,
    coverage_report,
    draft_cases,
    extract_requirements,
    ingest_candidates,
    render_coverage_markdown,
    write_coverage_report,
)

PRD_TEXT = "\n".join([
    "# 示例条目说明",
    "- 角色：运营人员 在「订单列表」页面应显示订单编号",
    "* 角色：运营人员 在「审批详情」页面应显示审批意见（必须完整展示）",
    "1. 在「审批详情」页面禁止修改已通过的记录 角色：审核人员",
    "- 角色：运营人员 在「审批详情」页面仅审批通过后方可显示导出按钮",
    "- 角色：运营人员 若草稿为空，则在「草稿列表」页面显示提示条",
    "- 作为测试人员 在「草稿列表」页面不允许提交 前置：已有草稿",
])


def test_rule_patterns_constant():
    assert set(RULE_PATTERNS) == {"must_show", "must_not", "only_when", "conditional"}
    assert RULE_PATTERNS["must_show"].search("页面应当展示金额")
    assert RULE_PATTERNS["must_not"].search("不得重复提交")
    assert RULE_PATTERNS["only_when"].search("仅登录后方可访问")
    assert RULE_PATTERNS["conditional"].search("若金额为零，则展示提示")


def test_must_show_item_layout_and_source_quote():
    intake = extract_requirements(PRD_TEXT)
    item = intake["items"][0]
    assert item["req_id"] == "REQ-001"
    assert item["rule"] == "must_show"
    assert item["source_line"] == 2
    assert item["source_quote"] == "- 角色：运营人员 在「订单列表」页面应显示订单编号"
    assert item["text"] == "角色：运营人员 在「订单列表」页面应显示订单编号"
    assert intake["schema_version"] == 1
    assert intake["source"] == "prd"
    assert intake["total"] == len(intake["items"]) == 6


def test_four_rule_kinds_hit_with_rule_and_line():
    intake = extract_requirements(PRD_TEXT)
    items = intake["items"]
    assert [item["rule"] for item in items] == [
        "must_show", "must_show", "must_not", "only_when", "conditional", "must_not",
    ]
    assert [item["source_line"] for item in items] == [2, 3, 4, 5, 6, 7]
    assert [item["req_id"] for item in items] == [f"REQ-{i:03d}" for i in range(1, 7)]
    # markdown 列表前缀被去掉,source_quote 保留原始行 strip 文本
    assert items[1]["source_quote"] == "* 角色：运营人员 在「审批详情」页面应显示审批意见（必须完整展示）"
    assert items[1]["text"].startswith("角色：运营人员")
    assert items[2]["source_quote"] == "1. 在「审批详情」页面禁止修改已通过的记录 角色：审核人员"
    assert items[2]["text"].startswith("在「审批详情」页面禁止")
    assert items[3]["rule"] == "only_when"
    assert items[4]["rule"] == "conditional"
    assert intake["rule_counts"] == {
        "must_show": 2, "must_not": 2, "only_when": 1, "conditional": 1,
    }
    for item in items:
        assert item["acceptance_criteria"], "每条命中规则都应生成验收句"
        assert 1 <= len(item["acceptance_criteria"]) <= 2
        assert item["page_facts"], "示例行均含页面事实"


def test_non_matching_lines_are_skipped():
    prd = "\n".join([
        "# 背景说明",
        "系统采用标准登录流程。",
        "- 角色：运营人员 在「订单列表」页面应显示订单编号",
        "补充说明:无规则句式。",
    ])
    intake = extract_requirements(prd)
    assert intake["total"] == 1
    assert intake["items"][0]["source_line"] == 3
    assert intake["items"][0]["req_id"] == "REQ-001"


def test_role_extraction_variants():
    prd = "\n".join([
        "- 角色：运营人员 在「订单列表」页面应显示订单编号",
        "- 作为测试人员 在「订单列表」页面应显示筛选栏",
        "- 角色 管理员 在「系统设置」页面应显示开关",
        "- 在「系统设置」页面应显示版本号",
    ])
    intake = extract_requirements(prd)
    assert [item["role"] for item in intake["items"]] == [
        "运营人员", "测试人员", "管理员", "",
    ]
    assert intake["items"][3]["status"] == "NEEDS_INPUT"


def test_data_preconditions_extraction():
    intake = extract_requirements(PRD_TEXT)
    assert intake["items"][5]["data_preconditions"] == ["已有草稿"]
    assert intake["items"][0]["data_preconditions"] == []
    # 无 "前置" 标记时,从 "已有/存在" 子句抽
    prd = "\n".join([
        "- 若已有审批单，则角色：运营人员 在「审批详情」页面显示重复标记",
        "- 角色：运营人员 若已存在待办，则在「待办列表」页面应显示提醒",
    ])
    other = extract_requirements(prd)
    assert other["items"][0]["data_preconditions"] == ["已有审批单"]
    assert other["items"][1]["data_preconditions"] == ["已存在待办"]


def test_missing_page_facts_or_role_marks_needs_input():
    prd = "\n".join([
        "- 角色：运营人员 应显示导出按钮",
        "- 在「导出中心」页面应显示最近导出记录",
    ])
    intake = extract_requirements(prd)
    assert [item["status"] for item in intake["items"]] == ["NEEDS_INPUT", "NEEDS_INPUT"]
    assert intake["needs_input"] == ["REQ-001", "REQ-002"]
    blocking = [q for q in intake["open_questions"] if q["severity"] == "blocking"]
    assert {q["req_id"] for q in blocking} == {"REQ-001", "REQ-002"}
    assert all(q["kind"] == "question" for q in intake["open_questions"])
    first_texts = [q["text"] for q in blocking if q["req_id"] == "REQ-001"]
    second_texts = [q["text"] for q in blocking if q["req_id"] == "REQ-002"]
    assert any("页面" in text for text in first_texts)
    assert any("角色" in text for text in second_texts)


def test_info_question_does_not_enter_needs_input():
    intake = extract_requirements(PRD_TEXT)
    assert intake["needs_input"] == []
    assert all(item["status"] == "ready" for item in intake["items"])
    info = [q for q in intake["open_questions"]
            if q["req_id"] == "REQ-001" and q["severity"] == "info"]
    assert len(info) == 1
    assert info[0]["kind"] == "question"
    assert "数据前提" in info[0]["text"]
    # 已声明数据前提的 REQ-006 不再产生 info 问题
    assert [q for q in intake["open_questions"] if q["req_id"] == "REQ-006"] == []


def test_priority_classification():
    intake = extract_requirements(PRD_TEXT)
    assert [item["priority"] for item in intake["items"]] == [
        "P2", "P0", "P0", "P0", "P1", "P0",
    ]


def test_ingest_candidates_requires_valid_source_quote():
    prd = "\n".join([
        "- 角色：运营人员 在「任务列表」页面应显示任务编号",
        "- 角色：审核人员 在「任务详情」页面不允许删除已归档记录",
    ])
    candidates = [
        {"rule": "must_show", "text": "角色：运营人员 在「任务列表」页面应显示任务编号",
         "source_quote": "  角色：运营人员 在「任务列表」页面应显示任务编号  ", "priority": "P0"},
        {"rule": "must_not", "text": "角色：审核人员 在「任务详情」页面不允许删除已归档记录",
         "source_quote": "- 角色：审核人员 在「任务详情」页面不允许删除已归档记录",
         "acceptance_criteria": ["页面不展示删除入口"], "data_preconditions": ["已有归档记录"]},
        {"rule": "must_show", "text": "无引用候选"},
        {"rule": "must_show", "text": "引用不在原文", "source_quote": "不存在于原文的句子"},
        "not-a-dict",
    ]
    result = ingest_candidates(candidates, prd_text=prd)
    assert len(result["accepted"]) == 2
    first, second = result["accepted"]
    assert first["req_id"] == "REQ-001"
    assert first["source_line"] == 1
    assert first["source_quote"] == "角色：运营人员 在「任务列表」页面应显示任务编号"
    assert first["role"] == "运营人员"
    assert first["page_facts"], "候选未给页面事实时应从文本补齐"
    assert first["status"] == "ready"
    assert first["priority"] == "P0", "候选显式优先级应被保留"
    assert first["acceptance_criteria"], "候选未给验收句时应由规则模板补齐"
    assert second["req_id"] == "REQ-002"
    assert second["source_line"] == 2
    assert second["acceptance_criteria"] == ["页面不展示删除入口"]
    assert second["data_preconditions"] == ["已有归档记录"]
    assert second["role"] == "审核人员"
    assert second["priority"] == "P0"
    assert second["status"] == "ready"
    assert len(result["rejected"]) == 3
    reasons = [row["reason"] for row in result["rejected"]]
    assert reasons == [
        "missing source_quote",
        "source_quote not found in prd_text",
        "candidate must be an object",
    ]
    assert result["rejected"][0]["candidate"]["text"] == "无引用候选"
    assert result["rejected"][1]["candidate"]["source_quote"] == "不存在于原文的句子"


def test_ingest_candidates_rule_validation():
    prd = "- 若草稿为空，则显示提示条"
    result = ingest_candidates([
        {"rule": "other", "text": "若草稿为空，则显示提示条", "source_quote": "若草稿为空，则显示提示条"},
        {"rule": "other", "text": "没有任何规则句式", "source_quote": "若草稿为空，则显示提示条"},
    ], prd_text=prd)
    assert len(result["accepted"]) == 1
    assert result["accepted"][0]["rule"] == "conditional", "候选规则不合法时按文本推断规则"
    assert result["accepted"][0]["priority"] == "P1"
    assert len(result["rejected"]) == 1
    assert result["rejected"][0]["reason"] == "unsupported rule"


def test_draft_cases_only_ready_items_pass_validate_v2():
    intake = extract_requirements(PRD_TEXT + "\n- 角色：运营人员 应显示导出按钮\n")
    assert intake["items"][-1]["status"] == "NEEDS_INPUT"
    drafts = draft_cases(intake)
    assert [d["case_id"] for d in drafts] == [f"REQ-{i:03d}-CASE" for i in range(1, 7)]
    for draft in drafts:
        assert validate_v2(draft) == []
        assert draft["schema_version"] == 2
        assert draft["status"] == "draft"
        assert draft["risk"] == "read_only"
        assert draft["action"] == {"capability": "ui_run"}
        assert draft["steps"] == [] and draft["oracles"] == [] and draft["issues"] == []
        assert draft["open_questions"] == []
        assert len(draft["title"]) <= 80
        assert draft["intent"]["under_test"]
        assert draft["traceability"]["requirements"] == [draft["requirement_ref"]]
        assert draft["traceability"]["risks"] == []
        assert draft["source"]["steps"] == ""
    first = drafts[0]
    assert first["title"] == "角色：运营人员 在「订单列表」页面应显示订单编号"
    assert first["traceability"]["rules"] == ["must_show"]
    assert first["preconditions"] == []
    assert first["source"]["expected"] == "- 角色：运营人员 在「订单列表」页面应显示订单编号"
    assert first["requirement_ref"] == "REQ-001"
    assert first["actors"] == ["运营人员"]
    sixth = drafts[5]
    assert sixth["preconditions"] == ["已有草稿"]
    assert sixth["actors"] == ["测试人员"]


def test_draft_title_and_under_test_truncated_to_80():
    prd = f"- 角色：运营人员 在「长文本」页面应显示{'甲' * 100}"
    intake = extract_requirements(prd)
    drafts = draft_cases(intake)
    assert len(drafts) == 1
    assert len(drafts[0]["title"]) == 80
    assert drafts[0]["title"].startswith("角色：运营人员")
    assert len(drafts[0]["intent"]["under_test"]) == 80
    assert validate_v2(drafts[0]) == []


def test_drafts_compatible_with_auditor_and_review():
    intake = extract_requirements(PRD_TEXT)
    drafts = draft_cases(intake)
    audit = audit_case(drafts[5])
    assert audit["case_id"] == "REQ-006-CASE"
    kinds = {issue["kind"] for issue in audit["issues"]}
    # validate_v2 通过,角色与来源可追溯到审计口径
    assert "schema" not in kinds
    assert "role" not in kinds
    assert "source" not in kinds
    batch = audit_cases(drafts)
    assert batch["total"] == 6
    accepted = review_case(drafts[0], decision="accept", reviewer="复核人")
    assert accepted["approval"]["status"] == "human_verified"
    assert accepted["approval"]["content_hash"] == content_hash(accepted)
    assert "approval" not in drafts[0], "复核不得改写入参"
    rejected = review_case(drafts[0], decision="reject", reviewer="复核人", note="依据不足")
    assert rejected["approval"]["status"] == "rejected"
    assert "content_hash" not in rejected["approval"]


def test_coverage_report_counts_and_uncovered():
    prd = "\n".join([
        "- 角色：运营人员 在「订单列表」页面应显示订单编号（必须展示）",
        "- 角色：运营人员 在「订单详情」页面禁止编辑已提交记录",
        "- 角色：运营人员 若草稿为空，则在「草稿列表」页面显示提示条",
        "- 在「导出中心」页面应显示最近导出记录",
    ])
    intake = extract_requirements(prd)
    drafts = draft_cases(intake)
    cases = [
        drafts[0],
        {"case_id": "C-002", "title": "订单详情 禁止编辑", "expected": "REQ-002"},
    ]
    report = coverage_report(intake, cases)
    assert report["schema_version"] == 1
    assert report["total"] == 4
    assert report["ready"] == 3
    assert report["needs_input"] == 1
    assert report["p0_total"] == 2 and report["p0_covered"] == 2
    assert report["p1_total"] == 1 and report["p1_covered"] == 0
    assert report["coverage"] == round(2 / 3, 3)
    assert report["uncovered"] == ["REQ-003"]
    by_req = report["by_requirement"]
    assert by_req["REQ-001"] == {
        "priority": "P0", "status": "ready", "covered": True,
        "case_ids": ["REQ-001-CASE"],
    }
    assert by_req["REQ-002"]["covered"] is True
    assert by_req["REQ-002"]["case_ids"] == ["C-002"]
    assert by_req["REQ-003"]["covered"] is False
    assert by_req["REQ-003"]["case_ids"] == []
    assert by_req["REQ-004"]["priority"] == "P2"
    assert by_req["REQ-004"]["status"] == "NEEDS_INPUT"
    assert by_req["REQ-004"]["covered"] is False


def test_coverage_fragment_match_and_requirement_ref_isolation():
    prd = "- 角色：运营人员 在「订单列表」页面应显示订单编号（必须展示）\n"
    intake = extract_requirements(prd)
    # 无 requirement_ref 时,按条目 text 去标点后前 12 个字符的关键片段判定覆盖
    bare_case = {"case_id": "FRAG-1", "title": "角色：运营人员 在「订单列表」页面第一条"}
    report = coverage_report(intake, [bare_case])
    assert report["by_requirement"]["REQ-001"]["covered"] is True
    assert report["by_requirement"]["REQ-001"]["case_ids"] == ["FRAG-1"]
    assert report["coverage"] == 1.0
    assert report["uncovered"] == []
    # 显式绑定到其它条目时不走片段匹配
    other_case = {"case_id": "OTHER-1", "requirement_ref": "REQ-999",
                  "title": "角色：运营人员 在「订单列表」页面第一条"}
    report_other = coverage_report(intake, [other_case])
    assert report_other["by_requirement"]["REQ-001"]["covered"] is False
    assert report_other["uncovered"] == ["REQ-001"]
    assert report_other["p0_total"] == 1 and report_other["p0_covered"] == 0
    assert report_other["coverage"] == 0.0
    # 空用例列表也不崩溃
    empty = coverage_report(intake, [])
    assert empty["coverage"] == 0.0 and empty["uncovered"] == ["REQ-001"]


def test_render_markdown_and_write_coverage_report(tmp_path):
    intake = extract_requirements(PRD_TEXT)
    drafts = draft_cases(intake)
    report = coverage_report(intake, drafts)
    markdown = render_coverage_markdown(report)
    assert "| 条目 | 优先级 | 状态 | 已覆盖 | 用例 |" in markdown
    assert "覆盖率" in markdown
    assert "REQ-001" in markdown and "REQ-006" in markdown
    assert "REQ-006-CASE" in markdown
    assert "未覆盖" in markdown and "REQ-005" in markdown
    target = write_coverage_report(report, tmp_path / "out" / "coverage.json")
    assert target == tmp_path / "out" / "coverage.json"
    assert target.exists()
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert loaded == report


def test_empty_prd_and_determinism():
    empty = extract_requirements("")
    assert empty == {
        "schema_version": 1,
        "source": "prd",
        "total": 0,
        "items": [],
        "open_questions": [],
        "needs_input": [],
        "rule_counts": {"must_show": 0, "must_not": 0, "only_when": 0, "conditional": 0},
    }
    first = extract_requirements(PRD_TEXT, source="doc", module="mod-a")
    second = extract_requirements(PRD_TEXT, source="doc", module="mod-a")
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == \
        json.dumps(second, ensure_ascii=False, sort_keys=True)
    assert first["source"] == "doc"
    assert all(item["module"] == "mod-a" for item in first["items"])
    drafts_a = draft_cases(first)
    drafts_b = draft_cases(second)
    assert drafts_a == drafts_b
    report_a = coverage_report(first, drafts_a)
    report_b = coverage_report(second, drafts_b)
    assert report_a == report_b
    assert render_coverage_markdown(report_a) == render_coverage_markdown(report_b)
