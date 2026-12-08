"""Deterministic prose -> v2 case compiler (rule first, review for the rest).

Input is a case sheet written by humans: numbered Chinese steps with 「」 quoted
targets and numbered expectations. The compiler maps the recurring grammar onto
the v2 step/oracle contract, validates every result with ``core.case_v2``, and
records exactly which lines could not be compiled instead of dropping them.

Design rules:

* Unknown prose becomes a **blocking issue** and the case goes to
  ``needs_review`` — it is never silently compiled into a weaker case.
* Non-UI rows (page id ``—`` / API/DB/scheduled-task prose) stay in the report
  as ``non_ui`` so coverage denominators are honest.
* Data references (``D10``/``F01``) are preserved as ``x_data_refs`` for the
  data-prep step; they do not block compilation.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.case_v2 import validate_v2

NUMBERING = re.compile(r"^\s*\d+\s*[.、)．]\s*")
QUOTED = r"[「『\"](?P<{name}>[^」』\"]+)[」』\"]"

NON_UI_HINTS = ("调用", "数仓", "SQL", "sql", "接口", "飞书", "BPM", "定时任务",
                "性能测试", "构造", "比对", "核对", "检查请求", "响应时间", "审批实例",
                "通知", "拉取")

# 页面编号为空标记 / 层级字段的非 UI 取值（casebook 实测为 接口/人工/数据库）。
PAGE_NONE = {"—", "-", "－", "–", ""}
NON_UI_LAYERS = {"", "非 UI", "非UI", "API", "api", "接口", "DB", "db", "数据库",
                 "人工", "任务", "定时任务", "性能"}

# Fields that are person/employee pickers in this product; selecting a person
# needs the searchable picker rather than a plain dropdown.
SEARCH_FIELDS = ("处理员", "对接人", "转移人", "跟进人", "员工", "人员", "姓名", "账号",
                 "接口人", "负责人")

DATA_REF = re.compile(r"\b([DF]\d{1,3})\b")


@dataclass
class CompileResult:
    case: dict[str, Any]
    status: str  # compiled | needs_review | non_ui
    issues: list[dict[str, str]] = field(default_factory=list)

    @property
    def case_id(self) -> str:
        return str(self.case.get("case_id") or "")

    @property
    def blocking(self) -> bool:
        return any(item["code"] not in {"DATA_REFERENCE", "ROUTED_API", "ROUTED_DB",
                                        "MANUAL_LAYER", "WRITE_CASE"} for item in self.issues)


def strip_numbering(line: str) -> str:
    return NUMBERING.sub("", str(line or "").strip()).strip()


UI_ACTION_WORDS = ("打开", "进入", "访问", "点击", "输入", "填写", "选择", "勾选",
                   "上传", "切换", "刷新", "重新加载", "返回", "等待")


def _ui_action_count(lines: list[str]) -> int:
    """步骤行里带 UI 动作词的条数（无页面表时用于区分 UI/非 UI 行）。"""
    return sum(1 for line in lines if any(word in line for word in UI_ACTION_WORDS))


def split_lines(text: Any) -> list[str]:
    return [line for line in (strip_numbering(item) for item in str(text or "").splitlines())
            if line]


def page_map_from_rows(rows: list[dict[str, Any]]) -> dict[str, str]:
    """页面表 rows -> name/id -> URL, including a suffix-stripped alias."""
    mapping: dict[str, str] = {}
    for row in rows:
        url = str(row.get("URL") or "").strip()
        if not url:
            continue
        page_id = str(row.get("页面编号") or "").strip()
        name = str(row.get("名称") or "").strip()
        if page_id:
            mapping[page_id] = url
        if name:
            mapping[name] = url
            mapping[name.removesuffix("页面").removesuffix("页签")] = url
    return mapping


def _page_url(name: str, pages: dict[str, str], fallback: str) -> tuple[str, bool]:
    key = name.strip().removesuffix("页面").removesuffix("页签")
    if key in pages:
        return pages[key], True
    if name.strip() in pages:
        return pages[name.strip()], True
    return fallback, False


def parse_step(line: str, *, pages: dict[str, str], fallback_url: str) -> tuple[dict | None, dict | None]:
    """One prose step -> (v2 step, issue). ``None`` step means "observation only"."""
    text = strip_numbering(line)

    match = re.match(r"^(?:打开|进入|访问)\s*" + QUOTED.format(name="name") + r"\s*(?:页面|页签)?$", text)
    if match:
        url, known = _page_url(match.group("name"), pages, fallback_url)
        if not url:
            return None, {"code": "UNKNOWN_PAGE", "line": text,
                          "message": f"页面『{match.group('name')}』没有 URL 映射"}
        step = {"action": "page", "target": url}
        if not known:
            return step, {"code": "PAGE_FALLBACK", "line": text,
                          "message": f"页面『{match.group('name')}』未在页面表命中，使用用例页/基线 URL"}
        return step, None

    match = re.match(r"^(?:在)?\s*" + QUOTED.format(name="field") + r"\s*(?:中|内)?\s*(?:输入|填写)\s*"
                     + QUOTED.format(name="value") + r"$", text)
    if match:
        return {"action": "fill", "target": match.group("field"),
                "value": match.group("value")}, None

    match = re.match(r"^(?:在)?\s*" + QUOTED.format(name="field") + r"\s*(?:中|内)?\s*选择\s*"
                     + QUOTED.format(name="value") + r"$", text)
    if match:
        field_name = match.group("field")
        action = "search_select" if any(key in field_name for key in SEARCH_FIELDS) else "select"
        return {"action": action, "target": field_name,
                "value": match.group("value")}, None

    match = re.match(r"^在第\s*(?P<row>\d+)\s*行\s*(?:点击|操作|查看)\s*"
                     + QUOTED.format(name="name") + r"$", text)
    if match:
        return {"action": "row_button", "row": max(0, int(match.group("row")) - 1),
                "target": match.group("name")}, None

    match = re.match(r"^在第\s*(?P<row>\d+)\s*行\s*(?:勾选|选中)$", text)
    if match:
        return {"action": "check_row", "row": max(0, int(match.group("row")) - 1)}, None

    match = re.match(r"^(?:在)?弹框\s*(?:中|内)?\s*点击\s*" + QUOTED.format(name="name") + r"$", text)
    if match:
        return {"action": "dialog_click", "target": match.group("name")}, None

    match = re.match(r"^点击\s*" + QUOTED.format(name="name") + r"$", text)
    if match:
        return {"action": "click", "target": match.group("name")}, None

    match = re.match(r"^(?:上传文件|上传附件)\s*" + QUOTED.format(name="file") + r"$", text)
    if match:
        return {"action": "upload", "value": match.group("file")}, None

    match = re.match(r"^(?:依次)?切换到(?P<rest>.+?)页签$", text)
    if match:
        labels = re.findall(r"[「『\"]([^」』\"]+)[」』\"]", match.group("rest"))
        if labels:
            return {"action": "switch_tabs", "targets": labels}, None

    if re.fullmatch(r"(?:刷新|刷新列表|重新加载)", text):
        return {"action": "reload"}, None
    if re.fullmatch(r"(?:返回|返回上一页|后退)", text):
        return {"action": "back"}, None
    match = re.match(r"^等待\s*" + QUOTED.format(name="text") + r"$", text)
    if match:
        return {"action": "wait_for", "target": match.group("text")}, None

    # 纯观察性描述("查看表格列字段"/"检查序号列自动编号")由断言负责,
    # 不需要一个假动作;记 PAGE_FALLBACK 之外的观察标记但不阻塞编译。
    if re.match(r"^(?:查看|检查|确认|观察)", text):
        return None, None
    return None, {"code": "UNPARSED_STEP", "line": text, "message": "步骤语法未识别"}


def _visible_oracle(subject: str, value: str, *, expected: bool = True,
                    strict: bool = True) -> dict:
    # operator 决定门禁强度，exec 决定判定方式：静态文案"显示「X」"用
    # equals 参与门禁，但仍按 exact:false 判定（页面标题常带前后缀）。
    return {
        "id": "",  # filled by caller
        "subject": subject,
        "operator": "equals" if strict else "contains",
        "expected": expected,
        "proof": "ui",
        "exec": {"kind": "visibility", "value": value, "exact": False,
                 "expected": expected},
    }


def parse_expect(line: str, ordinal: int) -> tuple[dict | None, dict | None]:
    """One prose expectation -> (v2 oracle, issue)."""
    text = strip_numbering(line)

    match = re.fullmatch(r"显示\s*" + QUOTED.format(name="value"), text)
    if match:
        return _visible_oracle(text, match.group("value")), None

    match = re.fullmatch(r"(?:提示包含|提示)\s*" + QUOTED.format(name="value"), text)
    if match:
        return {
            "id": "", "subject": text, "operator": "contains", "expected": match.group("value"),
            "proof": "ui",
            "exec": {"kind": "text_contains", "selector": "body", "value": match.group("value")},
        }, None

    match = re.fullmatch(r"字段\s*" + QUOTED.format(name="field") + r"\s*值为\s*"
                         + QUOTED.format(name="value"), text)
    if match:
        return {
            "id": "", "subject": text, "operator": "equals", "expected": match.group("value"),
            "proof": "ui",
            "exec": {"kind": "field_value_equals", "label": match.group("field"),
                     "expected": match.group("value")},
        }, None

    match = re.fullmatch(r"字段\s*" + QUOTED.format(name="field") + r"\s*为空", text)
    if match:
        return {
            "id": "", "subject": text, "operator": "equals", "expected": "",
            "proof": "ui",
            "exec": {"kind": "field_value_equals", "label": match.group("field"),
                     "expected": ""},
        }, None

    match = re.fullmatch(r"字段\s*" + QUOTED.format(name="field") + r"\s*只读", text)
    if match:
        return {
            "id": "", "subject": text, "operator": "equals", "expected": True,
            "proof": "ui",
            "exec": {"kind": "field_readonly", "value": match.group("field"),
                     "expected": True},
        }, None

    match = re.fullmatch(r"表格中\s*" + QUOTED.format(name="row") + r"\s*行数为\s*(?P<count>\d+)", text)
    if match:
        return {
            "id": "", "subject": text, "operator": "equals", "expected": int(match.group("count")),
            "proof": "ui",
            "exec": {"kind": "table_row_count", "row_text": match.group("row"),
                     "expected": int(match.group("count"))},
        }, None

    match = re.fullmatch(r"表格中\s*" + QUOTED.format(name="row") + r"\s*行(?P<neg>不)?存在", text)
    if match:
        present = not match.group("neg")
        return {
            "id": "", "subject": text, "operator": "equals", "expected": present,
            "proof": "ui",
            "exec": {"kind": "table_row", "row_text": match.group("row"),
                     "present": present},
        }, None

    match = re.fullmatch(r"导出文件包含\s*" + QUOTED.format(name="value"), text)
    if match:
        return {
            "id": "", "subject": text, "operator": "contains",
            "expected": match.group("value"),
            "proof": "ui",
            "exec": {"kind": "xlsx_content", "contains": [match.group("value")]},
        }, None

    match = re.fullmatch(r"状态为\s*" + QUOTED.format(name="value"), text)
    if match:
        return _visible_oracle(text, match.group("value")), None

    match = re.fullmatch(r"不显示\s*" + QUOTED.format(name="value"), text)
    if match:
        return {
            "id": "", "subject": text, "operator": "not_equals", "expected": False,
            "proof": "ui",
            "exec": {"kind": "visibility", "value": match.group("value"),
                     "exact": False, "expected": False},
        }, None

    match = re.fullmatch(r"列表列为\s*[:：]\s*(?P<fields>.+)", text)
    if match:
        fields = [item.strip() for item in re.split(r"[、,，]", match.group("fields"))
                  if item.strip()]
        return {
            "id": "", "subject": text, "operator": "equals", "expected": True,
            "proof": "ui", "exec": {"kind": "visible_fields", "fields": fields},
        }, None

    match = re.fullmatch(r"响应包含字段\s*(?P<field>\S+)", text)
    if match:
        field_name = match.group("field")
        return {
            "id": "", "subject": text, "operator": "contains", "expected": field_name,
            "proof": "api",
            "exec": {"kind": "api_field", "field": field_name},
        }, {"code": "ROUTED_API", "line": text,
            "message": f"响应字段『{field_name}』需要 API 层断言"}

    match = re.fullmatch(r"请求体包含\s*" + QUOTED.format(name="value"), text)
    if match:
        return {
            "id": "", "subject": text, "operator": "contains", "expected": match.group("value"),
            "proof": "api",
            "exec": {"kind": "api_request_field", "value": match.group("value")},
        }, {"code": "ROUTED_API", "line": text, "message": "请求体断言需要 API 层"}

    return None, {"code": "UNPARSED_EXPECT", "line": text, "message": "预期语法未识别"}


def _case_id(row: dict[str, Any], fallback: str) -> str:
    explicit = str(row.get("用例编号") or "").strip()
    if explicit:
        return explicit
    title = str(row.get("标题") or row.get("用例名称") or "").strip()
    match = re.match(r"^([A-Za-z]{1,8}\d{1,4})", title)
    return match.group(1) if match else fallback


def _write_risk(row: dict[str, Any]) -> str:
    raw = str(row.get("写操作级别") or row.get("写操作") or "").strip()
    return {"删除": "delete", "写": "write", "只读": "read"}.get(raw, "read")


def compile_row(row: dict[str, Any], *, pages: dict[str, str], page_id_url: str = "",
                fallback_url: str = "", index: int = 0,
                page_names: dict[str, str] | None = None) -> CompileResult:
    """Compile one sheet row into a v2 case + explicit review issues."""
    case_id = _case_id(row, f"C{index:03d}")
    title = str(row.get("标题") or row.get("用例名称") or case_id).strip()
    page_id = str(row.get("页面编号") or "").strip()
    layer_hint = str(row.get("层级") or "").strip()
    steps_text = row.get("步骤") or row.get("步骤描述") or ""
    expected_text = row.get("预期") or row.get("预期结果") or ""
    raw_steps = split_lines(steps_text)
    raw_expects = split_lines(expected_text)

    all_hints = " ".join(raw_steps)
    page_none = page_id in PAGE_NONE
    # 非 UI 判定（同时适用于带页面表的 casebook 与自由文本用例表）：
    # 1) 层级字段显式标注 接口/数据库/人工/非 UI → 非 UI；
    # 2) 页面编号为空、步骤里没有任何 UI 动作、且命中调用/核对类关键词 → 非 UI。
    # 页面编号为空但步骤是正常 UI 动作时仍按 UI 编译，避免自由文本表被整体
    # 误判为非 UI 而虚构出 100% 覆盖率。
    explicit_non_ui = layer_hint != "" and layer_hint in NON_UI_LAYERS
    non_ui = explicit_non_ui or (page_none and not _ui_action_count(raw_steps)
                                 and any(hint in all_hints for hint in NON_UI_HINTS))

    issues: list[dict[str, str]] = []
    steps: list[dict] = []
    for line in raw_steps:
        step, issue = parse_step(line, pages=pages, fallback_url=fallback_url)
        if step:
            steps.append(step)
        if issue:
            issues.append(issue)
    if not page_none and page_id in (page_names or {}):
        # 页面表有该页但步骤里没写"打开",自动补导航步骤,保证可执行。
        if not any(step.get("action") == "page" for step in steps):
            steps.insert(0, {"action": "page", "target": pages.get(page_names[page_id], "")})
            issues.append({"code": "PAGE_INJECTED", "line": "",
                           "message": "步骤未包含打开页面，已按页面编号补 page 步骤"})

    oracles: list[dict] = []
    for ordinal, line in enumerate(raw_expects, start=1):
        oracle, issue = parse_expect(line, ordinal)
        if oracle:
            oracle["id"] = f"O{len(oracles) + 1}"
            oracle["source"] = line
            oracles.append(oracle)
        if issue:
            issues.append(issue)

    data_refs = sorted(set(DATA_REF.findall("\n".join(raw_steps) + "\n" + str(
        row.get("前置数据") or "") + "\n" + str(row.get("前置条件") or ""))))
    if data_refs:
        issues.append({"code": "DATA_REFERENCE", "line": ",".join(data_refs),
                       "message": "用例依赖数据准备：" + ",".join(data_refs)})
    if _write_risk(row) in {"write", "delete"}:
        issues.append({"code": "WRITE_CASE", "line": str(row.get("恢复动作") or ""),
                       "message": f"写操作（{_write_risk(row)}）：{row.get('恢复动作') or '无恢复动作声明'}"})

    if non_ui:
        status = "non_ui"
    elif not steps:
        status = "needs_review"
        issues.append({"code": "NO_STEPS", "line": "", "message": "没有可执行的 UI 步骤"})
    elif not oracles:
        status = "needs_review"
        issues.append({"code": "NO_ORACLES", "line": "", "message": "没有可判定的断言"})
    elif any(item["code"] in {"UNKNOWN_PAGE", "UNPARSED_STEP", "UNPARSED_EXPECT"}
             for item in issues):
        status = "needs_review"
    else:
        status = "compiled"

    requirement = str(row.get("requirement_ref") or "").strip()
    preconditions = split_lines(row.get("前置条件") or "")
    pre_data = str(row.get("前置数据") or "").strip()
    if pre_data and pre_data != "无":
        preconditions.append("前置数据：" + pre_data)
    capability = f"ui.{page_id.lower()}" if not page_none else "non_ui.manual"
    if non_ui:
        capability = "non_ui.manual"
    case = {
        "schema_version": 2,
        "case_id": case_id,
        "title": title,
        "traceability": {"requirements": [requirement] if requirement else [],
                         "rules": [], "risks": []},
        "intent": {"under_test": title},
        "preconditions": preconditions,
        "action": {"capability": capability},
        "write_risk": _write_risk(row),
        "steps": steps,
        "oracles": oracles,
        "wait": {},
        "open_questions": [],
        "x_source_case": case_id,
        "x_source_page": page_id,
        "x_source_steps": "\n".join(raw_steps),
        "x_source_expected": "\n".join(raw_expects),
        "x_compile": {
            "status": status,
            "layer": "non_ui" if non_ui else "ui",
            "issues": issues,
            "blocking": [item["code"] for item in issues
                         if item["code"] in {"UNKNOWN_PAGE", "UNPARSED_STEP", "UNPARSED_EXPECT",
                                             "NO_STEPS", "NO_ORACLES"}],
            "data_refs": data_refs,
            "priority": str(row.get("优先级") or ""),
            "review_status": str(row.get("状态") or ""),
            "review_reason": str(row.get("状态原因") or ""),
            "restore_action": str(row.get("恢复动作") or ""),
        },
    }
    errors = validate_v2(case)
    if errors:
        issues.extend({"code": "SCHEMA_ERROR", "line": "", "message": item} for item in errors)
        status = "needs_review"
        case["x_compile"]["status"] = status
        case["x_compile"]["schema_errors"] = errors
    return CompileResult(case=case, status=status, issues=issues)


def compile_rows(rows: list[dict[str, Any]], *, pages: dict[str, str] | None = None,
                 page_names: dict[str, str] | None = None,
                 fallback_url: str = "",
                 extra_columns: dict[str, str] | None = None) -> tuple[list[CompileResult], dict[str, Any]]:
    """``extra_columns`` 是 {来源列名: 机制键}：业务列名只留在调用方，core 认机制键。"""
    pages = pages or {}
    page_names = page_names or {}
    results: list[CompileResult] = []
    seen: Counter[str] = Counter()
    for index, row in enumerate(rows, start=1):
        for source, target in (extra_columns or {}).items():
            if source in row and target not in row:
                row = {**row, target: row[source]}
        base_page_url = pages.get(page_names.get(str(row.get("页面编号") or ""), ""), "")
        result = compile_row(row, pages=pages, page_id_url=base_page_url,
                             fallback_url=fallback_url or base_page_url,
                             index=index, page_names=page_names)
        seen[result.case_id] += 1
        if seen[result.case_id] > 1:
            result.case["case_id"] = f"{result.case_id}-{seen[result.case_id]}"
        results.append(result)
    report = compile_report(results)
    return results, report


def compile_report(results: list[CompileResult]) -> dict[str, Any]:
    statuses = Counter(item.status for item in results)
    issue_counter = Counter(issue["code"] for item in results for issue in item.issues)
    total = len(results)
    non_ui = statuses.get("non_ui", 0)
    ui_total = total - non_ui
    compiled = statuses.get("compiled", 0)
    needs_review = statuses.get("needs_review", 0)
    return {
        "schema_version": 1,
        "total": total,
        "compiled": compiled,
        "needs_review": needs_review,
        "non_ui": non_ui,
        "ui_total": ui_total,
        "ui_coverage": round(compiled / ui_total, 4) if ui_total else 0.0,
        "structured_ratio": round((compiled + needs_review + non_ui) / total, 4) if total else 0.0,
        "status_counts": dict(statuses),
        "issue_counts": dict(issue_counter),
        "cases": [{
            "case_id": item.case_id,
            "title": str(item.case.get("title") or ""),
            "status": item.status,
            "page": str(item.case.get("x_source_page") or ""),
            "write_risk": str(item.case.get("write_risk") or ""),
            "steps": len(item.case.get("steps") or []),
            "oracles": len(item.case.get("oracles") or []),
            "issues": [issue["code"] for issue in item.issues],
            "blocking": item.case.get("x_compile", {}).get("blocking") or [],
            "unparsed": [issue["line"] for issue in item.issues
                         if issue["code"] in {"UNPARSED_STEP", "UNPARSED_EXPECT",
                                              "UNKNOWN_PAGE"}],
        } for item in results],
    }


def _sheet_rows(workbook, name: str | None) -> list[dict[str, Any]]:
    if not name:
        return []
    if name not in workbook.sheetnames:
        return []
    values = list(workbook[name].iter_rows(values_only=True))
    if not values:
        return []
    header = [str(item) if item is not None else "" for item in values[0]]
    return [{header[index]: value for index, value in enumerate(row) if index < len(header)}
            for row in values[1:] if any(item not in (None, "") for item in row)]


def compile_workbook(path: str | Path, *, cases_sheet: str = "用例",
                     pages_sheet: str = "页面表", out_dir: str | Path | None = None,
                     fallback_url: str = "", page_overrides: dict[str, str] | None = None,
                     report_path: str | Path | None = None,
                     extra_columns: dict[str, str] | None = None) -> dict[str, Any]:
    import openpyxl
    import yaml

    workbook = openpyxl.load_workbook(str(path), data_only=True)
    page_rows = _sheet_rows(workbook, pages_sheet)
    pages = page_map_from_rows(page_rows)
    pages.update(page_overrides or {})
    page_names = {str(row.get("页面编号") or ""): str(row.get("名称") or "")
                  for row in page_rows if row.get("页面编号")}
    rows = [row for row in _sheet_rows(workbook, cases_sheet)
            if str(row.get("用例编号") or row.get("标题") or row.get("用例名称") or "").strip()]
    results, report = compile_rows(rows, pages=pages, page_names=page_names,
                                   fallback_url=fallback_url,
                                   extra_columns=extra_columns)
    report["source"] = str(Path(path).resolve())
    report["cases_sheet"] = cases_sheet
    report["pages_sheet"] = pages_sheet
    report["page_map"] = pages
    if out_dir:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        written = []
        for item in results:
            safe = re.sub(r"[^0-9A-Za-z_.\-一-鿿]", "_", item.case_id)
            file = target / f"{safe}.yaml"
            file.write_text(yaml.safe_dump(item.case, allow_unicode=True, sort_keys=False),
                            encoding="utf-8")
            written.append(str(file))
        report["written"] = written
        report["out_dir"] = str(target.resolve())
    if report_path:
        import json
        Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    return report
