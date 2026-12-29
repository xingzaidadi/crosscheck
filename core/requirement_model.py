"""Phase 1 一.3 requirement_model:多源材料 → 带溯源的结构化条目模型。

零业务、确定性:
  * 输入:PRD(Markdown / 纯文本 / Word .docx / Excel .xlsx)、OpenAPI(标准 spec 或
    契约列表)、DB schema(表 → 列 / 枚举 / 状态字段);
  * 抽取六类条目:rule / entity / action / state_machine / field_constraint /
    permission,每条带 source_quote + span(start/end/line/exact) + confidence +
    status + hash(内容寻址,便于幂等与去重);
  * locate_quote / verify_item_quote:精确子串优先,空白归一化回退;
  * to_intake / from_intake:与既有 requirement_intake(coverage_report /
    draft_cases)兼容互换;
  * coverage_traceability / coverage_gate / remediation_tasks:每条条目至少映射
    1 用例 + 1 Oracle + 1 证据的覆盖闭环,缺口生成 remediation task(plan 形态
    与 core.remediation_generator 一致,复用其 writer),覆盖统计可接编译门禁。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from core import requirement_intake as _intake

SCHEMA_VERSION = 1
ITEM_KINDS = ("rule", "entity", "action", "state_machine", "field_constraint", "permission")
ITEM_STATUSES = ("draft", "ready", "needs_input", "rejected")
SOURCE_TYPES = ("prd", "openapi", "db_schema")
FORMATS = ("markdown", "text", "docx", "xlsx", "json")

_WS = re.compile(r"\s+")
_HASH_FIELDS = ("kind", "text", "source_quote", "entities", "rules", "constraints",
                "module", "priority")
_STATE_LINE = re.compile(r"^(?P<label>[^：:\n]{0,20}状态)\s*[：:]\s*(?P<values>.+)$")
_STATE_TRANSITION = re.compile(
    r"状态\s*(?:变更为|变为|流转为|更改为|->|→)\s*(?P<to>[一-鿿A-Za-z0-9_]+)")
_CLICK_ACTION = re.compile(
    r"点击\s*(?P<name>[^\s，,。；;：:「」]{1,10}?(?:按钮|链接|图标|菜单|页签|入口))")
_CLICK_FALLBACK = re.compile(
    r"点击\s*(?P<name>[^\s，,。；;：:「」]{1,12}?)(?=后|时|，|,|。|；|;|\s|$)")
_REQUIRED_HINT = re.compile(r"必填|必输|不能为空|不允许为空|不得为空")
_MAX_LEN_HINT = re.compile(r"(?:最大(?:长度)?|长度(?:不超过|最大)|不超过)\s*[：:]?\s*(\d+)")
_MIN_LEN_HINT = re.compile(r"(?:最小(?:长度)?|长度(?:不少于|至少))\s*[：:]?\s*(\d+)")
_MIN_HINT = re.compile(r"(?:>=|≥|大于等于|不小于)\s*(-?\d+(?:\.\d+)?)")
_MAX_HINT = re.compile(r"(?:<=|≤|小于等于|不大于)\s*(-?\d+(?:\.\d+)?)")
_ENUM_HINT = re.compile(r"(?:枚举值?|仅可选择|可选值|取值范围)\s*[：:]?\s*(.+)")
_DEFAULT_HINT = re.compile(r"默认(?:值)?\s*(?:为|是|[：:])?\s*([^\s，,。；;]+)")
_UNIQUE_HINT = re.compile(r"唯一|不可重复")
_DATE_MIN_TODAY = re.compile(r"(?:>=|≥|大于等于|不早于|不小于)\s*(?:当前日期|今天)")
_FIELD_PREFIX = re.compile(
    r"^(?P<field>[一-鿿A-Za-z][一-鿿A-Za-z0-9_]{0,19}?)"
    r"(?=\s*(?:必填|必输|不能为空|不允许为空|唯一|不可重复|>=|<=|≥|≤|大于等于|小于等于|"
    r"不小于|不大于|最大|最小|枚举|仅可选择))")
_FIELD_EXPLICIT = re.compile(r"字段[：:]\s*([^\s，,。；;]{1,24})")
# 字段名候选里出现约束词/动词的一律拒绝(如「仅可选择」「需要按单据流程配置中的」)。
_FIELD_REJECT = re.compile(
    r"必填|必输|必选|默认|枚举|选择|仅可|最大|最小|大于|小于|等于|不能|不得|不可|为空|唯一|重复|"
    r"需要|支持|可以|点击")
_FIELD_LABEL_PUNCT = re.compile(r"[，,。；;：:、（）()【】「」/\s]")
_FIELD_TYPE_TOKENS = {"文本框", "下拉框", "日期框", "日期时间框", "数字框", "查询框", "选择框",
                      "勾选框", "单选", "多选", "开关", "文本域", "多行文本", "上传"}
_FIELD_LABEL_MAX_LEN = 10
_FIELD_CONTEXT_WINDOW = 6
_QUOTED = re.compile(r"「([^」]{1,40})」")
_PERMISSION_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\d+(?:\.\d+)*[\.、)]?\s*)?[^\n]{0,20}权限(?:说明|矩阵|清单|规则)?\s*$")
_PERMISSION_LINE = re.compile(
    r"^(?P<who>[^，,。；;：:]{1,30}?)(?P<verb>可以|不可|不能|无法|仅可|允许|禁止|不得|可)"
    r"(?P<what>.+)$")
_ALLOW_VERBS = {"可以", "可", "仅可", "允许"}
_HEADING_OR_NUMBER = re.compile(r"^\s*(?:#{1,6}\s+|\d+(?:\.\d+)*[\.、)]\s*)\S")
_ROLE_SPLIT = re.compile(r"[和与及、,，/]")

# 非业务模板段:顶级标题命中任一词时整段跳过(修订记录/评审记录/参考文献/目录/
# 填写说明/问题及澄清等),避免模板提示文字被抽成条目。
SKIP_SECTION_HINTS = (
    "修订记录", "变更记录", "修改记录", "版本记录",
    "评审记录", "参考文献", "引用文档", "目录",
    "填写说明", "问题及澄清",
)
# 占位/提示文案:模板占位行不参与任何抽取。
_PLACEHOLDER = re.compile(
    r"点击图片可?查看完整电子表格|点击查看(?:大图|原图|完整电子表格|完整)"
    r"|该类型的内容暂不支持下载|^请填写[^，,。；;]{0,30}$|^填写说明[：:]?$")
# 点击回退名的截断词:命中即截断(如「转办增加弹窗」→「转办」),
# 剩余不足 2 字视为无控件名(如「后增加弹窗」→「」)。
_CLICK_STOP = re.compile(
    r"后|时|前|增加|弹出|弹窗|提示|显示|展示|跳转|进入|查看|大图|原图|完整|"
    r"电子表格|图片|存储|需要|选中|勾选")
_TOP_HEADING_MD = re.compile(r"^(?P<hashes>#{1,2})\s+(?P<title>\S.*)$")
_TOP_HEADING_CN = re.compile(r"^(?P<title>[一二三四五六七八九十]+[、.．]\s*\S.*)$")
_SUB_HEADING = re.compile(
    r"^(?:#{3,6}\s+(?P<md>\S.*)|\d+(?:\.\d+)*[.、]?\s+(?P<num>\S.*))$")

_TYPE_MAP = {
    "string": "string", "str": "string", "char": "string", "varchar": "string",
    "text": "string", "longtext": "string", "clob": "string",
    "integer": "integer", "int": "integer", "long": "integer", "bigint": "integer",
    "smallint": "integer", "tinyint": "integer", "short": "integer",
    "number": "number", "decimal": "number", "numeric": "number", "float": "number",
    "double": "number", "bigdecimal": "number",
    "boolean": "boolean", "bool": "boolean",
    "date": "date", "datetime": "date", "timestamp": "date", "localdate": "date",
    "localdatetime": "date",
}


# ── 基础工具 ──────────────────────────────────────────────────────────
def normalize_ws(text: Any) -> str:
    """空白归一化:连续空白压成一个空格并去首尾。"""
    return _WS.sub(" ", str(text or "")).strip()


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    out: list[str] = []
    index: list[int] = []
    pos, length = 0, len(text)
    while pos < length:
        ch = text[pos]
        if ch.isspace():
            end = pos
            while end < length and text[end].isspace():
                end += 1
            out.append(" ")
            index.append(pos)
            pos = end
        else:
            out.append(ch)
            index.append(pos)
            pos += 1
    return "".join(out), index


def locate_quote(source_text: Any, quote: Any, *, line: int | None = None) -> dict[str, Any] | None:
    """定位引用在原文中的 span:{start, end, line, exact};找不到返回 None。

    优先精确子串(指定 line 时优先该行),失败再用空白归一化回退(exact=False)。
    """
    text = str(source_text or "")
    raw_quote = str(quote or "")
    stripped = raw_quote.strip()
    if not stripped or not text:
        return None
    if line and isinstance(line, int) and line >= 1:
        lines = text.splitlines(keepends=True)
        if line <= len(lines):
            offset = sum(len(item) for item in lines[:line - 1])
            line_text = lines[line - 1]
            idx = line_text.find(stripped)
            span_len = len(stripped)
            if idx < 0 and raw_quote in line_text:
                idx = line_text.find(raw_quote)
                span_len = len(raw_quote)
            if idx >= 0:
                start = offset + idx
                return {"start": start, "end": start + span_len, "line": line, "exact": True}
    idx = text.find(raw_quote)
    span_len = len(raw_quote)
    if idx < 0:
        idx = text.find(stripped)
        span_len = len(stripped)
    if idx >= 0:
        return {"start": idx, "end": idx + span_len,
                "line": text.count("\n", 0, idx) + 1, "exact": True}
    normalized, index = _normalize_with_map(text)
    needle = normalize_ws(raw_quote)
    pos = normalized.find(needle) if needle else -1
    if pos >= 0:
        start = index[pos]
        end = index[pos + len(needle) - 1] + 1
        return {"start": start, "end": end,
                "line": text.count("\n", 0, start) + 1, "exact": False}
    return None


def item_hash(item: dict[str, Any]) -> str:
    """条目内容哈希(不含 id/span/hash 本身,用于去重与幂等)。"""
    payload = {key: item.get(key) for key in _HASH_FIELDS}
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _build_item(item_id: str, *, kind: str, text: str, source_quote: str,
                span: dict[str, Any], confidence: float, status: str,
                module: str = "", role: str = "", priority: str = "P2",
                entities: list[str] | None = None, rules: list[str] | None = None,
                constraints: list[dict[str, Any]] | None = None,
                source_type: str = "prd",
                acceptance_criteria: list[str] | None = None,
                data_preconditions: list[str] | None = None,
                page_facts: list[str] | None = None,
                provenance: dict[str, Any] | None = None,
                section: str = "") -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": item_id,
        "req_id": item_id,
        "kind": kind,
        "text": text,
        "source_quote": source_quote,
        "span": dict(span),
        "confidence": round(float(confidence), 4),
        "status": status,
        "entities": [str(e) for e in (entities or []) if str(e).strip()],
        "rules": [str(r) for r in (rules or []) if str(r).strip()],
        "constraints": [dict(c) for c in (constraints or []) if isinstance(c, dict)],
        "module": str(module or ""),
        "role": str(role or ""),
        "priority": str(priority or "P2"),
        "source_type": source_type,
        "acceptance_criteria": list(acceptance_criteria or []),
        "data_preconditions": list(data_preconditions or []),
        "page_facts": list(page_facts or []),
        "section": str(section or ""),
    }
    if provenance:
        item["provenance"] = dict(provenance)
    item["hash"] = item_hash(item)
    return item


def validate_item(item: Any) -> list[str]:
    """校验 RequirementItem;返回错误列表(空 = 合法)。"""
    if not isinstance(item, dict):
        return ["item must be an object"]
    errors: list[str] = []
    for key in ("id", "kind", "text", "source_quote", "span", "confidence", "status", "hash"):
        if key not in item or item.get(key) in (None, ""):
            errors.append(f"missing {key}")
    if item.get("kind") not in ITEM_KINDS:
        errors.append(f"unsupported kind: {item.get('kind')!r}")
    if item.get("status") not in ITEM_STATUSES:
        errors.append(f"unsupported status: {item.get('status')!r}")
    confidence = item.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) \
            or not 0.0 <= float(confidence) <= 1.0:
        errors.append("confidence must be a number within [0, 1]")
    span = item.get("span")
    if not isinstance(span, dict) or not all(
            key in span and isinstance(span.get(key), int) and not isinstance(span.get(key), bool)
            for key in ("start", "end", "line")):
        errors.append("span must be an object with integer start/end/line")
    elif span["start"] < 0 or span["end"] < span["start"] or span["line"] < 1:
        errors.append("span start/end/line out of range")
    if item.get("source_quote") is not None and not str(item.get("source_quote") or "").strip():
        errors.append("source_quote must not be empty")
    if "hash" in item and item.get("hash") != item_hash(item):
        errors.append("hash mismatch")
    return errors


def verify_item_quote(item: dict[str, Any], source_text: Any) -> bool:
    """校验条目 source_quote 是否是 source_text 的子串(空白归一化后)。"""
    if not isinstance(item, dict):
        return False
    line = None
    span = item.get("span")
    if isinstance(span, dict) and isinstance(span.get("line"), int):
        line = span.get("line")
    return locate_quote(source_text, item.get("source_quote"), line=line) is not None


# ── PRD 抽取 ──────────────────────────────────────────────────────────
def _number(raw: str) -> int | float:
    value = float(raw)
    return int(value) if value.is_integer() else value


def _is_field_label(text: str) -> bool:
    """docx 表格拍平后, 独占一行且前后留白的短标签才可能是字段名。"""
    value = text.strip()
    if not 2 <= len(value) <= _FIELD_LABEL_MAX_LEN:
        return False
    if value in ("Y", "N", "y", "n") or value in _FIELD_TYPE_TOKENS or value.endswith(("框", "开关")):
        return False
    if _FIELD_REJECT.search(value) or _FIELD_LABEL_PUNCT.search(value):
        return False
    if re.match(r"^[\d\-.．]+$", value) or value.startswith(("•", "-", "*", "#")):
        return False
    return True


def _field_name_from_context(lines: list[str], lineno: int) -> str:
    """表格行被拍平成逐行文本时, 约束行上方最近的前有空行的短标签行即字段名。"""
    index = lineno - 2
    for _ in range(_FIELD_CONTEXT_WINDOW):
        if index < 0:
            break
        value = lines[index].strip()
        if value and (index == 0 or not lines[index - 1].strip()) and _is_field_label(value):
            return value
        index -= 1
    return ""


def _trim_unbalanced_parens(value: str) -> str:
    """docx 表格拍平会截断左括号, 尾部的残右括号要摘掉。"""
    out = value.strip()
    while out and out[-1] in "）)" and (out.count("）") + out.count(")")) > (out.count("（") + out.count("(")):
        out = out[:-1].rstrip()
    return out


def _extract_constraints(text: str, field_hint: str = "") -> list[dict[str, Any]]:
    """从一行文本抽字段约束(必填/长度/数值范围/枚举/默认/唯一/日期)。"""
    match = _FIELD_PREFIX.match(text)
    field = match.group("field") if match else ""
    if field and _FIELD_REJECT.search(field):
        field = ""
    if not field:
        explicit = _FIELD_EXPLICIT.search(text)
        field = explicit.group(1) if explicit else ""
    constraint: dict[str, Any] = {"field": field}
    if _REQUIRED_HINT.search(text):
        constraint["required"] = True
    found = _MAX_LEN_HINT.search(text)
    if found:
        constraint["max_length"] = int(found.group(1))
        constraint.setdefault("type", "string")
    found = _MIN_LEN_HINT.search(text)
    if found:
        constraint["min_length"] = int(found.group(1))
        constraint.setdefault("type", "string")
    found = _MIN_HINT.search(text)
    if found:
        constraint["min"] = _number(found.group(1))
        constraint.setdefault("type", "number")
    found = _MAX_HINT.search(text)
    if found:
        constraint["max"] = _number(found.group(1))
        constraint.setdefault("type", "number")
    date_floor = bool(_DATE_MIN_TODAY.search(text))
    if date_floor:
        constraint["type"] = "date"
        constraint["min"] = "today"
    found = _ENUM_HINT.search(text)
    if found and not date_floor:
        rest = found.group(1).strip().lstrip("：:，,。；; ").strip()
        rest = _trim_unbalanced_parens(re.split(r"[。；;]", rest)[0].strip()) if rest else ""
        if rest:
            parts = [part.strip() for part in re.split(r"[、,，/|]", rest) if part.strip()]
            if len(parts) >= 2:
                constraint["type"] = "enum"
                constraint["values"] = parts
            else:
                constraint["restricted"] = rest
    found = _DEFAULT_HINT.search(text)
    if found:
        constraint["default"] = _trim_unbalanced_parens(found.group(1))
    if _UNIQUE_HINT.search(text):
        constraint["unique"] = True
    if len(constraint) <= 1:
        return []
    if not constraint.get("field") and field_hint:
        constraint["field"] = field_hint
    return [constraint]


def _extract_states(text: str) -> list[dict[str, Any]]:
    match = _STATE_LINE.match(text)
    if not match:
        return []
    values = [part.strip() for part in re.split(r"[，,、/;；]", match.group("values"))
              if part.strip()]
    if len(values) < 2:
        return []
    return [{"type": "states", "values": values, "label": match.group("label").strip()}]


def _extract_transitions(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for match in _STATE_TRANSITION.finditer(text):
        prefix = text[:match.start()]
        tail = re.search(r"([一-鿿A-Za-z0-9_]{1,12})$", prefix)
        out.append({"type": "transition",
                    "from": tail.group(1) if tail else "",
                    "to": match.group("to").strip()})
    return out


def _extract_click(text: str) -> str:
    """抽取点击动作控件名:优先「按钮/链接/图标/菜单/页签/入口」类控件名;
    回退分支排除占位文案,按 _CLICK_STOP 截断,截断后不足 2 字视为无控件名。"""
    if _is_placeholder(text):
        return ""
    match = _CLICK_ACTION.search(text)
    if match:
        return match.group("name").strip()
    for match in _CLICK_FALLBACK.finditer(text):
        name = match.group("name").strip()
        stop = _CLICK_STOP.search(name)
        if stop:
            name = name[:stop.start()].strip()
        if 2 <= len(name) <= 8:
            return name
    return ""


def _is_placeholder(text: Any) -> bool:
    """判断一行/一段文字是否属于模板占位或填写提示。"""
    return bool(_PLACEHOLDER.search(str(text or "").strip()))


def _section_map(lines: list[str]) -> tuple[list[str], list[bool]]:
    """逐行计算 (section, excluded)。

    section 为「顶级标题 / 子标题」路径(无子标题时仅顶级标题);excluded 表示该行
    位于 SKIP_SECTION_HINTS 命中的顶级章节内(整段不参与抽取)。
    顶级标题 = Markdown `#`/`##` 或中文序号「一、…」;子标题 = `###` 及更深,
    或「1. / 5.2 / 5.2.2 + 空格」编号行(无空格不视为标题)。
    """
    sections: list[str] = []
    excluded: list[bool] = []
    top = ""
    sub = ""
    skip = False
    for raw in lines:
        stripped = raw.strip()
        top_match = None
        if stripped:
            top_match = _TOP_HEADING_MD.match(stripped) or _TOP_HEADING_CN.match(stripped)
        if top_match:
            title = (top_match.groupdict().get("title") or "").strip()
            top, sub = title, ""
            skip = any(hint in title for hint in SKIP_SECTION_HINTS)
        elif stripped:
            sub_match = _SUB_HEADING.match(stripped)
            if sub_match:
                sub = (sub_match.group("md") or sub_match.group("num") or "").strip()
        if top and sub:
            sections.append(f"{top} / {sub}")
        else:
            sections.append(top or sub)
        excluded.append(skip)
    return sections, excluded


def _permission_lines(lines: list[str]) -> list[tuple[int, str]]:
    """扫描权限小节,返回 (行号, 原始行)。"""
    out: list[tuple[int, str]] = []
    in_section = False
    for lineno, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if _PERMISSION_HEADING.match(stripped) and "权限" in stripped:
            in_section = True
            continue
        if not in_section:
            continue
        if not stripped:
            continue
        if _HEADING_OR_NUMBER.match(stripped):
            in_section = False
            continue
        out.append((lineno, raw))
    return out


def _names_in(text: str, page_facts: list[str]) -> list[str]:
    names: list[str] = []
    for fact in page_facts or []:
        found = re.match(r"页面[：:]\s*「?([^」\s]+)」?", str(fact))
        if found and found.group(1) not in names:
            names.append(found.group(1))
    for name in _QUOTED.findall(text):
        name = name.strip()
        if name and name not in names:
            names.append(name)
    return names


def _next_id_number(items: list[dict[str, Any]]) -> int:
    numbers = []
    for item in items:
        match = re.match(r"REQ-(\d+)$", str(item.get("id") or ""))
        if match:
            numbers.append(int(match.group(1)))
    return max(numbers, default=0) + 1


def _model(items: list[dict[str, Any]], *, source_type: str, fmt: str, module: str,
           source_text: str, open_questions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    counts = {kind: sum(1 for item in items if item["kind"] == kind) for kind in ITEM_KINDS}
    return {
        "schema_version": SCHEMA_VERSION,
        "source_type": source_type,
        "format": fmt,
        "module": module,
        "source_text": source_text,
        "total": len(items),
        "items": items,
        "counts": counts,
        "open_questions": list(open_questions or []),
        "needs_input": [item["id"] for item in items
                        if item["status"] not in ("ready", "rejected")],
    }


def reject_item(model: Any, item_id: str, *, reason: str = "", by: str = "",
                rejected_at: str | None = None) -> dict[str, Any]:
    """把非业务/无效条目标记为 rejected(终态)并同步 needs_input。

    标记后条目带 status="rejected" 与 rejection{reason,by,ts};hash 不变(只覆盖内容
    字段);plan_cases 跳过、coverage_traceability 不计入、detect_ambiguities 不再产出疑问。
    """
    raw_items = model.get("items") if isinstance(model, dict) else model
    items = [item for item in (raw_items or []) if isinstance(item, dict)]
    target = next((item for item in items
                   if str(item.get("id") or "") == str(item_id)), None)
    if target is None:
        raise KeyError(item_id)
    target["status"] = "rejected"
    target["rejection"] = {
        "reason": str(reason or ""),
        "by": str(by or ""),
        "ts": str(rejected_at or time.strftime("%Y-%m-%dT%H:%M:%S")),
    }
    if isinstance(model, dict):
        model["needs_input"] = [item.get("id") for item in items
                                if item.get("status") not in ("ready", "rejected")]
    return target


def extract_from_prd(prd_text: Any, *, module: str = "", source_type: str = "prd",
                     fmt: str = "text") -> dict[str, Any]:
    """从 PRD 文本抽取六类条目(规则复用 requirement_intake 的 4 类句式)。

    章节/模板段感知:按顶级标题(「一、」或 Markdown #/##)与编号子标题跟踪 section,
    SKIP_SECTION_HINTS 命中的模板段(修订记录/评审记录/参考文献/目录/填写说明/
    问题及澄清等)与占位提示行(_PLACEHOLDER)整段跳过;条目带 section 与原文行号溯源。
    """
    raw = str(prd_text or "")
    lines = raw.splitlines()
    sections, excluded = _section_map(lines)
    placeholder = [_is_placeholder(line) for line in lines]

    def _skipped(lineno: int) -> bool:
        index = lineno - 1
        if index < 0 or index >= len(lines):
            return False
        return excluded[index] or placeholder[index]

    def _section(lineno: int) -> str:
        index = lineno - 1
        return sections[index] if 0 <= index < len(sections) else ""

    intake = _intake.extract_requirements(raw, source=source_type, module=module)
    items: list[dict[str, Any]] = []
    for rule in intake["items"]:
        line_no = rule.get("source_line")
        if isinstance(line_no, int) and _skipped(line_no):
            continue
        if _is_placeholder(rule.get("source_quote")):
            continue
        span = locate_quote(raw, rule["source_quote"], line=line_no)
        if span is None:
            continue
        items.append(_build_item(
            rule["req_id"], kind="rule", text=rule["text"],
            source_quote=rule["source_quote"], span=span,
            confidence=0.9 if rule["status"] == "ready" else 0.6,
            status="ready" if rule["status"] == "ready" else "needs_input",
            module=module or rule.get("module", ""), role=rule.get("role", ""),
            priority=rule.get("priority", "P2"),
            entities=_names_in(rule["text"], rule.get("page_facts") or []),
            rules=[rule["rule"]],
            constraints=_extract_constraints(rule["text"]),
            source_type=source_type,
            acceptance_criteria=rule.get("acceptance_criteria"),
            data_preconditions=rule.get("data_preconditions"),
            page_facts=rule.get("page_facts"),
            section=_section(line_no) if isinstance(line_no, int) else "",
        ))
    seen = {(item["kind"], normalize_ws(item["text"])) for item in items}
    next_no = _next_id_number(items)

    def _add(kind: str, text: str, quote: str, line_no: int, **kwargs: Any) -> dict[str, Any] | None:
        nonlocal next_no
        key = (kind, normalize_ws(text))
        if key in seen:
            return None
        span = locate_quote(raw, quote, line=line_no)
        if span is None:
            return None
        seen.add(key)
        item = _build_item(f"REQ-{next_no:03d}", kind=kind, text=text,
                           source_quote=quote, span=span, module=module,
                           source_type=source_type, section=_section(line_no), **kwargs)
        next_no += 1
        items.append(item)
        return item

    for lineno, raw_line in enumerate(lines, 1):
        if _skipped(lineno):
            continue
        quote = raw_line.strip()
        if not quote:
            continue
        text = _intake._strip_list_prefix(raw_line)
        if not text:
            continue
        for constraint in _extract_states(text):
            _add("state_machine", text, quote, lineno, confidence=0.9, status="ready",
                 rules=["state_machine"], constraints=[constraint], priority="P1")
        for constraint in _extract_transitions(text):
            _add("state_machine", text, quote, lineno, confidence=0.85, status="ready",
                 rules=["state_machine"], constraints=[constraint], priority="P1")
        constraints = _extract_constraints(text, field_hint=_field_name_from_context(lines, lineno))
        if constraints:
            field = constraints[0].get("field") or ""
            _add("field_constraint", text, quote, lineno, confidence=0.9, status="ready",
                 rules=["field_constraint"], constraints=constraints,
                 entities=[field] if field else [],
                 priority="P0" if constraints[0].get("required") else "P1")
        click = _extract_click(text)
        if click:
            _add("action", f"动作：点击{click}", quote, lineno, confidence=0.8,
                 status="ready", rules=["action"], entities=[click], priority="P2")
    for lineno, raw_line in _permission_lines(lines):
        if _skipped(lineno):
            continue
        quote = raw_line.strip()
        text = _intake._strip_list_prefix(raw_line)
        match = _PERMISSION_LINE.match(text)
        if not match or not quote:
            continue
        roles = [part.strip() for part in _ROLE_SPLIT.split(match.group("who")) if part.strip()]
        if not roles:
            continue
        verb = match.group("verb")
        constraint = {"type": "permission", "roles": roles,
                      "action": match.group("what").strip(), "effect": verb,
                      "allowed": verb in _ALLOW_VERBS}
        _add("permission", text, quote, lineno, confidence=0.85, status="ready",
             rules=["permission"], constraints=[constraint], priority="P0",
             role=roles[0] if len(roles) == 1 else "")
    for lineno, raw_line in enumerate(lines, 1):
        if _skipped(lineno):
            continue
        quote = raw_line.strip()
        if not quote:
            continue
        names = list(dict.fromkeys(
            name.strip() for name in _QUOTED.findall(quote) if name.strip()))
        for name in names:
            if len(name) > 20:
                continue
            _add("entity", f"实体：{name}", quote, lineno, confidence=0.8,
                 status="ready", rules=["entity"], entities=[name], priority="P2")
    kept_ids = {item["id"] for item in items}
    open_questions = [question for question in intake.get("open_questions") or []
                      if not isinstance(question, dict)
                      or str(question.get("req_id") or "") in kept_ids]
    return _model(items, source_type=source_type, fmt=fmt, module=module,
                  source_text=raw, open_questions=open_questions)


# ── 结构化输入加载 ────────────────────────────────────────────────────
def _load_structured(source: Any) -> tuple[Any, str]:
    """加载 JSON/YAML(或已解析对象),返回 (数据, 规范化 JSON 文本)。"""
    if isinstance(source, (dict, list)):
        data = source
    else:
        path = Path(str(source))
        text = path.read_text(encoding="utf-8")
        suffix = path.suffix.lower()
        if suffix in (".yaml", ".yml"):
            import yaml
            data = yaml.safe_load(text)
        else:
            data = json.loads(text)
    dump = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    return data, dump


def _quote_for(dump: str, key: str) -> str | None:
    for candidate in (f'"{key}": {{', f'"{key}": [', f'"{key}": "', f'"{key}":',
                      f'"{key}"'):
        if candidate in dump:
            return candidate
    return None


def _normalize_type(raw: Any) -> tuple[str, int | None]:
    text = str(raw or "").strip().lower()
    match = re.match(r"([a-z]+)\s*(?:\((\d+)(?:\s*,\s*(\d+))?\))?", text)
    if not match:
        return "", None
    length = int(match.group(2)) if match.group(2) else None
    return _TYPE_MAP.get(match.group(1), ""), length


def _field_from_rule(name: str, raw_type: Any, *, required: bool,
                     rules: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """契约字段(name/type/required/rules)→ 字段约束;无实际约束返回 None。"""
    constraint: dict[str, Any] = {"field": name}
    type_name, length = _normalize_type(raw_type)
    if type_name:
        constraint["type"] = type_name
    if length and type_name == "string":
        constraint["max_length"] = length
    if required:
        constraint["required"] = True
    for rule in rules or []:
        if not isinstance(rule, dict):
            continue
        ann = str(rule.get("ann") or rule.get("annotation") or "").strip()
        arg = str(rule.get("arg") or rule.get("args") or "")
        if ann in ("NotBlank", "NotNull", "NotEmpty"):
            constraint["required"] = True
        elif ann == "Size":
            found = re.search(r"max\s*=\s*(\d+)", arg)
            if found:
                constraint["max_length"] = int(found.group(1))
            found = re.search(r"min\s*=\s*(\d+)", arg)
            if found:
                constraint["min_length"] = int(found.group(1))
        elif ann in ("Max", "DecimalMax"):
            found = re.search(r"(?:value\s*=\s*)?(-?\d+(?:\.\d+)?)", arg)
            if found:
                constraint["max"] = _number(found.group(1))
        elif ann in ("Min", "DecimalMin"):
            found = re.search(r"(?:value\s*=\s*)?(-?\d+(?:\.\d+)?)", arg)
            if found:
                constraint["min"] = _number(found.group(1))
        elif ann == "Pattern":
            found = re.search(r'regexp\s*=\s*"([^"]+)"', arg)
            if found:
                constraint["pattern"] = found.group(1)
    has = any(key in constraint for key in (
        "required", "max_length", "min_length", "min", "max", "values", "pattern",
        "default", "unique"))
    if not has:
        return None
    if "max_length" in constraint or "min_length" in constraint or "pattern" in constraint:
        constraint.setdefault("type", "string")
    if "min" in constraint or "max" in constraint:
        constraint.setdefault("type", "number")
    return constraint


def _constraint_from_schema(name: str, schema: Any, *, required: bool = False) -> dict[str, Any] | None:
    if not isinstance(schema, dict):
        return None
    constraint: dict[str, Any] = {"field": name}
    type_name, _ = _normalize_type(schema.get("type"))
    if type_name:
        constraint["type"] = type_name
    if required:
        constraint["required"] = True
    for source_key, target_key in (("minimum", "min"), ("maximum", "max"),
                                   ("minLength", "min_length"), ("maxLength", "max_length")):
        if schema.get(source_key) is not None:
            constraint[target_key] = _number(str(schema[source_key]))
    if schema.get("enum"):
        constraint["type"] = "enum"
        constraint["values"] = list(schema["enum"])
    if schema.get("default") is not None:
        constraint["default"] = schema["default"]
    if schema.get("pattern"):
        constraint["pattern"] = str(schema["pattern"])
    if schema.get("uniqueItems"):
        constraint["unique"] = True
    has = any(key in constraint for key in (
        "required", "max_length", "min_length", "min", "max", "values", "pattern",
        "default", "unique"))
    if not has:
        return None
    if "max_length" in constraint or "min_length" in constraint or "pattern" in constraint:
        constraint.setdefault("type", "string")
    if "min" in constraint or "max" in constraint:
        constraint.setdefault("type", "number")
    return constraint


def _resolve_schema(schema: Any, components: dict[str, Any] | None) -> Any:
    if isinstance(schema, dict) and "$ref" in schema and components:
        ref = str(schema.get("$ref") or "")
        name = ref.rsplit("/", 1)[-1]
        target = components.get(name)
        if isinstance(target, dict):
            merged = dict(target)
            merged.update({k: v for k, v in schema.items() if k != "$ref"})
            return merged
    return schema


def _schema_constraints(schema: Any, components: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    resolved = _resolve_schema(schema, components)
    if not isinstance(resolved, dict):
        return []
    out: list[dict[str, Any]] = []
    required_names = set(resolved.get("required") or [])
    for name, sub in (resolved.get("properties") or {}).items():
        sub_resolved = _resolve_schema(sub, components)
        constraint = _constraint_from_schema(str(name), sub_resolved,
                                             required=str(name) in required_names)
        if constraint:
            out.append(constraint)
        if isinstance(sub_resolved, dict) and sub_resolved.get("properties"):
            out.extend(_schema_constraints(sub_resolved, components))
    if isinstance(resolved.get("items"), dict):
        out.extend(_schema_constraints(resolved["items"], components))
    return out


def _contract_list_items(data: list[Any], dump: str, module: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        http = str(entry.get("http") or entry.get("method") or "").upper()
        path = str(entry.get("path") or "")
        if not http or not path:
            continue
        quote = _quote_for(dump, path) or f'"{path}"'
        span = locate_quote(dump, quote)
        if span is None:
            continue
        items.append(_build_item(
            f"REQ-{len(items) + 1:03d}", kind="action", text=f"{http} {path}",
            source_quote=quote, span=span, confidence=0.9, status="ready",
            module=module, priority="P1", rules=["action"],
            entities=[str(entry.get("method_name") or path)],
            constraints=[{"type": "endpoint", "http": http, "path": path,
                          "request_dto": str(entry.get("request_dto") or "")}],
            source_type="openapi"))
        for field in entry.get("fields") or []:
            if not isinstance(field, dict):
                continue
            name = str(field.get("name") or "").strip()
            if not name:
                continue
            constraint = _field_from_rule(name, field.get("type"),
                                          required=bool(field.get("required")),
                                          rules=field.get("rules") or [])
            if constraint is None:
                continue
            field_quote = _quote_for(dump, name)
            field_span = locate_quote(dump, field_quote) if field_quote else None
            if field_span is None:
                continue
            items.append(_build_item(
                f"REQ-{len(items) + 1:03d}", kind="field_constraint",
                text=f"{http} {path} 字段 {name} 约束", source_quote=field_quote,
                span=field_span, confidence=0.9, status="ready", module=module,
                priority="P0" if constraint.get("required") else "P1",
                rules=["field_constraint"], entities=[name], constraints=[constraint],
                source_type="openapi"))
    return items


def _openapi_standard_items(data: dict[str, Any], dump: str, module: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    components = (data.get("components") or {}).get("schemas") or {}
    components = components if isinstance(components, dict) else {}

    def _add_field(name: str, constraint: dict[str, Any] | None, context: str) -> None:
        if constraint is None:
            return
        field_quote = _quote_for(dump, name)
        field_span = locate_quote(dump, field_quote) if field_quote else None
        if field_span is None:
            return
        items.append(_build_item(
            f"REQ-{len(items) + 1:03d}", kind="field_constraint",
            text=f"{context} 字段 {name} 约束", source_quote=field_quote,
            span=field_span, confidence=0.9, status="ready", module=module,
            priority="P0" if constraint.get("required") else "P1",
            rules=["field_constraint"], entities=[name], constraints=[constraint],
            source_type="openapi"))

    for path, operations in (data.get("paths") or {}).items():
        if not isinstance(operations, dict):
            continue
        for method, operation in operations.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete", "head", "options"):
                continue
            if not isinstance(operation, dict):
                continue
            path_quote = _quote_for(dump, str(path))
            path_span = locate_quote(dump, path_quote) if path_quote else None
            if path_span is None:
                continue
            context = f"{method.upper()} {path}"
            items.append(_build_item(
                f"REQ-{len(items) + 1:03d}", kind="action", text=context,
                source_quote=path_quote, span=path_span, confidence=0.9, status="ready",
                module=module, priority="P1", rules=["action"],
                entities=[str(operation.get("operationId") or path)],
                constraints=[{"type": "endpoint", "http": method.upper(),
                              "path": str(path),
                              "summary": str(operation.get("summary") or "")}],
                source_type="openapi"))
            for param in operation.get("parameters") or []:
                if not isinstance(param, dict):
                    continue
                name = str(param.get("name") or "").strip()
                if not name:
                    continue
                schema = _resolve_schema(param.get("schema") or {}, components)
                constraint = _constraint_from_schema(
                    name, schema, required=bool(param.get("required")))
                _add_field(name, constraint, context)
            body = operation.get("requestBody") or {}
            content = body.get("content") if isinstance(body, dict) else None
            if isinstance(content, dict):
                for media in content.values():
                    schema = (media or {}).get("schema") if isinstance(media, dict) else None
                    for constraint in _schema_constraints(schema, components):
                        _add_field(str(constraint.get("field") or ""), constraint, context)
    for name, schema in components.items():
        schema_quote = _quote_for(dump, str(name))
        schema_span = locate_quote(dump, schema_quote) if schema_quote else None
        if schema_span is not None:
            items.append(_build_item(
                f"REQ-{len(items) + 1:03d}", kind="entity", text=f"实体：{name}",
                source_quote=schema_quote, span=schema_span, confidence=0.85,
                status="ready", module=module, priority="P2", rules=["entity"],
                entities=[str(name)], source_type="openapi"))
        for constraint in _schema_constraints(schema, components):
            _add_field(str(constraint.get("field") or ""), constraint, f"schema {name}")
    title = (data.get("info") or {}).get("title") if isinstance(data.get("info"), dict) else None
    if title:
        title_quote = _quote_for(dump, str(title))
        title_span = locate_quote(dump, title_quote) if title_quote else None
        if title_span is not None:
            items.append(_build_item(
                f"REQ-{len(items) + 1:03d}", kind="entity", text=f"实体：{title}",
                source_quote=title_quote, span=title_span, confidence=0.8,
                status="ready", module=module, priority="P2", rules=["entity"],
                entities=[str(title)], source_type="openapi"))
    return items


def extract_openapi_items(spec_or_path: Any, *, module: str = "") -> dict[str, Any]:
    """从 OpenAPI spec 或契约列表抽 action / field_constraint / entity 条目。"""
    data, dump = _load_structured(spec_or_path)
    if isinstance(data, list):
        items = _contract_list_items(data, dump, module)
    elif isinstance(data, dict) and ("paths" in data or "openapi" in data or "swagger" in data):
        items = _openapi_standard_items(data, dump, module)
    else:
        raise ValueError("unsupported openapi document shape: expected paths or contract list")
    return _model(items, source_type="openapi", fmt="json", module=module, source_text=dump)


def _db_tables(data: Any) -> list[tuple[str, dict[str, Any]]]:
    if isinstance(data, dict) and isinstance(data.get("tables"), list):
        return [(str(table.get("name") or ""), table) for table in data["tables"]
                if isinstance(table, dict) and table.get("name")]
    if isinstance(data, dict):
        return [(str(name), table) for name, table in data.items()
                if isinstance(table, dict)]
    return []


def _db_columns(table: dict[str, Any]) -> list[dict[str, Any]]:
    columns: list[dict[str, Any]] = []
    for column in table.get("columns") or []:
        if isinstance(column, str):
            columns.append({"name": column})
        elif isinstance(column, dict):
            columns.append(dict(column))
    return columns


def extract_db_schema_items(schema_or_path: Any, *, module: str = "") -> dict[str, Any]:
    """从 DB schema 抽 entity / field_constraint / state_machine 条目。"""
    data, dump = _load_structured(schema_or_path)
    items: list[dict[str, Any]] = []

    def _add(item: dict[str, Any]) -> None:
        items.append(_build_item(f"REQ-{len(items) + 1:03d}", source_type="db_schema",
                                 module=module, **item))

    tables = _db_tables(data)
    for table_name, table in tables:
        quote = _quote_for(dump, table_name)
        span = locate_quote(dump, quote) if quote else None
        if span is None:
            continue
        columns = _db_columns(table)
        _add({"kind": "entity", "text": f"表 {table_name}", "source_quote": quote,
              "span": span, "confidence": 0.95, "status": "ready", "rules": ["entity"],
              "entities": [table_name], "priority": "P2",
              "constraints": [{"type": "table", "columns": [
                  str(column.get("name") or "") for column in columns]}]})
        for column in columns:
            name = str(column.get("name") or "").strip()
            if not name:
                continue
            constraint = _db_column_constraint(table_name, column, table)
            if constraint is None:
                continue
            field_quote = _quote_for(dump, name)
            field_span = locate_quote(dump, field_quote) if field_quote else None
            if field_span is None:
                continue
            _add({"kind": "field_constraint",
                  "text": f"表 {table_name}.{name} 字段约束",
                  "source_quote": field_quote, "span": field_span, "confidence": 0.95,
                  "status": "ready", "rules": ["field_constraint"], "entities": [name],
                  "priority": "P0" if constraint.get("required") else "P1",
                  "constraints": [constraint]})
        for field_name, values in (table.get("state_fields") or {}).items():
            if not isinstance(values, (list, tuple)) or len(values) < 2:
                continue
            state_quote = _quote_for(dump, str(field_name))
            state_span = locate_quote(dump, state_quote) if state_quote else None
            if state_span is None:
                continue
            _add({"kind": "state_machine",
                  "text": f"表 {table_name}.{field_name} 状态取值",
                  "source_quote": state_quote, "span": state_span, "confidence": 0.9,
                  "status": "ready", "rules": ["state_machine"],
                  "entities": [f"{table_name}.{field_name}"], "priority": "P1",
                  "constraints": [{"type": "states", "values": [str(v) for v in values],
                                   "field": str(field_name), "table": table_name}]})
    return _model(items, source_type="db_schema", fmt="json", module=module, source_text=dump)


def _db_column_constraint(table_name: str, column: dict[str, Any],
                          table: dict[str, Any]) -> dict[str, Any] | None:
    name = str(column.get("name") or "").strip()
    if not name:
        return None
    constraint: dict[str, Any] = {"field": f"{table_name}.{name}"}
    type_name, length = _normalize_type(column.get("type"))
    if type_name:
        constraint["type"] = type_name
    if length and type_name == "string":
        constraint["max_length"] = length
    if column.get("length") is not None:
        constraint["max_length"] = int(column["length"])
    primary = bool(column.get("primary_key") or column.get("primaryKey"))
    if column.get("nullable") is False or column.get("required") is True or primary:
        constraint["required"] = True
    if primary or column.get("unique"):
        constraint["unique"] = True
    if column.get("default") is not None:
        constraint["default"] = column["default"]
    values = column.get("enum") or column.get("values") \
        or (table.get("enums") or {}).get(name) \
        or (table.get("state_fields") or {}).get(name)
    if values:
        constraint["type"] = "enum"
        constraint["values"] = [str(v) for v in values]
        if column.get("nullable") is not True:
            constraint["required"] = True
    has = any(key in constraint for key in (
        "required", "unique", "values", "max_length", "min_length", "min", "max",
        "default", "pattern")) or type_name in ("number", "date")
    return constraint if has else None


# ── 统一入口 ──────────────────────────────────────────────────────────
def _detect_structured_type(data: Any) -> str:
    if isinstance(data, list):
        return "openapi"
    if isinstance(data, dict):
        if "paths" in data or "openapi" in data or "swagger" in data:
            return "openapi"
        return "db_schema"
    return "prd"


def _load_text_document(path: Path, fmt: str) -> str:
    if fmt == "docx":
        from core.discovery.docs import docx_paragraphs
        return "\n".join(docx_paragraphs(path))
    if fmt == "xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(path, data_only=True, read_only=True)
        try:
            lines: list[str] = []
            for sheet in workbook.worksheets:
                lines.append(f"## {sheet.title}")
                for row in sheet.iter_rows(values_only=True):
                    cells = [str(cell) for cell in row if cell not in (None, "")]
                    if cells:
                        lines.append(" | ".join(cells))
            return "\n".join(lines)
        finally:
            workbook.close()
    return path.read_text(encoding="utf-8", errors="replace")


_DOC_FORMATS = {".md": "markdown", ".markdown": "markdown", ".txt": "text",
                ".text": "text", ".docx": "docx", ".xlsx": "xlsx", ".xlsm": "xlsx"}


def extract_items(source: Any, *, source_type: str = "auto", module: str = "") -> dict[str, Any]:
    """统一入口:按路径后缀/对象形态分派 PRD、OpenAPI 或 DB schema 抽取。"""
    if isinstance(source, (dict, list)):
        kind = source_type if source_type in ("openapi", "db_schema") \
            else _detect_structured_type(source)
        if kind == "openapi":
            return extract_openapi_items(source, module=module)
        return extract_db_schema_items(source, module=module)
    if isinstance(source, (str, Path)):
        path = Path(str(source))
        if path.is_file():
            suffix = path.suffix.lower()
            if suffix in (".json", ".yaml", ".yml"):
                data, _ = _load_structured(path)
                kind = source_type if source_type in ("openapi", "db_schema") \
                    else _detect_structured_type(data)
                if kind == "openapi":
                    return extract_openapi_items(path, module=module)
                return extract_db_schema_items(path, module=module)
            fmt = _DOC_FORMATS.get(suffix, "text")
            text = _load_text_document(path, fmt)
            return extract_from_prd(text, module=module, source_type="prd", fmt=fmt)
        if source_type in ("openapi", "db_schema"):
            raise ValueError(f"{source_type} 输入必须是文件路径或结构化对象")
        return extract_from_prd(str(source), module=module, source_type="prd", fmt="text")
    raise ValueError("unsupported source: expected path, text, dict or list")


# ── 与 requirement_intake 兼容 ────────────────────────────────────────
def to_intake(model: dict[str, Any]) -> dict[str, Any]:
    """把条目模型转成 requirement_intake 兼容结构(可复用 coverage_report/draft_cases)。"""
    items: list[dict[str, Any]] = []
    for item in model.get("items") or []:
        if not isinstance(item, dict):
            continue
        span = item.get("span") if isinstance(item.get("span"), dict) else {}
        rules = item.get("rules") or [item.get("kind") or "rule"]
        items.append({
            "req_id": str(item.get("id") or ""),
            "text": str(item.get("text") or ""),
            "rule": str(rules[0]),
            "source_quote": str(item.get("source_quote") or ""),
            "source_line": int(span.get("line") or 1),
            "module": str(item.get("module") or ""),
            "role": str(item.get("role") or ""),
            "acceptance_criteria": list(item.get("acceptance_criteria") or []),
            "data_preconditions": list(item.get("data_preconditions") or []),
            "priority": str(item.get("priority") or "P2"),
            "page_facts": list(item.get("page_facts") or []),
            "status": "ready" if item.get("status") == "ready" else "NEEDS_INPUT",
            "kind": str(item.get("kind") or "rule"),
            "entities": list(item.get("entities") or []),
            "constraints": list(item.get("constraints") or []),
        })
    return {
        "schema_version": 1,
        "source": str(model.get("source_type") or "prd"),
        "total": len(items),
        "items": items,
        "open_questions": list(model.get("open_questions") or []),
        "needs_input": [item["req_id"] for item in items if item["status"] != "ready"],
        "rule_counts": dict(model.get("counts") or {}),
    }


def from_intake(intake: dict[str, Any], *, module: str = "", source_text: str = "",
                source_type: str | None = None) -> dict[str, Any]:
    """把 requirement_intake 的条目列表转成条目模型(补 kind/span/hash/confidence)。"""
    resolved_type = source_type or str(intake.get("source") or "prd")
    items: list[dict[str, Any]] = []
    for rule in intake.get("items") or []:
        if not isinstance(rule, dict):
            continue
        quote = str(rule.get("source_quote") or "")
        line = rule.get("source_line")
        span = locate_quote(source_text, quote, line=line if isinstance(line, int) else None)
        if span is None:
            span = {"start": 0, "end": 0, "line": int(line or 1), "exact": False}
        items.append(_build_item(
            str(rule.get("req_id") or f"REQ-{len(items) + 1:03d}"), kind="rule",
            text=str(rule.get("text") or ""), source_quote=quote, span=span,
            confidence=0.9 if rule.get("status") == "ready" else 0.6,
            status="ready" if rule.get("status") == "ready" else "needs_input",
            module=str(rule.get("module") or module),
            role=str(rule.get("role") or ""),
            priority=str(rule.get("priority") or "P2"),
            entities=_names_in(str(rule.get("text") or ""), rule.get("page_facts") or []),
            rules=[str(rule.get("rule") or "rule")],
            constraints=_extract_constraints(str(rule.get("text") or "")),
            source_type=resolved_type,
            acceptance_criteria=rule.get("acceptance_criteria"),
            data_preconditions=rule.get("data_preconditions"),
            page_facts=rule.get("page_facts"),
        ))
    return _model(items, source_type=resolved_type, fmt="text", module=module,
                  source_text=source_text, open_questions=intake.get("open_questions"))


# ── 覆盖闭环 ──────────────────────────────────────────────────────────
def _case_layers(case: dict[str, Any]) -> list[str]:
    layers: list[str] = []
    for oracle in case.get("oracles") or []:
        if isinstance(oracle, dict) and oracle.get("proof"):
            proof = str(oracle["proof"])
            if proof not in layers:
                layers.append(proof)
    for oracle in case.get("business_oracles") or []:
        if not isinstance(oracle, dict):
            continue
        for key in ("authority",):
            value = str(oracle.get(key) or "")
            if value and value not in layers:
                layers.append(value)
        for value in oracle.get("corroborate") or []:
            if str(value) and str(value) not in layers:
                layers.append(str(value))
    return layers


def _case_oracle_count(case: dict[str, Any]) -> int:
    return (len([o for o in (case.get("oracles") or []) if isinstance(o, dict)])
            + len([o for o in (case.get("business_oracles") or []) if isinstance(o, dict)]))


def _case_requirements(case: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    traceability = case.get("traceability")
    if isinstance(traceability, dict):
        for ref in traceability.get("requirements") or []:
            if str(ref) not in refs:
                refs.append(str(ref))
    if case.get("requirement_ref") and str(case["requirement_ref"]) not in refs:
        refs.append(str(case["requirement_ref"]))
    return refs


def coverage_traceability(model: dict[str, Any], cases: list[dict[str, Any]]) -> dict[str, Any]:
    """每条条目 → 用例 / Oracle 数 / 证据层;缺任一项记缺口。"""
    items = [item for item in (model.get("items") or [])
             if isinstance(item, dict) and str(item.get("status") or "") != "rejected"]
    by_requirement: dict[str, dict[str, Any]] = {}
    for item in items:
        by_requirement[str(item.get("id") or "")] = {
            "kind": str(item.get("kind") or ""),
            "priority": str(item.get("priority") or "P2"),
            "cases": [], "oracles": 0, "evidence": [],
        }
    for case in cases or []:
        if not isinstance(case, dict):
            continue
        case_id = str(case.get("case_id") or "")
        oracles = _case_oracle_count(case)
        layers = _case_layers(case)
        for ref in _case_requirements(case):
            entry = by_requirement.get(ref)
            if entry is None:
                continue
            if case_id and case_id not in entry["cases"]:
                entry["cases"].append(case_id)
            entry["oracles"] += oracles
            for layer in layers:
                if layer not in entry["evidence"]:
                    entry["evidence"].append(layer)
    gaps: list[dict[str, Any]] = []
    covered = 0
    for req_id, entry in by_requirement.items():
        missing: list[str] = []
        if not entry["cases"]:
            missing.append("missing_case")
        if entry["oracles"] <= 0:
            missing.append("missing_oracle")
        if not entry["evidence"]:
            missing.append("missing_evidence")
        entry["missing"] = missing
        entry["status"] = "covered" if not missing else "gap"
        if missing:
            gaps.append({"requirement_id": req_id, "kind": entry["kind"],
                         "priority": entry["priority"], "missing": missing})
        else:
            covered += 1
    total = len(by_requirement)
    return {
        "schema_version": SCHEMA_VERSION,
        "total": total,
        "covered": covered,
        "coverage": round(covered / total, 4) if total else 1.0,
        "by_requirement": by_requirement,
        "gaps": gaps,
        "uncovered": [gap["requirement_id"] for gap in gaps],
    }


def coverage_gate(report: dict[str, Any], *, min_coverage: float = 1.0,
                  allow_partial: bool = False) -> dict[str, Any]:
    """覆盖门禁:coverage >= min_coverage 且(不允部分时)无缺口。"""
    coverage = float(report.get("coverage", 0.0))
    gaps = list(report.get("gaps") or [])
    passed = coverage >= float(min_coverage) and (allow_partial or not gaps)
    reasons: list[str] = []
    if not passed:
        for gap in gaps:
            reasons.append(f"{gap.get('requirement_id')} 缺少 "
                           + ", ".join(str(item) for item in gap.get("missing") or []))
        if not reasons:
            reasons.append(f"覆盖率 {coverage:.2%} 低于门禁 {float(min_coverage):.2%}")
    return {"passed": passed, "coverage": coverage, "min_coverage": float(min_coverage),
            "allow_partial": bool(allow_partial), "gaps": gaps, "reasons": reasons}


_NEXT_ACTION = {
    "missing_case": "为条目补充 v2 用例草稿(可经 intent_planner 生成)",
    "missing_oracle": "为用例补充可判定 Oracle 或 business_oracle 候选",
    "missing_evidence": "为用例声明证据层(ui/api/db/event)",
}


def remediation_tasks(report: dict[str, Any], *, plan_path: str | Path | None = None) -> dict[str, Any]:
    """缺口 → remediation task(与 core.remediation_generator plan 同形态,复用其 writer)。"""
    tasks: list[dict[str, Any]] = []
    for gap in report.get("gaps") or []:
        req_id = str(gap.get("requirement_id") or "")
        missing = [str(item) for item in gap.get("missing") or []]
        digest = hashlib.sha256(f"{req_id}:{','.join(missing)}".encode("utf-8")).hexdigest()[:8]
        tasks.append({
            "task_id": f"RT-{digest}",
            "requirement_id": req_id,
            "case_id": f"{req_id}-CASE",
            "type": "requirement_gap",
            "category": missing[0] if missing else "unknown",
            "priority": str(gap.get("priority") or "P2"),
            "status": "draft",
            "title": f"补齐条目 {req_id} 的覆盖缺口",
            "reason": "缺少: " + ", ".join(missing),
            "draft_asset_id": f"{req_id}-DRAFT",
            "next_action": _NEXT_ACTION.get(missing[0] if missing else "", "人工补齐覆盖"),
            "human_confirmation_required": True,
        })
    plan = {
        "schema_version": 1,
        "mode": "review_only",
        "total_cases": int(report.get("total") or 0),
        "task_count": len(tasks),
        "tasks": tasks,
        "fixture_drafts": [],
        "oracle_drafts": [],
        "approval_policy": {"human_confirmation_required": True, "auto_apply": False},
    }
    if plan_path:
        from core.remediation_generator import write_remediation_plan
        write_remediation_plan(plan, plan_path)
    return plan


def write_model(model: dict[str, Any], output: str | Path) -> Path:
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
