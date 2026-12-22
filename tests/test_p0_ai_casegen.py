"""P0-2:AI 写用例产品化。

覆盖:
  * 每条用例带来源追踪 provenance(generated_by/model/source_file/source_row/commit);
  * AI 草案通道复用 llm_compile 护栏:kind 必须是枚举、line 必须精确命中未解析行、
    数字类 kind 取值必须是数字,非法提案全部进 rejected 审计;
  * 应用后重算状态、过 validate_v2 与 case-audit,输出 approval=draft 等人工确认。
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from core.ai_casegen import apply_ai_proposals, audit_draft, build_ai_prompt, draft_case_with_ai
from core.case_source import RawCase
from core.case_v2 import validate_v2
from core.casegen import PageProfile, generate_case
from core.llm_compile import SYSTEM_PROMPT
from core.provenance import build_provenance, git_commit
from scripts import ai_casegen
from tests.test_casegen import PROFILE_DATA


def _profile_path(tmp_path: Path) -> Path:
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(PROFILE_DATA, allow_unicode=True), encoding="utf-8")
    return path


def _unmapped_case(tmp_path: Path):
    profile = PageProfile.load(_profile_path(tmp_path))
    raw = RawCase(name="TC01-查询列表", module="列表页", steps_text="1. 点击「查看」",
                  expected_text="页签切换成功，列表数据对应刷新\n导出文件包含当前筛选结果", row=2)
    return generate_case(raw, profile, source_file="cases.json", commit="abc123")


def test_build_provenance_validates_generator():
    prov = build_provenance("manual", source_file="x.yaml", source_row=3, commit="deadbeef")
    assert prov["generated_by"] == "manual"
    assert prov["source_file"] == "x.yaml" and prov["source_row"] == 3
    assert prov["commit"] == "deadbeef"
    assert prov["generated_at"], "必须带生成时间"
    for key in ("model", "page_profile", "generated_at", "source_file", "source_row", "commit"):
        assert key in prov
    try:
        build_provenance("robot")
    except ValueError:
        pass
    else:
        raise AssertionError("未知 generated_by 必须被拒绝")
    assert isinstance(git_commit(), str)


def test_casegen_attaches_provenance(tmp_path):
    gen = _unmapped_case(tmp_path)
    case = gen.case
    assert validate_v2(case) == []
    prov = case["provenance"]
    assert prov["generated_by"] == "casegen"
    assert prov["source_file"] == "cases.json"
    assert prov["source_row"] == 2
    assert prov["commit"] == "abc123"
    assert prov["page_profile"] == "unit-cost-baseline"
    assert case["actors"], "UI 用例需声明执行角色,审计才不报 role error"
    assert audit_draft(case)["issues"], "仍有 open_questions 时审计不应 ready"


def test_apply_ai_proposals_guardrails(tmp_path):
    gen = _unmapped_case(tmp_path)
    case = gen.case
    line1, line2 = case["open_questions"]
    proposals = [
        {"line": line1, "kind": "visibility", "value": "查看", "reason": "查询后列表可见"},
        {"line": line2, "kind": "bogus_kind", "value": "x"},
        {"line": line1, "kind": "visibility", "value": "查看"},
        {"line": "不存在的行", "kind": "visibility", "value": "x"},
        {"line": line2, "kind": "count", "value": "abc"},
    ]
    result = apply_ai_proposals(case, proposals)
    applied_case = result["case"]
    assert len(result["applied"]) == 1
    assert len(result["rejected"]) == 4
    assert result["errors"] == []
    assert validate_v2(applied_case) == []
    oracles = applied_case["oracles"]
    assert len(oracles) == 1
    oracle = oracles[0]
    assert oracle["proposed_by"] == "llm"
    assert oracle["exec"]["kind"] == "visibility"
    assert oracle["exec"]["value"] == "查看"
    assert oracle["source"] == line1
    assert oracle["operator"] == "equals", "visibility 在 ui_exec 是严格布尔判定,应记 equals"
    assert oracle["id"] == "A-001"
    # 被消费的行从 open_questions 与 UNMAPPED_EXPECTATION 里移除,未消费的保留
    assert applied_case["open_questions"] == [line2]
    codes = [(i["code"], i["line"]) for i in applied_case["issues"]]
    assert ("UNMAPPED_EXPECTATION", line1) not in codes
    assert ("UNMAPPED_EXPECTATION", line2) in codes
    assert not any(code == "NO_JUDGEABLE_ORACLE" for code, _ in codes)
    assert result["status"] == "executable"
    assert applied_case["generator"]["status"] == "executable"
    # 原入参不被修改
    assert case["open_questions"] == [line1, line2]
    assert case["oracles"] == []


def test_build_ai_prompt_only_carries_case_text_and_enums(tmp_path):
    gen = _unmapped_case(tmp_path)
    messages = build_ai_prompt(gen.case)
    assert messages[0]["content"] == SYSTEM_PROMPT
    payload = json.loads(messages[1]["content"])
    assert payload["open_questions"] == gen.case["open_questions"]
    assert "visibility" in payload["allowed_kinds"]
    assert "expected" in payload and "steps" in payload
    assert "authorization" not in messages[1]["content"].lower()


def test_draft_case_with_ai_marks_provenance_and_draft_approval(tmp_path):
    gen = _unmapped_case(tmp_path)
    line1, line2 = gen.case["open_questions"]

    def fake_llm(messages):
        payload = json.loads(messages[1]["content"])
        assert payload["open_questions"] == [line1, line2]
        return json.dumps([
            {"line": line1, "kind": "visibility", "value": "查看"},
            {"line": line2, "kind": "text_contains", "value": "导出"},
        ], ensure_ascii=False)

    draft = draft_case_with_ai(gen.case, llm=fake_llm, model="fake-model")
    case = draft["case"]
    assert case["provenance"]["generated_by"] == "ai"
    assert case["provenance"]["model"] == "fake-model"
    assert case["provenance"]["source_file"] == "cases.json"
    assert case["approval"]["status"] == "draft"
    assert draft["ai_audit"]["enabled"] is True
    assert draft["ai_audit"]["applied"] == 2
    assert draft["ai_audit"]["rejected"] == []
    assert case["open_questions"] == []
    assert validate_v2(case) == []
    assert draft["audit"]["ready"] is True
    assert draft["audit"]["score"] == 100


def test_draft_case_without_llm_keeps_casegen_provenance(tmp_path):
    gen = _unmapped_case(tmp_path)
    draft = draft_case_with_ai(gen.case, llm=None)
    case = draft["case"]
    assert case["provenance"]["generated_by"] == "casegen"
    assert case["provenance"]["model"] == ""
    assert case["approval"]["status"] == "draft"
    assert draft["ai_audit"]["enabled"] is False
    assert draft["audit"]["ready"] is False, "未解析的 open_questions 必须阻断 ready"


def test_ai_casegen_run_with_fake_llm(tmp_path):
    profile_path = _profile_path(tmp_path)
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps([{
        "name": "TC01-查询列表",
        "module": "列表页",
        "steps_text": "1. 点击「查看」",
        "expected_text": "页签切换成功，列表数据对应刷新\n导出文件包含当前筛选结果",
    }], ensure_ascii=False), encoding="utf-8")

    seen = {}

    def fake_llm(messages):
        seen["messages"] = messages
        payload = json.loads(messages[-1]["content"])
        lines = payload["open_questions"]
        return json.dumps([
            {"line": lines[0], "kind": "visibility", "value": "查看"},
            {"line": lines[1], "kind": "text_contains", "value": "导出"},
            {"line": "编造的行", "kind": "visibility", "value": "x"},
        ], ensure_ascii=False)

    out = tmp_path / "out"
    report = ai_casegen.run(cases, profile_path, out, llm=fake_llm, model="fake-model")
    assert report["total"] == 1
    assert report["by_status"].get("executable") == 1
    assert report["ai"]["enabled"] is True
    assert report["ai"]["applied"] == 2
    assert report["ai"]["rejected"] == 1
    assert report["audit_ready"] == 1
    case_file = out / "TC01.yaml"
    assert case_file.is_file()
    case = yaml.safe_load(case_file.read_text(encoding="utf-8"))
    assert case["provenance"]["generated_by"] == "ai"
    assert case["provenance"]["model"] == "fake-model"
    assert case["provenance"]["source_file"].endswith("cases.json")
    assert case["approval"]["status"] == "draft"
    assert case["open_questions"] == []
    assert len(case["oracles"]) == 2
    assert (out / "_ai-casegen-report.json").is_file()
    assert seen["messages"][0]["content"] == SYSTEM_PROMPT
