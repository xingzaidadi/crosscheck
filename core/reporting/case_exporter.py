"""用例导出器:把 v2 用例导出成 Markdown / xlsx 人工复核表。

导出是导入的逆过程:人工在表格里改完,再走 core.case_source 读回来。为让同
一张 xlsx 既能逐行复核又能被现有导入器按列名再读入:

  - 每行代表一个 step / 一个 oracle / 一条 open_question / 一条 issue
    (section 取值 "step" | "oracle" | "open_question" | "issue");
  - case 级字段在每一行重复填充,便于表格筛选;
  - source_step_line / source_expected_line 取 case.source 原文行,匹配不到填空;
  - 末尾附带 risk / steps / expected / module 列——它们沿用
    core.case_source.COLUMN_MAP 认得的名字(title→name、steps→steps_text、
    expected→expected_text、risk→risk、module→module),导出表可直接被现有
    xlsx 导入器读入。

导出结果确定:同一输入两次导出 Markdown 逐字节相同;xlsx 不手工写入当前
时间等易变元数据(沿用 openpyxl 默认属性)。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# 导出表头(列顺序即 xlsx 列顺序)。前 18 列是结构化复核列;末尾 4 列是与
# core.case_source 导入器对齐的原文字段列。
COLUMNS: tuple[str, ...] = (
    "case_id",
    "title",
    "section",
    "step_index",
    "action",
    "target",
    "value",
    "selector",
    "oracle_id",
    "oracle_subject",
    "oracle_operator",
    "oracle_expected",
    "oracle_proof",
    "source_step_line",
    "source_expected_line",
    "open_question",
    "issue_code",
    "issue_message",
    # 以下列名与 core.case_source.COLUMN_MAP 对齐,导出表可被现有导入器再读入
    "risk",
    "steps",
    "expected",
    "module",
)

# 空段落占位(Markdown 与复核约定)
NONE = "（无）"

_SECTION_STEP = "step"
_SECTION_ORACLE = "oracle"
_SECTION_QUESTION = "open_question"
_SECTION_ISSUE = "issue"

# 预览/意图字段的展示顺序(未列出的键排后面,按键名排序保证确定性)
_INTENT_KEYS = ("under_test", "target_object", "target_action", "scenario")
_TRACE_KEYS = ("requirements", "rules", "risks")

# Excel 工作表名不允许的字符
_SHEET_BAD_CHARS = re.compile(r"[\\/*?:\[\]]")


# ── 值归一化 ──────────────────────────────────────────────────────────

def _text(value: Any) -> str:
    """任意字段值 → 单元格字符串(确定性、不丢中文)。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


# ── source line 匹配 ──────────────────────────────────────────────────

def _source_lines(text: Any) -> list[str]:
    """原文 → 非空行列表(每行两端空白 strip,保持原顺序)。"""
    return [line.strip() for line in _text(text).splitlines() if line.strip()]


def _match_source_line(hint: Any, source_text: Any) -> str:
    """在原文中找 hint 对应的那一行:先全等,再互相包含;找不到返回空字符串。"""
    needle = _text(hint).strip()
    lines = _source_lines(source_text)
    if not needle or not lines:
        return ""
    for line in lines:
        if line == needle:
            return line
    for line in lines:
        if needle in line:
            return line
    for line in lines:
        if line in needle:
            return line
    return ""


def _match_hints(hints: list[Any], source_steps: Any,
                 source_expected: Any) -> tuple[str, str]:
    """按 hints 依次匹配 → (步骤原文行, 预期原文行);优先预期原文。"""
    usable = [hint for hint in hints if _text(hint).strip()]
    for hint in usable:
        hit = _match_source_line(hint, source_expected)
        if hit:
            return "", hit
    for hint in usable:
        hit = _match_source_line(hint, source_steps)
        if hit:
            return hit, ""
    return "", ""


def _step_source_line(step: dict, source_steps: Any) -> str:
    """步骤行 → 步骤原文行:先认显式来源字段,再按目标/文案/值/选择器匹配。"""
    for key in ("source_step_line", "source_line", "line", "source"):
        hit = _match_source_line(step.get(key), source_steps)
        if hit:
            return hit
    for key in ("target", "text", "value", "selector"):
        hit = _match_source_line(step.get(key), source_steps)
        if hit:
            return hit
    return ""


def _question_parts(question: Any) -> tuple[str, list[Any]]:
    """open_questions 条目 → (展示文本, 匹配提示)。字符串/字典都认。"""
    if isinstance(question, dict):
        text = (_text(question.get("text")).strip()
                or _text(question.get("question")).strip()
                or _text(question.get("message")).strip()
                or _text(question).strip())
        hints = [question.get("line"), question.get("source"), text]
        return text, hints
    text = _text(question).strip()
    return text, [text]


def _issue_parts(issue: Any) -> tuple[str, str, list[Any]]:
    """issues 条目 → (code, message, 匹配提示)。字符串条目只当 message。"""
    if isinstance(issue, dict):
        code = _text(issue.get("code")).strip()
        message = _text(issue.get("message")).strip() or _text(issue.get("text")).strip()
        hints = [issue.get("line"), issue.get("source"), message]
        return code, message, hints
    return "", _text(issue).strip(), [issue]


# ── flatten_case ──────────────────────────────────────────────────────

def _base_row(case: dict, source: dict) -> dict[str, str]:
    """按 COLUMNS 建空行并填 case 级字段(每行重复填充,便于表格筛选)。"""
    row = {col: "" for col in COLUMNS}
    row["case_id"] = _text(case.get("case_id")).strip()
    row["title"] = _text(case.get("title")).strip()
    row["risk"] = _text(case.get("risk")).strip()
    row["steps"] = _text(source.get("steps")).strip()
    row["expected"] = _text(source.get("expected")).strip()
    row["module"] = _text(source.get("module")).strip()
    return row


def flatten_case(case: dict) -> list[dict[str, str]]:
    """一条 v2 用例 → 复核表行列表(按 COLUMNS 全键输出,值均为字符串)。

    行顺序固定:steps → oracles → open_questions → issues;字段缺失时按空字符串兜底。
    """
    if not isinstance(case, dict):
        return []
    source = case.get("source") if isinstance(case.get("source"), dict) else {}
    source_steps = source.get("steps")
    source_expected = source.get("expected")
    base = _base_row(case, source)
    rows: list[dict[str, str]] = []

    steps = case.get("steps") if isinstance(case.get("steps"), list) else []
    for index, step in enumerate(steps, start=1):
        row = dict(base)
        row["section"] = _SECTION_STEP
        row["step_index"] = str(index)
        if isinstance(step, dict):
            row["action"] = _text(step.get("action")).strip()
            row["target"] = _text(step.get("target")).strip()
            row["value"] = _text(step.get("value")).strip()
            row["selector"] = _text(step.get("selector")).strip()
            row["source_step_line"] = _step_source_line(step, source_steps)
        else:
            # 非字典步骤(极旧数据)退化为一行动作文本,不丢信息也不崩
            row["action"] = _text(step).strip()
        rows.append(row)

    oracles = case.get("oracles") if isinstance(case.get("oracles"), list) else []
    for oracle in oracles:
        row = dict(base)
        row["section"] = _SECTION_ORACLE
        if isinstance(oracle, dict):
            row["oracle_id"] = _text(oracle.get("id")).strip()
            row["oracle_subject"] = _text(oracle.get("subject")).strip()
            row["oracle_operator"] = _text(oracle.get("operator")).strip()
            row["oracle_expected"] = _text(oracle.get("expected")).strip()
            row["oracle_proof"] = _text(oracle.get("proof")).strip()
            hints = [
                oracle.get("source_expected_line"),
                oracle.get("source"),
                oracle.get("line"),
                oracle.get("subject"),
                oracle.get("expected") if isinstance(oracle.get("expected"), str) else "",
            ]
            row["source_step_line"], row["source_expected_line"] = _match_hints(
                hints, source_steps, source_expected)
        else:
            row["oracle_subject"] = _text(oracle).strip()
        rows.append(row)

    questions = (case.get("open_questions")
                 if isinstance(case.get("open_questions"), list) else [])
    for question in questions:
        row = dict(base)
        row["section"] = _SECTION_QUESTION
        text, hints = _question_parts(question)
        row["open_question"] = text
        row["source_step_line"], row["source_expected_line"] = _match_hints(
            hints, source_steps, source_expected)
        rows.append(row)

    issues = case.get("issues") if isinstance(case.get("issues"), list) else []
    for issue in issues:
        row = dict(base)
        row["section"] = _SECTION_ISSUE
        code, message, hints = _issue_parts(issue)
        row["issue_code"] = code
        row["issue_message"] = message
        row["source_step_line"], row["source_expected_line"] = _match_hints(
            hints, source_steps, source_expected)
        rows.append(row)

    return rows


# ── Markdown 导出 ─────────────────────────────────────────────────────

def _md_cell(value: Any) -> str:
    """表格单元格转义:竖线、换行压平,避免破坏表格结构。"""
    text = _text(value).replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("|", "\\|").replace("\n", "<br>")
    return text.strip()


def _blockquote(text: Any) -> list[str]:
    """原文按行输出成引用块;空原文输出"（无）"。"""
    lines = [line.rstrip() for line in _text(text).strip().splitlines()]
    if not any(line.strip() for line in lines):
        return [NONE]
    return [(f"> {line}" if line else ">") for line in lines]


def _intent_text(case: dict) -> str:
    intent = case.get("intent")
    if not isinstance(intent, dict) or not intent:
        return ""
    keys = [k for k in _INTENT_KEYS if k in intent]
    keys.extend(sorted(k for k in intent if k not in _INTENT_KEYS))
    parts = []
    for key in keys:
        value = _text(intent.get(key)).strip()
        if value:
            parts.append(f"{key}={value}")
    return "；".join(parts)


def _traceability_text(case: dict) -> str:
    trace = case.get("traceability")
    if not isinstance(trace, dict) or not trace:
        return ""
    parts = []
    for key in _TRACE_KEYS:
        items = trace.get(key)
        if items is None:
            continue
        if not isinstance(items, (list, tuple)):
            items = [items]
        values = [_text(item).strip() for item in items if _text(item).strip()]
        if values:
            parts.append(f"{key}={','.join(values)}")
    known = set(_TRACE_KEYS)
    for key in sorted(k for k in trace if k not in known):
        value = _text(trace.get(key)).strip()
        if value:
            parts.append(f"{key}={value}")
    return "；".join(parts)


def _render_table(headers: tuple[str, ...], rows: list[dict], keys: tuple[str, ...]) -> list[str]:
    """渲染 Markdown 表格(rows 为空时由调用方写"（无）")。"""
    lines = ["| " + " | ".join(headers) + " |",
             "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(row.get(key, "")) for key in keys) + " |")
    return lines


def _render_case(case: Any) -> list[str]:
    """单条用例 → Markdown 行列表(调用方负责用空行拼接)。"""
    data = case if isinstance(case, dict) else {}
    case_id = _text(data.get("case_id")).strip()
    title = _text(data.get("title")).strip()
    heading = " ".join(part for part in (case_id, title) if part) or "（未命名用例）"
    source = data.get("source") if isinstance(data.get("source"), dict) else {}
    rows = flatten_case(data)
    step_rows = [r for r in rows if r["section"] == _SECTION_STEP]
    oracle_rows = [r for r in rows if r["section"] == _SECTION_ORACLE]
    question_rows = [r for r in rows if r["section"] == _SECTION_QUESTION]
    issue_rows = [r for r in rows if r["section"] == _SECTION_ISSUE]

    lines = [f"## {heading}", ""]
    risk = _text(data.get("risk")).strip()
    lines.append(f"- 风险：{risk or NONE}")
    intent_text = _intent_text(data)
    if intent_text:
        lines.append(f"- 意图：{intent_text}")
    trace_text = _traceability_text(data)
    if trace_text:
        lines.append(f"- 追溯：{trace_text}")

    lines.extend(["", "### 来源原文 · 步骤", ""])
    lines.extend(_blockquote(source.get("steps")))
    lines.extend(["", "### 来源原文 · 预期", ""])
    lines.extend(_blockquote(source.get("expected")))

    lines.extend(["", "### 步骤", ""])
    if step_rows:
        lines.extend(_render_table(
            ("序号", "动作", "目标", "值", "选择器"), step_rows,
            ("step_index", "action", "target", "value", "selector")))
    else:
        lines.append(NONE)

    lines.extend(["", "### Oracle", ""])
    if oracle_rows:
        lines.extend(_render_table(
            ("id", "proof", "operator", "expected", "subject"), oracle_rows,
            ("oracle_id", "oracle_proof", "oracle_operator",
             "oracle_expected", "oracle_subject")))
    else:
        lines.append(NONE)

    lines.extend(["", "### 待确认问题", ""])
    if question_rows:
        for row in question_rows:
            text = row["open_question"] or NONE
            ref = row["source_expected_line"] or row["source_step_line"]
            lines.append(f"- {text}" + (f"（来源：{ref}）" if ref else ""))
    else:
        lines.append(NONE)

    lines.extend(["", "### 问题", ""])
    if issue_rows:
        for row in issue_rows:
            prefix = f"[{row['issue_code']}] " if row["issue_code"] else ""
            lines.append(f"- {prefix}{row['issue_message'] or NONE}")
    else:
        lines.append(NONE)

    lines.append("")
    return lines


def export_markdown(cases: list[dict], output: str | Path) -> Path:
    """把用例列表导出成 Markdown 人工复核稿,返回写入路径。

    每条用例一节:case_id + title + 风险 + 来源原文(steps/expected),
    以及步骤/Oracle/待确认问题/问题四个小节;空段落写 "（无）"。
    """
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    items = list(cases or [])
    lines = ["# 用例复核导出", "", f"- 用例数：{len(items)}", ""]
    for case in items:
        lines.extend(_render_case(case))
    text = "\n".join(lines).rstrip("\n") + "\n"
    # 固定 \n 行尾,跨平台逐字节一致
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


# ── xlsx 导出 ─────────────────────────────────────────────────────────

def _display_width(text: str) -> int:
    """粗略显示宽度:非 ASCII(中文等)按 2 列算。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in text)


def _column_widths(rows: list[dict[str, str]]) -> list[int]:
    """按表头与数据行的显示宽度估列宽(有上下限,保证可读)。"""
    widths: list[int] = []
    for col in COLUMNS:
        widest = _display_width(col)
        for row in rows:
            value = str(row.get(col, ""))
            for line in value.splitlines() or [""]:
                widest = max(widest, _display_width(line))
        widths.append(min(max(widest + 2, 10), 60))
    return widths


def _safe_sheet_name(name: str) -> str:
    cleaned = _SHEET_BAD_CHARS.sub("_", str(name or "").strip())[:31]
    return cleaned or "Sheet1"


def export_xlsx(cases: list[dict], output: str | Path, *,
                sheet_name: str = "cases_review") -> Path:
    """把用例列表导出成 xlsx 复核表(一行表头 COLUMNS + 数据行),返回写入路径。

    表头加粗、冻结首行、按内容估列宽;空输入也写表头。不手工设置 created /
    modified 等元数据,沿用 openpyxl 默认属性。
    """
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [row for case in (cases or []) for row in flatten_case(case)]

    wb = Workbook()
    ws = wb.active
    ws.title = _safe_sheet_name(sheet_name)
    ws.append(list(COLUMNS))
    for row in rows:
        ws.append([ILLEGAL_CHARACTERS_RE.sub("", row.get(col, "")) for col in COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    # 以 "=" 开头的文本会被 openpyxl 当公式写,强制按字符串存,保证读回内容一致
    for cells in ws.iter_rows(min_row=2):
        for cell in cells:
            if isinstance(cell.value, str) and cell.value.startswith("="):
                cell.data_type = "s"
    ws.freeze_panes = "A2"
    for index, width in enumerate(_column_widths(rows), start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    wb.save(str(path))
    wb.close()
    return path


def export_bundle(cases: list[dict], output_dir: str | Path, *,
                  stem: str = "cases") -> dict[str, str]:
    """同时写 <stem>.md 与 <stem>.xlsx,返回 {"markdown": 路径, "xlsx": 路径}。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    markdown_path = export_markdown(cases, out_dir / f"{stem}.md")
    xlsx_path = export_xlsx(cases, out_dir / f"{stem}.xlsx")
    return {"markdown": str(markdown_path), "xlsx": str(xlsx_path)}


# ── xlsx 读回 ─────────────────────────────────────────────────────────

def import_exported_xlsx(path: str | Path) -> list[dict[str, str]]:
    """读回导出的 xlsx → dict 行列表(所有值按字符串,空单元格为 "")。

    供人工复核闭环使用:不依赖 core.case_source,只按表头列名还原每行。
    """
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        iterator = ws.iter_rows(values_only=True)
        header = next(iterator, None) or ()
        columns = [str(value).strip() if value is not None else "" for value in header]
        rows: list[dict[str, str]] = []
        for raw in iterator:
            if raw is None or all(value is None for value in raw):
                continue
            item: dict[str, str] = {}
            for index, name in enumerate(columns):
                if not name:
                    continue
                value = raw[index] if index < len(raw) else None
                item[name] = "" if value is None else str(value)
            rows.append(item)
        return rows
    finally:
        wb.close()
