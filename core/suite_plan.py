"""Plan a test suite before execution: identity, intent, required layers and gaps."""
from __future__ import annotations

import hashlib
import html
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from core.clarification_lists import blocking_open_questions, executable_block_reason, extract_items
from core.risk_score import score_case, select_indices


_UI = re.compile(r"页面|页签|按钮|展示|显示|输入|点击|切换|弹窗|前端|UI|浏览器", re.I)
_API = re.compile(r"接口|API|HTTP|请求|响应|调用\s*(GET|POST|PUT|DELETE)|/[\w.-]+/api/", re.I)
# 否定语境里的“请求/接口”不算声明了 API 层:`不发起保存请求` 只是前置条件说明。
_NEGATED_API = re.compile(
    r"(?:不|未|没|无|勿|禁止|避免|不会|不要)\s*"
    r"(?:发起|发送|发出|触发|调用|产生|进行)\s*[^。；;\n]{0,8}?(?:请求|接口|响应|API)", re.I)
# `表\b` 需要排除“报表/列表/图表”这类普通词,只有独立成词的“表”才算数据库证据。
_DB = re.compile(r"数据库|查库|落库|(?<![报列图])表\b|字段|SQL|记录表|唯一索引|审计字段|数据一致", re.I)
_WRITE = re.compile(r"新增|创建|提交|保存|修改|删除|审批|转办|退回|关闭|撤回|下单|发起")
_QUERY = re.compile(r"查询|搜索|筛选|列表|分页|统计|角标|页签|展示|查看|详情")
_PERMISSION = re.compile(r"权限|角色|数据隔离|可见|不可见|越权|账号")
_WORKFLOW = re.compile(r"状态|流转|节点|审批|按钮链|前置|处理中|完成|退回|转办")
_NEGATIVE = re.compile(r"拒绝|拦截|不允许|不可|不能|异常|错误|边界|无权限|不出现")


def _case_text(raw: Any) -> str:
    return "\n".join(str(getattr(raw, field, "") or "") for field in (
        "name", "module", "tags", "preconditions", "notes", "steps_text", "expected_text"
    ))


def _api_required(text: str) -> bool:
    if not _API.search(text):
        return False
    return bool(_API.search(_NEGATED_API.sub("", text)))


def suite_fingerprint(raws: list[Any]) -> str:
    """Stable identity that changes when case IDs are reused with different semantics."""
    rows = [f"{raw.case_id}\t{raw.name.strip()}\t{getattr(raw, 'module', '').strip()}" for raw in raws]
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()[:16]


def classify_text(text: str) -> tuple[list[str], list[str]]:
    """从用例原文识别意图与必需执行层(纯函数,风险评分与套件规划共用)。"""
    intents = []
    for name, pattern in (
        ("permission", _PERMISSION), ("workflow", _WORKFLOW), ("negative", _NEGATIVE),
        ("write", _WRITE), ("query", _QUERY),
    ):
        if pattern.search(text):
            intents.append(name)
    if not intents:
        intents.append("other")

    required = []
    if _UI.search(text):
        required.append("ui")
    if _API.search(text) and _api_required(text):
        required.append("api")
    if _DB.search(text):
        required.append("db")
    if not required:
        if "write" in intents:
            required = ["api", "db"]
        elif "query" in intents:
            required = ["api"]
        else:
            required = ["manual"]
    return intents, required


def classify_case(raw: Any, *, module_criticality: dict | None = None,
                  defect_history: dict | None = None,
                  thresholds: dict | None = None) -> dict[str, Any]:
    text = _case_text(raw)
    intents, required = classify_text(text)
    risk = score_case(raw, intents=intents, required_layers=required, text=text,
                      module_criticality=module_criticality,
                      defect_history=defect_history, thresholds=thresholds)
    priority = str(getattr(raw, "level", "") or "").upper()
    return {
        "case_id": raw.case_id,
        "title": raw.name,
        "module": getattr(raw, "category", "") or getattr(raw, "module", ""),
        "priority": priority,
        "intents": intents,
        "required_layers": required,
        "three_layer_required": all(layer in required for layer in ("ui", "api", "db")),
        "risk_score": risk,
        "risk_priority": risk["priority"],
    }


def _provided_layers(spec: Any) -> list[str]:
    if spec.verify_status != "human_verified":
        return []
    layers = []
    if spec.mode == "ui" or spec.ui:
        layers.append("ui")
    if spec.mode in ("api", "write", "reconcile") or spec.request or (spec.ui or {}).get("url_pattern"):
        layers.append("api")
    if spec.mode == "reconcile" or (spec.assertions or {}).get("db") or (
        spec.mode == "ui" and getattr(spec, "db", "") and getattr(spec, "feature", "")
    ):
        layers.append("db")
    if spec.mode == "script":
        layers.append("script")
    return list(dict.fromkeys(layers))


def build_suite_plan(raws: list[Any], specs: list[Any], source: str = "", *, phase: str = "all",
                     module_criticality: dict | None = None,
                     defect_history: dict | None = None,
                     thresholds: dict | None = None,
                     top: int | None = None,
                     min_priority: str | None = None,
                     suite: dict | None = None) -> dict[str, Any]:
    by_id = {spec.case_id: spec for spec in specs}
    classified_rows = [
        classify_case(raw, module_criticality=module_criticality,
                      defect_history=defect_history, thresholds=thresholds)
        for raw in raws
    ]
    if top is not None or min_priority:
        risks = [row["risk_score"] for row in classified_rows]
        kept = select_indices(list(raws), risks, top=top, min_priority=min_priority)
    else:
        kept = list(range(len(raws)))
    cases = []
    for index in kept:
        raw = raws[index]
        item = classified_rows[index]
        spec = by_id.get(raw.case_id)
        provided = _provided_layers(spec) if spec else []
        phase_required = ["ui"] if phase == "ui" else item["required_layers"]
        missing = [layer for layer in phase_required if layer not in provided]
        review = list(getattr(spec, "needs_review", []) or []) if spec else ["未生成规格"]
        raw_payload = getattr(spec, "raw", {}) if spec else {}
        raw_v2 = raw_payload.get("raw_v2") if isinstance(raw_payload, dict) else {}
        blocking_items = blocking_open_questions(extract_items(raw_v2)) if raw_v2 else []
        blocking_reason = executable_block_reason(blocking_items) if blocking_items else ""
        base_blocked = getattr(spec, "blocked", "") if spec else ""
        blocked_reason = base_blocked or blocking_reason
        item.update({
            "provided_layers": provided,
            "phase": phase,
            "phase_required_layers": phase_required,
            "optional_layers": sorted(set(item["required_layers"]) - set(phase_required)),
            "missing_layers": missing,
            "mode": getattr(spec, "mode", "") if spec else "",
            "verify_status": getattr(spec, "verify_status", "") if spec else "",
            "blocked": blocked_reason,
            "blocking_questions": [entry["id"] for entry in blocking_items],
            "needs_review": review,
            "executable": bool(spec and spec.verify_status == "human_verified"
                               and not spec.blocked and not missing and not blocking_items),
        })
        cases.append(item)

    required_counts = Counter(layer for case in cases for layer in case["required_layers"])
    provided_counts = Counter(layer for case in cases for layer in case["provided_layers"])
    intent_counts = Counter(intent for case in cases for intent in case["intents"])
    plan = {
        "suite_id": suite_fingerprint(raws),
        "source": source,
        "total": len(cases),
        "intents": dict(intent_counts),
        "required_layers": dict(required_counts),
        "provided_layers": dict(provided_counts),
        "three_layer_required": sum(case["three_layer_required"] for case in cases),
        "three_layer_ready": sum(case["three_layer_required"] and not case["missing_layers"] for case in cases),
        "executable": sum(case["executable"] for case in cases),
        "blocked": sum(bool(case["blocked"]) for case in cases),
        "coverage_gaps": sum(bool(case["missing_layers"]) for case in cases),
        "phase": phase,
        "cases": cases,
    }
    if isinstance(suite, dict) and suite.get("sequences"):
        from core.suite_sequence import build_sequence_plan
        available: set[str] = set()
        for raw in raws:
            for value in (getattr(raw, "case_id", ""), getattr(raw, "case_key", "")):
                if str(value or "").strip():
                    available.add(str(value).strip())
        for spec in specs:
            for value in (
                getattr(spec, "case_id", ""),
                (getattr(spec, "raw", {}) or {}).get("canonical_case_key", ""),
                (getattr(spec, "raw", {}) or {}).get("canonical_case_id", ""),
            ):
                if str(value or "").strip():
                    available.add(str(value).strip())
        seq_plan = build_sequence_plan(suite, specs=specs, case_keys=available)
        plan["sequences"] = seq_plan["sequences"]
        plan["sequence_errors"] = seq_plan["errors"]
    return plan


def write_suite_plan(plan: dict[str, Any], output_dir: str | Path) -> tuple[Path, Path]:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    json_path = output / "suite_plan.json"
    md_path = output / "suite_plan.md"
    json_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# 测试套件规划与覆盖报告", "",
        f"- 套件指纹: `{plan['suite_id']}`", f"- 来源: `{plan.get('source', '')}`",
        f"- 用例总数: {plan['total']}", f"- 测试意图: {plan['intents']}",
        f"- 要求层: {plan['required_layers']}", f"- 已具备层: {plan['provided_layers']}",
        f"- 要求 UI+API+DB: {plan['three_layer_required']}",
        f"- 已具备 UI+API+DB: {plan['three_layer_ready']}",
        f"- 可直接执行: {plan['executable']}", f"- 业务口径阻塞: {plan['blocked']}",
        f"- 存在覆盖缺口: {plan['coverage_gaps']}", "",
        "|用例|标题|意图|要求层|已具备|缺口|状态|", "|---|---|---|---|---|---|---|",
    ]
    for case in plan["cases"]:
        status = "BLOCKED" if case["blocked"] else "READY" if case["executable"] else "DRAFT"
        lines.append(
            f"|{case['case_id']}|{case['title']}|{','.join(case['intents'])}|"
            f"{','.join(case['required_layers'])}|{','.join(case['provided_layers'])}|"
            f"{','.join(case['missing_layers']) or '—'}|{status}|"
        )
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, md_path


def render_plan_html(plan: dict[str, Any]) -> str:
    rows = []
    for case in plan["cases"]:
        rows.append("<tr>" + "".join(f"<td>{html.escape(str(value))}</td>" for value in (
            case["case_id"], case["title"], ", ".join(case["intents"]),
            ", ".join(case["required_layers"]), ", ".join(case["provided_layers"]),
            ", ".join(case["missing_layers"]) or "—",
        )) + "</tr>")
    return "<table><tr><th>用例</th><th>标题</th><th>意图</th><th>要求层</th><th>已具备</th><th>缺口</th></tr>" + "".join(rows) + "</table>"
