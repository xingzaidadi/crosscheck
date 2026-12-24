"""P1-3:requirement_intake —— PRD 材料 → 编号条目(规则抽取/候选校验/用例草稿/覆盖统计)。

零业务、确定性(除外部候选输入外无随机与时间因子)、只用标准库:
  * extract_requirements:  按行匹配 4 类规则句式(must_show / must_not /
                           only_when / conditional),产出编号条目 REQ-001…;
                           从文本抽角色/数据前提/页面事实;缺页面事实或角色
                           判定 NEEDS_INPUT 并给出 blocking 未决问题,其余缺失
                           信息给出 info 级问题;
  * ingest_candidates:     接收外部(LLM)候选,强制校验 source_quote 必须是
                           prd_text 中的子串(去首尾空白后匹配),不合法即拒绝;
                           合法条目补 source_line 并按序顺延 req_id;
  * draft_cases:           仅把 status == "ready" 的条目转成 v2 用例草稿
                           (schema_version=2),全部通过 core.case_v2.validate_v2,
                           可直接进入 case_auditor / case_review 审批链路;
  * coverage_report / write_coverage_report / render_coverage_markdown:
                           P0/P1 条目 ↔ 用例覆盖统计与中文报表输出。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# 规则模式:顺序即匹配优先级,一行只归属首个命中的规则。
RULE_PATTERNS: dict[str, re.Pattern[str]] = {
    "must_show": re.compile(r"应(?:当)?(?:显示|展示|呈现)"),
    "must_not": re.compile(r"(?:不允许|禁止|不得)"),
    "only_when": re.compile(r"仅[^。；;\n]{0,30}?(?:才(?:能|可)|方可)"),
    "conditional": re.compile(r"若([^,，。；;\n]{1,40})[,，]?\s*则"),
}

VALID_PRIORITIES = ("P0", "P1", "P2")
P0_MARKERS = ("必须", "不允许", "禁止", "仅")
P1_MARKERS = ("若", "条件")

# markdown 列表前缀:- / * / + 或 "1. " / "1、"。
_LIST_PREFIX = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)、]\s*)")
# 角色抽取:角色：xxx / 作为 xxx / 角色 xxx。
_ROLE_PATTERNS = (
    re.compile(r"角色[：:]\s*([^\s，,。；;、]+)"),
    re.compile(r"作为\s*([^\s，,。；;、]+)"),
    re.compile(r"角色\s+([^\s，,。；;、]+)"),
)
# 数据前提:显式 "前置：" 子句,或 "已有/已存在/存在" 短语。
_PRECONDITION_CLAUSE = re.compile(r"前置(?:条件)?[：:]\s*([^。；;\n]+)")
_PRECONDITION_PHRASE = re.compile(r"(?:已有|已存在|存在)[^\s，,。；;、则]*")
# 页面事实:"在「X」页面" / "「X」页面" / "在X页面中" / "X页面中" / "页面显示"。
_PAGE_NAME_PATTERNS = (
    (re.compile(r"在「([^」]{1,40})」页"), "页面：「{name}」"),
    (re.compile(r"「([^」]{1,40})」页面"), "页面：「{name}」"),
    (re.compile(r"在([^\s，,。；;：:「」]{1,20})页面(?:中|上|内)"), "页面：{name}"),
    (re.compile(r"(?<![在」])([^\s，,。；;：:「」]{1,20})页面(?:中|上|内)"), "页面：{name}"),
)
_PAGE_ACTION = re.compile(r"页面(?:显示|展示|呈现|出现)")
# 规则 → 验收句模板({quote} 为来源引用截断)。
_ACCEPTANCE_TEMPLATES: dict[str, tuple[str, ...]] = {
    "must_show": (
        "界面按条目要求在对应页面展示目标内容",
        "展示结果与来源引用「{quote}」一致",
    ),
    "must_not": (
        "界面上不出现条目所禁止的内容或操作入口",
        "若出现被禁止项则判定该条目验证不通过",
    ),
    "only_when": (
        "仅限定条件满足时目标入口或内容才可用",
        "限定条件不满足时目标入口不可用或不可见",
    ),
    "conditional": (
        "条件成立时按条目所述分支展示或执行结果",
        "条件不成立时不触发该分支并保持原有状态",
    ),
}
# 去标点(中文标点与空白均属 \W)用于覆盖判定的关键片段。
_PUNCT = re.compile(r"[\W_]+")


def _truncate(text: str, limit: int) -> str:
    """按字符数截断文本。"""
    value = str(text or "")
    return value if len(value) <= limit else value[:limit]


def _strip_punct(text: str) -> str:
    """去掉标点与空白,保留文字与数字。"""
    return _PUNCT.sub("", str(text or ""))


def _strip_list_prefix(line: str) -> str:
    """去掉行首 markdown 列表前缀并 strip。"""
    return _LIST_PREFIX.sub("", line).strip()


def _match_rule(text: str) -> str:
    """返回首个命中的规则名;均不命中返回空串。"""
    for rule, pattern in RULE_PATTERNS.items():
        if pattern.search(text):
            return rule
    return ""


def _extract_role(text: str) -> str:
    """从文本抽角色:角色：xxx / 作为 xxx / 角色 xxx,抽不到返回空串。"""
    for pattern in _ROLE_PATTERNS:
        match = pattern.search(text)
        if match:
            role = match.group(1).strip()
            if role:
                return role
    return ""


def _data_preconditions(text: str) -> list[str]:
    """从 "前置" 子句或 "已有/已存在/存在" 短语抽数据前提。"""
    clauses = [match.group(1).strip(" ，,、")
               for match in _PRECONDITION_CLAUSE.finditer(text)]
    clauses = [clause for clause in clauses if clause]
    if clauses:
        return clauses
    out: list[str] = []
    for match in _PRECONDITION_PHRASE.finditer(text):
        phrase = match.group(0).strip(" ，,、")
        if phrase and phrase not in out:
            out.append(phrase)
    return out


def _page_facts(text: str) -> list[str]:
    """从文本抽页面事实(页面名/页面展示动作),抽不到返回空列表。"""
    facts: list[str] = []
    for pattern, template in _PAGE_NAME_PATTERNS:
        for match in pattern.finditer(text):
            name = match.group(1).strip()
            if name:
                fact = template.format(name=name)
                if fact not in facts:
                    facts.append(fact)
    for match in _PAGE_ACTION.finditer(text):
        fact = match.group(0)
        if fact not in facts:
            facts.append(fact)
    return facts


def _priority(text: str) -> str:
    """优先级:含 必须/不允许/禁止/仅 → P0;含 若/条件 → P1;否则 P2。"""
    if any(marker in text for marker in P0_MARKERS):
        return "P0"
    if any(marker in text for marker in P1_MARKERS):
        return "P1"
    return "P2"


def _acceptance(rule: str, quote: str) -> list[str]:
    """按规则生成 1~2 条明确验收句。"""
    templates = _ACCEPTANCE_TEMPLATES.get(rule) or (
        "按来源引用「{quote}」在界面上验证该条目",)
    short_quote = _truncate(quote, 40)
    return [template.format(quote=short_quote) for template in templates]


def _locate_line(text: str, index: int) -> int:
    """把字符下标换算成 1-based 行号。"""
    return text.count("\n", 0, max(0, index)) + 1


def extract_requirements(prd_text: str, *, source: str = "prd",
                         module: str = "") -> dict[str, Any]:
    """按行抽取编号条目;未命中 4 类规则的行不产出条目。"""
    raw = str(prd_text or "")
    items: list[dict[str, Any]] = []
    open_questions: list[dict[str, Any]] = []
    needs_input: list[str] = []
    rule_counts: dict[str, int] = {rule: 0 for rule in RULE_PATTERNS}
    for lineno, raw_line in enumerate(raw.splitlines(), start=1):
        source_quote = raw_line.strip()
        if not source_quote:
            continue
        text = _strip_list_prefix(raw_line)
        if not text:
            continue
        rule = _match_rule(text)
        if not rule:
            continue
        req_id = f"REQ-{len(items) + 1:03d}"
        role = _extract_role(text)
        page_facts = _page_facts(text)
        preconditions = _data_preconditions(text)
        priority = _priority(text)
        status = "ready" if page_facts and role else "NEEDS_INPUT"
        items.append({
            "req_id": req_id,
            "text": text,
            "rule": rule,
            "source_quote": source_quote,
            "source_line": lineno,
            "module": module,
            "role": role,
            "acceptance_criteria": _acceptance(rule, source_quote),
            "data_preconditions": preconditions,
            "priority": priority,
            "page_facts": page_facts,
            "status": status,
        })
        rule_counts[rule] += 1
        if not page_facts:
            open_questions.append({
                "req_id": req_id, "kind": "question", "severity": "blocking",
                "text": "缺少页面事实：材料未指明条目所在页面或页面展示位置",
            })
        if not role:
            open_questions.append({
                "req_id": req_id, "kind": "question", "severity": "blocking",
                "text": "缺少角色：材料未指明该条目的执行角色",
            })
        if not preconditions:
            open_questions.append({
                "req_id": req_id, "kind": "question", "severity": "info",
                "text": "未声明数据前提：执行前需确认所需测试数据",
            })
        if status == "NEEDS_INPUT":
            needs_input.append(req_id)
    return {
        "schema_version": 1,
        "source": source,
        "total": len(items),
        "items": items,
        "open_questions": open_questions,
        "needs_input": needs_input,
        "rule_counts": rule_counts,
    }


def ingest_candidates(candidates: list[dict[str, Any]],
                      *, prd_text: str) -> dict[str, Any]:
    """校验外部(LLM)候选并转为条目。

    必须带 source_quote 且去首尾空白后是 prd_text 的子串,否则丢弃记入
    rejected;accepted 条目补 source_line 并按接收顺序顺延 req_id。
    """
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    text = str(prd_text or "")
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            rejected.append({"candidate": candidate,
                             "reason": "candidate must be an object"})
            continue
        quote = str(candidate.get("source_quote") or "").strip()
        if not quote:
            rejected.append({"candidate": candidate, "reason": "missing source_quote"})
            continue
        index = text.find(quote)
        if index < 0:
            rejected.append({"candidate": candidate,
                             "reason": "source_quote not found in prd_text"})
            continue
        item_text = str(candidate.get("text") or "").strip() or quote
        rule = str(candidate.get("rule") or "").strip()
        if rule not in RULE_PATTERNS:
            rule = _match_rule(item_text)
        if rule not in RULE_PATTERNS:
            rejected.append({"candidate": candidate, "reason": "unsupported rule"})
            continue
        role = str(candidate.get("role") or "").strip() or _extract_role(item_text)
        page_facts = _string_list(candidate.get("page_facts")) or _page_facts(item_text)
        preconditions = (_string_list(candidate.get("data_preconditions"))
                         or _data_preconditions(item_text))
        acceptance = (_string_list(candidate.get("acceptance_criteria"))
                      or _acceptance(rule, quote))
        priority = str(candidate.get("priority") or "").strip()
        if priority not in VALID_PRIORITIES:
            priority = _priority(item_text)
        req_id = f"REQ-{len(accepted) + 1:03d}"
        accepted.append({
            "req_id": req_id,
            "text": item_text,
            "rule": rule,
            "source_quote": quote,
            "source_line": _locate_line(text, index),
            "module": str(candidate.get("module") or ""),
            "role": role,
            "acceptance_criteria": acceptance,
            "data_preconditions": preconditions,
            "priority": priority,
            "page_facts": page_facts,
            "status": "ready" if page_facts and role else "NEEDS_INPUT",
        })
    return {"accepted": accepted, "rejected": rejected}


def _string_list(value: Any) -> list[str]:
    """把候选字段规整为非空字符串列表(非列表返回空列表)。"""
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def draft_cases(intake: dict[str, Any]) -> list[dict[str, Any]]:
    """把 status == "ready" 的条目转成 v2 用例草稿(list[dict])。

    NEEDS_INPUT 条目不转草稿;草稿仅继承该条目的 blocking 级未决问题
    (ready 条目按定义没有 blocking 问题,故通常为空列表)。
    """
    blocking_by_req: dict[str, list[str]] = {}
    for question in intake.get("open_questions") or []:
        if not isinstance(question, dict):
            continue
        if str(question.get("severity") or "") != "blocking":
            continue
        req_id = str(question.get("req_id") or "")
        blocking_by_req.setdefault(req_id, []).append(str(question.get("text") or ""))
    drafts: list[dict[str, Any]] = []
    for item in intake.get("items") or []:
        if not isinstance(item, dict) or str(item.get("status") or "") != "ready":
            continue
        req_id = str(item.get("req_id") or "")
        text = str(item.get("text") or "")
        role = str(item.get("role") or "")
        draft: dict[str, Any] = {
            "schema_version": 2,
            "case_id": f"{req_id}-CASE",
            "title": _truncate(text, 80),
            "traceability": {
                "requirements": [req_id],
                "rules": [str(item.get("rule") or "")],
                "risks": [],
            },
            "intent": {"under_test": _truncate(text, 80)},
            "preconditions": list(item.get("data_preconditions") or []),
            "action": {"capability": "ui_run"},
            "steps": [],
            "oracles": [],
            "issues": [],
            "risk": "read_only",
            "status": "draft",
            "open_questions": list(blocking_by_req.get(req_id, [])),
            "source": {"steps": "", "expected": str(item.get("source_quote") or "")},
            "requirement_ref": req_id,
        }
        # actors 供 case_auditor 的角色检查读取。
        if role:
            draft["actors"] = [role]
        drafts.append(draft)
    return drafts


def _case_text(case: dict[str, Any]) -> str:
    """防御性拼出用例可检索文本:title / steps / expected / source.expected。"""
    parts: list[str] = [str(case.get("title") or ""), str(case.get("expected") or "")]
    steps = case.get("steps")
    if steps:
        if isinstance(steps, str):
            parts.append(steps)
        else:
            try:
                parts.append(json.dumps(steps, ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                parts.append(str(steps))
    source = case.get("source")
    if isinstance(source, dict):
        parts.append(str(source.get("expected") or ""))
    return " ".join(part for part in parts if part)


def _requirement_ref(case: dict[str, Any]) -> str:
    """读用例的 requirement_ref(兼容 source.requirement_ref)。"""
    ref = str(case.get("requirement_ref") or "")
    if not ref:
        source = case.get("source")
        if isinstance(source, dict):
            ref = str(source.get("requirement_ref") or "")
    return ref


def _covers(case: dict[str, Any], item: dict[str, Any]) -> bool:
    """判定单条用例是否覆盖条目。"""
    req_id = str(item.get("req_id") or "")
    if not req_id:
        return False
    traceability = case.get("traceability")
    if isinstance(traceability, dict):
        requirements = traceability.get("requirements") or []
        if isinstance(requirements, list) and req_id in [str(r) for r in requirements]:
            return True
    text = _case_text(case)
    if req_id in text:
        return True
    ref = _requirement_ref(case)
    if ref:
        # 显式绑定到其它条目时不走片段匹配,避免误判覆盖。
        return ref == req_id
    fragment = _strip_punct(str(item.get("text") or ""))[:12]
    return bool(fragment) and fragment in _strip_punct(text)


def coverage_report(intake: dict[str, Any],
                    cases: list[dict[str, Any]]) -> dict[str, Any]:
    """统计 P0/P1 条目被用例覆盖情况;cases 可缺字段(防御性读取)。"""
    items = [item for item in intake.get("items") or [] if isinstance(item, dict)]
    case_list = [case for case in cases or [] if isinstance(case, dict)]
    by_requirement: dict[str, dict[str, Any]] = {}
    uncovered: list[str] = []
    p0_total = p0_covered = p1_total = p1_covered = 0
    for item in items:
        req_id = str(item.get("req_id") or "")
        priority = str(item.get("priority") or "P2")
        matched_ids = [str(case.get("case_id") or "") for case in case_list
                       if _covers(case, item)]
        covered = bool(matched_ids)
        by_requirement[req_id] = {
            "priority": priority,
            "status": str(item.get("status") or ""),
            "covered": covered,
            "case_ids": matched_ids,
        }
        if priority == "P0":
            p0_total += 1
            if covered:
                p0_covered += 1
        elif priority == "P1":
            p1_total += 1
            if covered:
                p1_covered += 1
        if priority in ("P0", "P1") and not covered:
            uncovered.append(req_id)
    total_priority = p0_total + p1_total
    covered_priority = p0_covered + p1_covered
    coverage = round(covered_priority / total_priority, 3) if total_priority else 0.0
    return {
        "schema_version": 1,
        "total": len(items),
        "ready": sum(1 for item in items if str(item.get("status") or "") == "ready"),
        "needs_input": sum(1 for item in items
                           if str(item.get("status") or "") == "NEEDS_INPUT"),
        "p0_total": p0_total,
        "p0_covered": p0_covered,
        "p1_total": p1_total,
        "p1_covered": p1_covered,
        "coverage": coverage,
        "uncovered": uncovered,
        "by_requirement": by_requirement,
    }


def write_coverage_report(report: dict[str, Any], output: str | Path) -> Path:
    """把覆盖报告写成 UTF-8 JSON 文件,返回写入路径。"""
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def render_coverage_markdown(report: dict[str, Any]) -> str:
    """把覆盖报告渲染为中文 Markdown 表格。"""
    by_requirement = report.get("by_requirement") or {}
    lines = [
        "# 条目覆盖报告",
        "",
        f"- 条目总数：{report.get('total', 0)}"
        f"（ready {report.get('ready', 0)} / needs_input {report.get('needs_input', 0)}）",
        f"- P0 覆盖：{report.get('p0_covered', 0)}/{report.get('p0_total', 0)}",
        f"- P1 覆盖：{report.get('p1_covered', 0)}/{report.get('p1_total', 0)}",
        f"- P0/P1 覆盖率：{report.get('coverage', 0.0)}",
        "",
        "| 条目 | 优先级 | 状态 | 已覆盖 | 用例 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for req_id in sorted(by_requirement):
        row = by_requirement.get(req_id) or {}
        case_ids = ", ".join(str(case_id) for case_id in row.get("case_ids") or []) or "-"
        covered = "是" if row.get("covered") else "否"
        lines.append(f"| {req_id} | {row.get('priority', '')} | {row.get('status', '')} "
                     f"| {covered} | {case_ids} |")
    uncovered = report.get("uncovered") or []
    lines.append("")
    lines.append("未覆盖 P0/P1 条目：" + ("、".join(str(req_id) for req_id in uncovered)
                                     if uncovered else "无"))
    return "\n".join(lines) + "\n"
