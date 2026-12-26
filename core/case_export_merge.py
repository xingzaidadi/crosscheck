"""三.3 三方语义合并:原用例 / 导出文件(人工修改前) / 人工修改后 → 合并结果。

规则(逐字段三方合并,基线 = 导出文件):

  - 人工没改(修改后 == 导出基线)→ 保留原用例当前值(包括原用例在导出后发生的变更);
  - 原用例没变(原用例 == 导出基线)且人工改了 → 采用人工修改;
  - 双方改成同一个值 → 无冲突,保留;
  - 原用例与人工修改都改了且值不同 → 冲突:保留原用例当前值,记入 conflicts / review;
  - 人工整条删除某个步骤/oracle/问题/issue(修改后该条目所有字段都不存在):
      原用例与基线一致 → 删除;原用例已变更 → 冲突(不自动删除);
  - 人工新增的行(修改后出现、原用例与基线都没有的条目)→ 追加;
  - 人工表里出现原用例集里没有的 case_id → 记入 unknown_cases / review,不合并。

合并后内容变化的用例:若原先已审批(approval.content_hash 非空或 status=human_verified),
重算 content_hash 并把 approval 标记为 needs_reapproval(stale=True),记入
reapproval_required 与 review;重新走 review_case(accept) 后哈希一致、标记清除。

本模块不改入参(返回深拷贝),输出确定(无时间戳/随机数)。
"""
from __future__ import annotations

import copy
import json
from typing import Any

from core.case_v2 import content_hash
from core.clarification_lists import normalize_item
from core.reporting.case_exporter import (
    _issue_parts,
    _question_parts,
    _text,
    clarifications_text,
    fail_policy_text,
    flatten_case,
    preconditions_text,
    scenario_type_text,
)

MERGE_SCHEMA_VERSION = 1
REVIEW_TYPES = ("conflict", "reapproval", "unknown_case")

_CASE_FIELDS = ("title", "risk", "scenario_type", "preconditions",
                "fail_policy", "clarifications")
_STEP_FIELDS = ("action", "target", "value", "selector")
_ORACLE_FIELDS = ("subject", "operator", "expected", "proof")
_ISSUE_FIELDS = ("code", "message")
_PREFIX_NAMES = ("steps[", "oracles[", "open_questions[", "issues[")


# ── 语义扁平化 ────────────────────────────────────────────────────────

def _prefix_of(key: str) -> str:
    for name in _PREFIX_NAMES:
        if key.startswith(name):
            end = key.find("]")
            if end > 0:
                return key[: end + 1]
    return ""


def _split_key(key: str) -> tuple[str, str, str]:
    """'steps[0].target' → ('steps', '0', 'target');'open_questions[1]' → ('open_questions', '1', '')。"""
    head, _, field = key.partition(".")
    name, _, ident = head.partition("[")
    return name, ident.rstrip("]"), field


def case_semantic_flat(case: dict) -> dict[str, str]:
    """一条用例 → 可人工编辑的语义字段字典(键即合并字段名,值均为字符串)。"""
    case = case if isinstance(case, dict) else {}
    flat: dict[str, str] = {}
    flat["title"] = _text(case.get("title")).strip()
    flat["risk"] = _text(case.get("risk")).strip()
    flat["scenario_type"] = scenario_type_text(case)
    flat["preconditions"] = preconditions_text(case)
    flat["fail_policy"] = fail_policy_text(case)
    flat["clarifications"] = clarifications_text(case)

    steps = case.get("steps") if isinstance(case.get("steps"), list) else []
    for i, step in enumerate(steps):
        if isinstance(step, dict):
            for field in _STEP_FIELDS:
                flat[f"steps[{i}].{field}"] = _text(step.get(field)).strip()
        else:
            flat[f"steps[{i}].action"] = _text(step).strip()
            for field in _STEP_FIELDS[1:]:
                flat[f"steps[{i}].{field}"] = ""

    oracles = case.get("oracles") if isinstance(case.get("oracles"), list) else []
    for i, oracle in enumerate(oracles):
        if isinstance(oracle, dict):
            oid = _text(oracle.get("id")).strip() or f"#{i + 1}"
            for field in _ORACLE_FIELDS:
                flat[f"oracles[{oid}].{field}"] = _text(oracle.get(field)).strip()
        else:
            oid = f"#{i + 1}"
            flat[f"oracles[{oid}].subject"] = _text(oracle).strip()
            for field in _ORACLE_FIELDS[1:]:
                flat[f"oracles[{oid}].{field}"] = ""

    questions = case.get("open_questions") if isinstance(case.get("open_questions"), list) else []
    for i, question in enumerate(questions):
        text, _hints = _question_parts(question)
        flat[f"open_questions[{i}]"] = text.strip()

    issues = case.get("issues") if isinstance(case.get("issues"), list) else []
    for i, issue in enumerate(issues):
        code, message, _hints = _issue_parts(issue)
        flat[f"issues[{i}].code"] = code.strip()
        flat[f"issues[{i}].message"] = message.strip()
    return flat


def _int_or_none(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _next_index(used: set[int]) -> int:
    """已占用下标集合(0 基)→ 下一个未占用的 1 基序号。"""
    return (max(used) + 2) if used else 1


def rows_semantic_flat(rows: list[dict] | None) -> dict[str, dict[str, str]]:
    """导出行(含人工修改后的行)→ {case_id: 语义字段字典},与 case_semantic_flat 同口径。

    行定位优先用 item_index(三.3 新导出),旧导出缺 item_index 时回退
    step_index / oracle_id / 出现顺序。
    """
    grouped: dict[str, list[dict]] = {}
    order: list[str] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        case_id = _text(row.get("case_id")).strip()
        if not case_id:
            continue
        if case_id not in grouped:
            grouped[case_id] = []
            order.append(case_id)
        grouped[case_id].append(row)

    result: dict[str, dict[str, str]] = {}
    for case_id in order:
        case_rows = grouped[case_id]
        first = case_rows[0]
        flat: dict[str, str] = {}
        for field in _CASE_FIELDS:
            flat[field] = _text(first.get(field)).strip()

        by_section: dict[str, list[dict]] = {}
        for row in case_rows:
            by_section.setdefault(_text(row.get("section")).strip(), []).append(row)

        used: set[int] = set()
        for row in by_section.get("step", []):
            index = _int_or_none(row.get("item_index"))
            if index is None or index < 1:
                index = _int_or_none(row.get("step_index"))
            if index is None or index < 1 or (index - 1) in used:
                index = _next_index(used)
            used.add(index - 1)
            for field in _STEP_FIELDS:
                flat[f"steps[{index - 1}].{field}"] = _text(row.get(field)).strip()

        for position, row in enumerate(by_section.get("oracle", []), start=1):
            oid = _text(row.get("oracle_id")).strip()
            if not oid:
                index = _int_or_none(row.get("item_index")) or position
                oid = f"#{index}"
            flat[f"oracles[{oid}].subject"] = _text(row.get("oracle_subject")).strip()
            flat[f"oracles[{oid}].operator"] = _text(row.get("oracle_operator")).strip()
            flat[f"oracles[{oid}].expected"] = _text(row.get("oracle_expected")).strip()
            flat[f"oracles[{oid}].proof"] = _text(row.get("oracle_proof")).strip()

        used = set()
        for row in by_section.get("open_question", []):
            index = _int_or_none(row.get("item_index"))
            if index is None or index < 1 or (index - 1) in used:
                index = _next_index(used)
            used.add(index - 1)
            flat[f"open_questions[{index - 1}]"] = _text(row.get("open_question")).strip()

        used = set()
        for row in by_section.get("issue", []):
            index = _int_or_none(row.get("item_index"))
            if index is None or index < 1 or (index - 1) in used:
                index = _next_index(used)
            used.add(index - 1)
            flat[f"issues[{index - 1}].code"] = _text(row.get("issue_code")).strip()
            flat[f"issues[{index - 1}].message"] = _text(row.get("issue_message")).strip()

        result[case_id] = flat
    return result


# ── 值回填 ────────────────────────────────────────────────────────────

def _coerce_like(original: Any, text: str) -> Any:
    """按原值类型把人工编辑的字符串回填:bool / int / float / json 容器,否则原样字符串。"""
    if isinstance(original, bool):
        lowered = text.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
        return text
    if isinstance(original, int):
        try:
            return int(text.strip())
        except (TypeError, ValueError):
            return text
    if isinstance(original, float):
        try:
            return float(text.strip())
        except (TypeError, ValueError):
            return text
    if isinstance(original, (list, dict)):
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return text
    return text


def _parse_clarifications(text: str) -> tuple[list[dict] | None, str]:
    """人工编辑后的 clarifications 文本 → 条目列表;非法返回 (None, 原因)。"""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None, "clarifications 不是合法 JSON"
    if not isinstance(data, list):
        return None, "clarifications 必须是对象数组"
    items: list[dict] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            return None, f"clarifications[{index}] 必须是对象"
        if "kind" in item:
            try:
                item = normalize_item(item)
            except ValueError as exc:
                return None, f"clarifications[{index}] 非法: {exc}"
        items.append(item)
    return items, ""


def _safe_hash(case: dict) -> str:
    try:
        return content_hash(case)
    except (TypeError, ValueError, AttributeError):
        return ""


def _needs_reapproval(approval: dict) -> bool:
    return (bool(_text(approval.get("content_hash")).strip())
            or _text(approval.get("status")).strip() == "human_verified")


def _prefix_summary(flat: dict[str, str], prefix: str) -> str:
    parts = []
    for key, value in flat.items():
        if _prefix_of(key) == prefix:
            text = _text(value).strip()
            if text:
                parts.append(text)
    return " ".join(parts)


def _prefix_sort_key(prefix: str) -> tuple:
    name, ident, _field = _split_key(prefix)
    try:
        return (name, 0, int(ident), "")
    except ValueError:
        return (name, 1, 0, ident)


def _find_oracle_index(case: dict, key: str) -> int | None:
    oracles = case.get("oracles") if isinstance(case.get("oracles"), list) else []
    for i, oracle in enumerate(oracles):
        if not isinstance(oracle, dict):
            continue
        oid = _text(oracle.get("id")).strip()
        if (oid or f"#{i + 1}") == key:
            return i
    return None


def _next_oracle_id(case: dict) -> str:
    existing = {_text(o.get("id")).strip()
                for o in (case.get("oracles") or []) if isinstance(o, dict)}
    n = 1
    while f"NEW-ORACLE-{n}" in existing:
        n += 1
    return f"NEW-ORACLE-{n}"


# ── 单字段回填(把人工修改写进 merged;失败返回冲突原因) ─────────────

def _apply_field(merged: dict, key: str, text: str) -> str:
    if key == "title":
        merged["title"] = text
        return ""
    if key == "risk":
        merged["risk"] = text
        return ""
    if key == "scenario_type":
        merged["scenario_type"] = text
        return ""
    if key == "fail_policy":
        merged["fail_policy"] = text
        return ""
    if key == "preconditions":
        merged["preconditions"] = [line.strip() for line in text.splitlines() if line.strip()]
        return ""
    if key == "clarifications":
        items, error = _parse_clarifications(text)
        if items is None:
            return error
        target = "clarification_list" if (
            "clarification_list" in merged and "clarifications" not in merged) else "clarifications"
        merged[target] = items
        return ""

    name, ident, field = _split_key(key)
    if name == "steps":
        index = _int_or_none(ident)
        steps = merged.get("steps")
        if not isinstance(steps, list) or index is None or index < 0 or index >= len(steps):
            return "步骤不存在,无法回填"
        step = steps[index]
        if not isinstance(step, dict):
            return "步骤不是对象,无法回填"
        step[field] = text
        return ""
    if name == "oracles":
        index = _find_oracle_index(merged, ident)
        if index is None:
            return "oracle 不存在,无法回填"
        oracle = merged["oracles"][index]
        if field == "expected":
            oracle["expected"] = _coerce_like(oracle.get("expected"), text)
        else:
            oracle[field] = text
        return ""
    if name == "open_questions":
        index = _int_or_none(ident)
        questions = merged.get("open_questions")
        if not isinstance(questions, list) or index is None or index < 0 \
                or index >= len(questions):
            return "待确认问题不存在,无法回填"
        question = questions[index]
        if isinstance(question, dict):
            text_key = next((k for k in ("text", "question", "message") if k in question),
                            "text")
            question[text_key] = text
        else:
            questions[index] = text
        return ""
    if name == "issues":
        index = _int_or_none(ident)
        issues = merged.get("issues")
        if not isinstance(issues, list) or index is None or index < 0 or index >= len(issues):
            return "问题条目不存在,无法回填"
        issue = issues[index]
        if isinstance(issue, dict):
            issue[field] = text
        elif field == "message":
            issues[index] = text
        else:
            issues[index] = {"code": text, "message": _text(issue).strip()}
        return ""
    return f"未知字段: {key}"


# ── 单用例三方合并 ────────────────────────────────────────────────────

def _merge_case(case: dict, o: dict[str, str], e: dict[str, str],
                m: dict[str, str]) -> tuple[dict, list[dict], list[dict]]:
    case_id = _text(case.get("case_id")).strip()
    merged = copy.deepcopy(case)
    changes: list[dict] = []
    conflicts: list[dict] = []

    # 1) 识别整条删除:基线里某条目的全部字段在人工表里都不存在
    prefixes_in_e: list[str] = []
    for key in e:
        prefix = _prefix_of(key)
        if prefix and prefix not in prefixes_in_e:
            prefixes_in_e.append(prefix)

    list_deletions: dict[str, list[int]] = {"steps": [], "open_questions": [], "issues": []}
    oracle_deletions: list[str] = []
    handled_prefixes: set[str] = set()
    for prefix in prefixes_in_e:
        e_keys = [k for k in e if _prefix_of(k) == prefix]
        if any(k in m for k in e_keys):
            continue
        handled_prefixes.add(prefix)
        drifted = any(o.get(k, "") != e.get(k, "") for k in e_keys)
        if drifted:
            conflicts.append({
                "case_id": case_id, "field": prefix,
                "base": _prefix_summary(e, prefix),
                "original": _prefix_summary(o, prefix),
                "modified": "",
                "reason": "人工删除了该条目,但导出后原用例已变更,保留原用例",
            })
            continue
        changes.append({
            "case_id": case_id, "field": prefix,
            "base": _prefix_summary(e, prefix),
            "original": _prefix_summary(o, prefix),
            "merged": "",
        })
        name, ident, _field = _split_key(prefix)
        if name == "oracles":
            oracle_deletions.append(ident)
        elif name in list_deletions:
            index = _int_or_none(ident)
            if index is not None and index >= 0:
                list_deletions[name].append(index)

    # 2) 逐字段三方比较
    keys_in_order: list[str] = list(o.keys())
    for source in (e, m):
        for key in source:
            if key not in keys_in_order:
                keys_in_order.append(key)

    new_prefixes: list[str] = []
    for key in keys_in_order:
        prefix = _prefix_of(key)
        if prefix and prefix in handled_prefixes:
            continue
        in_o, in_e, in_m = key in o, key in e, key in m
        if in_m and not in_o and not in_e:
            if prefix not in new_prefixes:
                new_prefixes.append(prefix)
            continue
        ov, ev, mv = o.get(key, ""), e.get(key, ""), m.get(key, "")
        if mv == ev or ov == mv:
            continue  # 人工没改 / 双方一致 → 保留原用例
        if ov != ev:
            conflicts.append({
                "case_id": case_id, "field": key,
                "base": ev, "original": ov, "modified": mv,
                "reason": "导出后原用例与人工修改都改了这个字段且值不同,保留原用例",
            })
            continue
        error = _apply_field(merged, key, mv)
        if error:
            conflicts.append({
                "case_id": case_id, "field": key,
                "base": ev, "original": ov, "modified": mv, "reason": error,
            })
            continue
        changes.append({
            "case_id": case_id, "field": key,
            "base": ev, "original": ov, "merged": mv,
        })

    # 3) 应用删除(先删再追加;列表按下标倒序删除,oracle 按 key 查找)
    for name in ("steps", "open_questions", "issues"):
        indexes = sorted(set(list_deletions[name]), reverse=True)
        items = merged.get(name)
        if not isinstance(items, list):
            continue
        for index in indexes:
            if 0 <= index < len(items):
                del items[index]
    for ident in oracle_deletions:
        index = _find_oracle_index(merged, ident)
        if index is not None:
            del merged["oracles"][index]

    # 4) 追加人工新增的条目(按序号升序,确定顺序)
    for prefix in sorted(new_prefixes, key=_prefix_sort_key):
        name, ident, _field = _split_key(prefix)
        if name == "steps":
            index = _int_or_none(ident) or 0
            step = {"action": m.get(f"steps[{index}].action", "").strip()}
            for field in _STEP_FIELDS[1:]:
                value = m.get(f"steps[{index}].{field}", "").strip()
                if value:
                    step[field] = value
            steps = merged.get("steps")
            if not isinstance(steps, list):
                steps = []
                merged["steps"] = steps
            steps.append(step)
        elif name == "oracles":
            oracle = {"id": ident if not ident.startswith("#") else _next_oracle_id(merged)}
            for field in _ORACLE_FIELDS:
                value = m.get(f"oracles[{ident}].{field}", "").strip()
                if not value:
                    continue
                oracle[field] = _coerce_like(None, value) if field == "expected" else value
            oracles = merged.get("oracles")
            if not isinstance(oracles, list):
                oracles = []
                merged["oracles"] = oracles
            oracles.append(oracle)
        elif name == "open_questions":
            questions = merged.get("open_questions")
            if not isinstance(questions, list):
                questions = []
                merged["open_questions"] = questions
            questions.append(m.get(prefix, "").strip())
        elif name == "issues":
            index = _int_or_none(ident) or 0
            issue = {}
            code = m.get(f"issues[{index}].code", "").strip()
            message = m.get(f"issues[{index}].message", "").strip()
            if code:
                issue["code"] = code
            if message:
                issue["message"] = message
            issues = merged.get("issues")
            if not isinstance(issues, list):
                issues = []
                merged["issues"] = issues
            issues.append(issue)
        else:
            continue
        changes.append({
            "case_id": case_id, "field": prefix,
            "base": "", "original": "",
            "merged": _prefix_summary(m, prefix),
        })

    return merged, changes, conflicts


# ── 对外入口 ──────────────────────────────────────────────────────────

def three_way_merge(original_cases: list[dict], *, exported_rows: list[dict] | None = None,
                    modified_rows: list[dict] | None = None) -> dict:
    """原用例 / 导出文件 / 人工修改后 三方语义合并。

    exported_rows 省略时以原用例当前状态为基线(即假设导出后原用例未变)。
    """
    originals = [case for case in (original_cases or []) if isinstance(case, dict)]
    if exported_rows is None:
        exported_rows = [row for case in originals for row in flatten_case(case)]
    exported_flat = rows_semantic_flat(exported_rows)
    modified_flat = rows_semantic_flat(modified_rows or [])

    modified_row_counts: dict[str, int] = {}
    for row in modified_rows or []:
        if isinstance(row, dict):
            cid = _text(row.get("case_id")).strip()
            if cid:
                modified_row_counts[cid] = modified_row_counts.get(cid, 0) + 1

    results: list[dict] = []
    merged_ids: list[str] = []
    unchanged_ids: list[str] = []
    changes: list[dict] = []
    conflicts: list[dict] = []
    review: list[dict] = []
    reapproval_required: list[dict] = []
    seen: set[str] = set()

    for case in originals:
        case_id = _text(case.get("case_id")).strip()
        if not case_id or case_id in seen:
            results.append(copy.deepcopy(case))
            continue
        seen.add(case_id)
        o = case_semantic_flat(case)
        e = exported_flat.get(case_id, {})
        m = modified_flat.get(case_id, {})
        merged_case, case_changes, case_conflicts = _merge_case(case, o, e, m)
        changes.extend(case_changes)
        conflicts.extend(case_conflicts)
        for conflict in case_conflicts:
            review.append({
                "type": "conflict",
                "case_id": case_id,
                "field": conflict["field"],
                "reason": conflict["reason"],
            })
        if case_changes:
            approval = merged_case.get("approval")
            if isinstance(approval, dict) and _needs_reapproval(approval):
                old_hash = _text(approval.get("content_hash")).strip()
                previous_status = _text(approval.get("status")).strip()
                new_hash = _safe_hash(merged_case)
                merged_case["approval"] = {
                    **approval,
                    "status": "needs_reapproval",
                    "previous_status": previous_status,
                    "content_hash": old_hash,
                    "current_hash": new_hash,
                    "stale": True,
                }
                reapproval_required.append({
                    "case_id": case_id,
                    "previous_status": previous_status,
                    "previous_hash": old_hash,
                    "new_hash": new_hash,
                })
                review.append({
                    "type": "reapproval",
                    "case_id": case_id,
                    "previous_status": previous_status,
                    "previous_hash": old_hash,
                    "new_hash": new_hash,
                    "note": "用例内容已变更,需重新人工复核(approval.status=needs_reapproval)",
                })
            merged_ids.append(case_id)
        else:
            unchanged_ids.append(case_id)
        results.append(merged_case)

    unknown_cases = [cid for cid in modified_flat if cid not in seen]
    for cid in unknown_cases:
        review.append({
            "type": "unknown_case",
            "case_id": cid,
            "rows": modified_row_counts.get(cid, 0),
            "note": "人工修改表里的用例不在原用例集中,未合并",
        })

    return {
        "schema_version": MERGE_SCHEMA_VERSION,
        "cases": results,
        "merged": merged_ids,
        "unchanged": unchanged_ids,
        "changes": changes,
        "conflicts": conflicts,
        "review": review,
        "reapproval_required": reapproval_required,
        "unknown_cases": unknown_cases,
    }
