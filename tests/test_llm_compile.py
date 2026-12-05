"""可选 LLM 编译 pass:只把未解析预期转成受限枚举断言,默认不调用模型。"""
from __future__ import annotations

import json
from types import SimpleNamespace

from core.llm_compile import apply_proposals, build_prompt, compile_case_with_llm, parse_proposals


def _raw(**values):
    defaults = {"name": "TC9-列表", "case_id": "TC9", "module": "/模块/列表", "level": "P1",
                "preconditions": "存在单据", "test_data": "", "notes": "", "tags": "",
                "edit_mode": "", "owner_name": "", "owner_id": "", "role": "", "risk": "",
                "steps_text": "进入列表", "expected_text": "1. 页面提示“保存成功”\n2. 列表数据对应刷新"}
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_prompt_only_carries_case_text_and_allowed_kinds():
    from core.case_compile import compile_case
    case, _ = compile_case(_raw(), "https://test.example/list")
    messages = build_prompt(case)
    text = json.dumps(messages, ensure_ascii=False)
    assert "页面提示“保存成功”" in text
    assert "visibility" in text and "text_contains" in text
    assert "API_KEY" not in text and "password" not in text.lower()


def test_apply_valid_proposal_adds_oracle_and_clears_issue():
    from core.case_compile import compile_case
    case, issues = compile_case(_raw(), "https://test.example/list")
    line = "列表数据对应刷新"
    result = apply_proposals(case, issues, [{"line": line, "kind": "text_contains",
                                             "value": "刷新", "reason": "刷新后可见"}])
    assert result["applied"] and not result["rejected"]
    assert any(oracle.get("kind") == "text_contains" and oracle["exec"]["value"] == "刷新"
               for oracle in result["case"]["oracles"])
    assert line not in [issue["line"] for issue in result["case"]["issues"]
                        if issue["code"] == "NOT_OBSERVABLE"]


def test_proposal_on_deterministically_covered_line_is_reported_not_rejected():
    """确定性能力已覆盖的行,提案应记为 already_resolved,而不是非法提案。"""
    from core.case_compile import compile_case
    case, issues = compile_case(_raw(), "https://test.example/list")
    result = apply_proposals(case, issues, [{"line": "页面提示“保存成功”",
                                             "kind": "visibility", "value": "保存成功"}])
    assert not result["applied"] and not result["rejected"]
    assert result["already_resolved"][0]["reason"].startswith("确定性规则已覆盖")
    # 不会为同一行再加一条重复断言
    assert len(result["case"]["oracles"]) == len(case["oracles"])


def test_unknown_kind_or_line_is_rejected_not_guessed():
    from core.case_compile import compile_case
    case, issues = compile_case(_raw(), "https://test.example/list")
    result = apply_proposals(case, issues, [
        {"line": "列表数据对应刷新", "kind": "telepathy", "value": "x"},
        {"line": "不存在的行", "kind": "visibility", "value": "x"},
    ])
    assert len(result["rejected"]) == 2 and not result["applied"]
    assert len(result["case"]["oracles"]) == len(case["oracles"])


def test_parse_proposals_tolerates_code_fence():
    text = "```json\n[{\"line\": \"a\", \"kind\": \"count\", \"value\": \"3\"}]\n```"
    assert parse_proposals(text) == [{"line": "a", "kind": "count", "value": "3"}]


def test_compile_with_fake_llm_end_to_end():
    def fake_llm(messages):
        return json.dumps([{"line": "列表数据对应刷新", "kind": "text_contains",
                            "value": "刷新"}], ensure_ascii=False)
    case, issues, audit = compile_case_with_llm(_raw(), "https://test.example/list", fake_llm)
    assert audit["applied"] == 1
    assert any(oracle.get("kind") == "text_contains" for oracle in case["oracles"])


def test_compile_without_llm_is_unchanged():
    from core.case_compile import compile_case
    plain, plain_issues = compile_case(_raw(), "https://test.example/list")
    same, same_issues, audit = compile_case_with_llm(_raw(), "https://test.example/list", None)
    assert same == plain and same_issues == plain_issues
    assert audit["enabled"] is False
