"""P0-2:AI 写用例产品化 —— 受护栏的 AI 草案通道。

流程(每一步都不允许绕过):
  1. 确定性 casegen 先产出草案(只认页模型事实);
  2. 可选 LLM pass:只对 open_questions / UNMAPPED_EXPECTATION 的**原文行**提
     「行 → kind/value」提案,kind 必须是共享枚举 KIND_MAP,数字类 kind 取值必须
     是数字,精确命中原文行才应用,其余进 rejected 审计(复用 llm_compile 护栏);
  3. 应用后重算状态,过 validate_v2 与 case-audit;
  4. 产物标 ``approval.status = draft`` 与 provenance(``generated_by: ai|casegen``、
     model、source_file/row、commit),等待人工确认(crosscheck case-review)才变
     ``human_verified``。

零业务:不在本模块出现任何业务词;提示词只带用例原文与未解析行,不带凭据/环境。
"""
from __future__ import annotations

import copy
import json
from typing import Any, Callable

from core.case_auditor import audit_case
from core.case_v2 import validate_v2
from core.llm_compile import (
    ALLOWED_KINDS, SYSTEM_PROMPT, _KIND_GUIDE, _proposal_oracle, parse_proposals,
)
from core.oracle_kinds import JUDGEABLE_OPERATORS
from core.provenance import build_provenance

ELIGIBLE_ISSUE_CODES = {"UNMAPPED_EXPECTATION"}
STEP_BAD_CODES = {"UNMAPPED_STEP", "AMBIGUOUS_STEP", "NEEDS_VALUE", "EXPECTED_BLOCK_UNSUPPORTED"}
# ui_exec 对这些 kind 给出严格布尔判定,但共享 KIND_MAP 记的是 exists;
# 与 casegen 一致改记 equals,才能进入严格可判集合。
_STRICT_OPERATOR_OVERRIDE = {"visibility": "equals", "status_groups": "equals",
                             "filter_controls": "equals"}


def eligible_lines(case: dict[str, Any]) -> list[str]:
    """可被 AI 提案命中的原文行:open_questions ∪ UNMAPPED_EXPECTATION 的 line。"""
    lines: list[str] = []
    for question in case.get("open_questions") or []:
        text = str(question)
        if text.strip() and text not in lines:
            lines.append(text)
    for issue in case.get("issues") or []:
        if issue.get("code") in ELIGIBLE_ISSUE_CODES and issue.get("line"):
            text = str(issue["line"])
            if text not in lines:
                lines.append(text)
    return lines


def build_ai_prompt(case: dict[str, Any]) -> list[dict[str, str]]:
    source = case.get("source") or {}
    payload = {
        "title": case.get("title", ""),
        "steps": source.get("steps", ""),
        "expected": source.get("expected", ""),
        "open_questions": eligible_lines(case),
        "allowed_kinds": ALLOWED_KINDS,
        "kind_guide": {kind: _KIND_GUIDE[kind] for kind in ALLOWED_KINDS if kind in _KIND_GUIDE},
    }
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def _ai_oracle(proposal: dict[str, Any]) -> dict[str, Any] | None:
    oracle = _proposal_oracle(proposal)
    if oracle is None:
        return None
    kind = str((oracle.get("exec") or {}).get("kind") or "")
    if kind in _STRICT_OPERATOR_OVERRIDE:
        oracle["operator"] = _STRICT_OPERATOR_OVERRIDE[kind]
    oracle["proposed_by"] = "llm"
    return oracle


def _judgeable(case: dict[str, Any]) -> bool:
    return any(str(o.get("proof")) == "ui" and str(o.get("operator")) in JUDGEABLE_OPERATORS
               for o in case.get("oracles") or [])


def _recompute_status(case: dict[str, Any]) -> str:
    """按与 casegen 相同的闸门重算状态(只增删 NO_JUDGEABLE_ORACLE/PARTIAL_COVERAGE)。"""
    generator = case.get("generator") if isinstance(case.get("generator"), dict) else {}
    if str(generator.get("status") or "") == "needs_api":
        return "needs_api"
    issues = case.setdefault("issues", [])
    step_bad = any(str(i.get("code")) in STEP_BAD_CODES for i in issues)
    missing_data = any(str(r.get("status")) == "missing"
                       for r in case.get("data_requirements") or [])
    if step_bad:
        return "needs_review"
    if missing_data:
        return "blocked_by_data"
    if not _judgeable(case):
        if not any(i.get("code") == "NO_JUDGEABLE_ORACLE" for i in issues):
            issues.append({"code": "NO_JUDGEABLE_ORACLE",
                           "message": "没有严格算子断言(equals/not_equals/matches),执行也无法判绿",
                           "line": ""})
        return "needs_review"
    case["issues"] = [i for i in issues if i.get("code") != "NO_JUDGEABLE_ORACLE"]
    if case.get("open_questions") and not any(i.get("code") == "PARTIAL_COVERAGE"
                                               for i in case["issues"]):
        case["issues"].append({"code": "PARTIAL_COVERAGE",
                               "message": f"{len(case['open_questions'])} 行预期未覆盖,仅执行已机判的断言",
                               "line": ""})
    return "executable"


def apply_ai_proposals(case: dict[str, Any],
                       proposals: list[dict[str, Any]] | None) -> dict[str, Any]:
    """校验并应用 AI 提案;返回新用例 + applied/rejected/already_resolved 审计,不改入参。"""
    result_case = copy.deepcopy(case)
    eligible = set(eligible_lines(result_case))
    covered = {str(o.get("source") or "") for o in result_case.get("oracles") or []}
    applied: list[dict] = []
    rejected: list[dict] = []
    already_resolved: list[dict] = []
    consumed: set[str] = set()
    for proposal in proposals or []:
        line = str(proposal.get("line") or "") if isinstance(proposal, dict) else ""
        if not line or line not in eligible:
            if line and line in covered:
                already_resolved.append({"proposal": proposal,
                                         "reason": "确定性规则已覆盖该行,提案未使用"})
            else:
                rejected.append({"proposal": proposal, "reason": "line 不在未解析预期中"})
            continue
        if line in consumed:
            rejected.append({"proposal": proposal, "reason": "同一行重复提案"})
            continue
        oracle = _ai_oracle(proposal) if isinstance(proposal, dict) else None
        if oracle is None:
            rejected.append({"proposal": proposal, "reason": "kind 不在允许枚举或取值非法"})
            continue
        result_case.setdefault("oracles", []).append(oracle)
        consumed.add(line)
        applied.append({"line": line, "kind": proposal.get("kind"), "value": proposal.get("value")})
    if applied:
        for index, oracle in enumerate(result_case["oracles"], 1):
            oracle["id"] = f"A-{index:03d}"
            if isinstance(oracle.get("exec"), dict):
                oracle["exec"]["id"] = oracle["id"]
        result_case["open_questions"] = [q for q in result_case.get("open_questions") or []
                                         if str(q) not in consumed]
        result_case["issues"] = [issue for issue in result_case.get("issues") or []
                                 if not (issue.get("code") in ELIGIBLE_ISSUE_CODES
                                         and str(issue.get("line") or "") in consumed)]
    status = _recompute_status(result_case)
    if isinstance(result_case.get("generator"), dict):
        result_case["generator"]["status"] = status
    errors = validate_v2(result_case)
    return {"case": result_case, "applied": applied, "rejected": rejected,
            "already_resolved": already_resolved, "status": status, "errors": errors}


def _audit_view(case: dict[str, Any]) -> dict[str, Any]:
    """适配审计口径:散文前置条件(list[str])按"对象=该行描述"转 dict;
    UI 用例未声明 actor 时补默认执行角色 operator(casegen 已显式写入 actors)。
    """
    view = copy.deepcopy(case)
    preconditions: list[Any] = []
    for item in case.get("preconditions") or []:
        if isinstance(item, dict):
            preconditions.append(item)
        elif str(item).strip():
            preconditions.append({"object": str(item).strip()})
    view["preconditions"] = preconditions
    if not (view.get("actors") or view.get("actor")):
        capability = str((view.get("action") or {}).get("capability") or "")
        if capability.startswith("ui"):
            view["actors"] = ["operator"]
    return view


def audit_draft(case: dict[str, Any]) -> dict[str, Any]:
    return audit_case(_audit_view(case))


def draft_case_with_ai(case: dict[str, Any], llm: Callable[[list[dict]], str] | None = None,
                       *, model: str = "") -> dict[str, Any]:
    """对一条确定性草案跑可选 AI 提案 → 重算状态 → provenance/audit → 标 draft。"""
    proposals = parse_proposals(llm(build_ai_prompt(case))) if llm is not None else []
    result = apply_ai_proposals(case, proposals)
    new_case = result["case"]
    provenance = dict(case.get("provenance") or build_provenance("casegen"))
    if result["applied"]:
        provenance["generated_by"] = "ai"
        provenance["model"] = str(model or "")
    new_case["provenance"] = provenance
    new_case["approval"] = {"status": "draft"}
    ai_audit = {
        "enabled": llm is not None or bool(proposals),
        "model": str(model or ""),
        "proposals": len(proposals),
        "applied": len(result["applied"]),
        "rejected": result["rejected"],
        "already_resolved": result["already_resolved"],
        "status": result["status"],
        "schema_errors": result["errors"],
    }
    new_case["ai_audit"] = ai_audit
    audit = audit_draft(new_case)
    return {"case": new_case, "audit": audit, "ai_audit": ai_audit}
