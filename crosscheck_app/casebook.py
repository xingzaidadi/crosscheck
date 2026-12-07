# -*- coding: utf-8 -*-
"""Casebook（casebook.xlsx）读写与确定性检查引擎（第 3 步）。

设计目标：
- 只做确定性规则，不调用大模型；
- 输入：casebook.xlsx（需求点/页面表/数据表/用例/检查结果/词表）+ 页面采集 page_model.json；
- 输出：逐行问题、状态回写、check_summary.json（计数/清单/覆盖/门禁）；
- 规则口径与方案 §6 对齐，并在 RULES_NOTES 中记录对 §6 优先级的可解释修订。

用法：
    from crosscheck_app.casebook import load_casebook, check_casebook
    cb = load_casebook("casebook.xlsx")
    report = check_casebook(cb, page_model=json.load(open("page_model.json")))
    cb.write_back(report, out_path="casebook_checked.xlsx")
    report.write_summary("check_summary.json")
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from openpyxl import load_workbook

# ---------------------------------------------------------------- 词表

PRIORITIES = {"P0", "P1", "P2"}
LAYERS = {"UI", "接口", "数据库", "人工"}
WRITE_LEVELS = {"只读", "写", "删除"}
STATUSES = {"可执行", "待修改", "数据问题", "缺工具能力", "需环境配合", "非 UI", "需求待确认", "页面未就绪"}
DATA_STATES = {"可用", "缺", "已失效"}
CONFLICTS = {"无", "冲突"}
YES_NO = {"是", "否"}

# 状态优先级（方案 §6；检查引擎在其基础上做两处可解释修订，见 RULES_NOTES）
STATUS_ORDER = ["待修改", "非 UI", "页面未就绪", "需求待确认", "数据问题", "需环境配合", "缺工具能力", "可执行"]

RULES_VERSION = "casebook-check/v2"
RULES_NOTES = [
    "页面态断言在缺数据时不可静态判定：前置数据为「缺/已失效」时跳过 P01，直接归 D02。",
    "需 Mock/外部回调的用例（审批中、已驳回、加载失败、脚本注入、下载失败）跳过 P01，归 C03。",
    "「硬能力缺口」优先于数据问题：需新增 oracle、步骤目标在页面不可达、控件不支持、行无复选框、删除级策略拦截——补数也无法执行。",
    "「软能力缺口」（需验证类断言，如提示包含、按钮不可点、localStorage、页签数量、公式、状态文案）让位于数据问题；无数据阻塞时才归缺工具能力。",
    "P01 只检查结构性预期（列表列、显示文案、字段、按钮、共 N 条）：「提示」类文案是提交后动态出现，不做页面表静态对照。",
    "权限展示类用例（标题含「权限」）不因页面表未采集到行内操作而报 P01。",
    "页面表里的页面 URL 为「待采集」或没有任何采集内容时，不做目标可达性/页面对照校验，归「页面未就绪」（P04），门禁不通过。",
]

# ---------------------------------------------------------------- 句式规则
# (正则, kind, capability, 说明)
# capability: supported / verify（软缺口） / new_soft（软缺口） / new_hard（硬缺口） / nonui
STEP_PATTERNS: List[Tuple[re.Pattern, str, str, str]] = [
    (re.compile(r"^打开「(?P<page>[^」]+)」$"), "open", "supported", "打开页面"),
    (re.compile(r"^切换页签「(?P<tab>[^」]+)」$"), "switch_tabs", "supported", "切换页签"),
    (re.compile(r"^在弹框点击「(?P<target>[^」]+)」$"), "click_dialog", "supported", "弹框内点击"),
    (re.compile(r"^在第 (?P<row>\d+) 行菜单选择「(?P<target>[^」]+)」$"), "row_menu", "supported", "行内菜单"),
    (re.compile(r"^在第 (?P<row>\d+) 行点击「(?P<target>[^」]+)」$"), "click_row", "supported", "行内点击"),
    (re.compile(r"^勾选第 (?P<row>\d+) 行$"), "check_row", "supported", "行勾选"),
    (re.compile(r"^在「(?P<field>[^」]+)」输入「(?P<value>[^」]*)」$"), "fill", "supported", "输入"),
    (re.compile(r"^在「(?P<field>[^」]+)」选择「(?P<value>[^」]+)」$"), "select", "supported", "选择"),
    (re.compile(r"^点击「(?P<target>[^」]+)」$"), "click", "supported", "点击"),
    (re.compile(r"^上传文件「(?P<file>F\d{2})」$"), "upload", "verify", "上传"),
    (re.compile(r"^刷新页面$"), "reload", "supported", "刷新"),
    (re.compile(r"^返回$"), "back", "supported", "返回"),
    (re.compile(r"^滚动「(?P<area>[^」]+)」$"), "scroll", "new_hard", "滚动"),
    (re.compile(r"^悬停「(?P<target>[^」]+)」$"), "hover", "new_hard", "悬停"),
    (re.compile(r"^等待「(?P<sec>\d+) 秒」$"), "wait", "new_hard", "等待"),
    (re.compile(r"^执行脚本「(?P<script>[^」]+)」$"), "run_script", "new_hard", "执行脚本"),
    (re.compile(r"^(?:调用|同一 eventId|触发|审批通过后)"), "api", "nonui", "非 UI 步骤"),
]

EXPECT_PATTERNS: List[Tuple[re.Pattern, str, str, str]] = [
    (re.compile(r"^提示包含「(?P<a>[^」]+)」和「(?P<b>[^」]+)」$"), "text_contains", "verify", "提示包含"),
    (re.compile(r"^提示包含「(?P<a>[^」]+)」$"), "text_contains", "verify", "提示包含"),
    (re.compile(r"^提示「(?P<a>[^」]+)」$"), "validation_message", "supported", "提示"),
    (re.compile(r"^不显示「(?P<a>[^」]+)」$"), "visibility_false", "supported", "不显示"),
    (re.compile(r"^显示「(?P<a>[^」]+)」$"), "visibility_true", "supported", "显示"),
    (re.compile(r"^列表列为：(?P<a>.+)$"), "visible_fields", "supported", "列表列"),
    (re.compile(r"^字段「(?P<f>[^」]+)」值为「(?P<v>[^」]*)」$"), "field_value", "supported", "字段值"),
    (re.compile(r"^字段「(?P<f>[^」]+)」为空$"), "field_empty", "supported", "字段为空"),
    (re.compile(r"^字段「(?P<f>[^」]+)」长度为 (?P<n>\d+)$"), "field_length", "supported", "字段长度"),
    (re.compile(r"^字段「(?P<f>[^」]+)」只读$"), "field_readonly", "supported", "字段只读"),
    (re.compile(r"^页面为只读$"), "page_readonly", "supported", "页面只读"),
    (re.compile(r"^按钮「(?P<b>[^」]+)」不可点$"), "enabled_false", "verify", "按钮不可点"),
    (re.compile(r"^URL 包含「(?P<a>[^」]+)」$"), "url_contains", "supported", "URL"),
    (re.compile(r"^共 (?P<n>\d+) 条$"), "count_text", "supported", "共 N 条"),
    (re.compile(r"^表格中「(?P<a>[^」]+)」行数为 (?P<n>\d+)$"), "row_count", "supported", "行数"),
    (re.compile(r"^第 (?P<row>\d+) 行未勾选$"), "row_unchecked", "new_hard", "行未勾选"),
    (re.compile(r"^每页 (?P<n>\d+) 条$"), "page_size", "supported", "每页条数"),
    (re.compile(r"^页签顺序为：(?P<a>.+)$"), "tab_order", "new_soft", "页签顺序"),
    (re.compile(r"^页签数量为 (?P<n>\d+)$"), "tab_count", "new_soft", "页签数量"),
    (re.compile(r"^下载文件名为「(?P<a>[^」]+)」$"), "download_filename", "new_hard", "下载文件名"),
    (re.compile(r"^下载文件数量为 (?P<n>\d+)$"), "download_count", "new_hard", "下载数量"),
    (re.compile(r"^本地存储「(?P<k>[^」]+)」值为「(?P<v>[^」]+)」$"), "local_storage", "new_soft", "本地存储"),
    (re.compile(r"^本地存储「(?P<k>[^」]+)」为空$"), "local_storage", "new_soft", "本地存储"),
    (re.compile(r"^「(?P<col>[^」]+)」=「(?P<formula>[^」]+)」（保留 2 位小数）$"), "formula", "new_soft", "公式"),
    (re.compile(r"^样式「(?P<a>[^」]+)」为「(?P<b>[^」]+)」$"), "css_property", "new_hard", "样式"),
    (re.compile(r"^状态为「(?P<a>[^」]+)」$"), "status_text", "new_soft", "状态"),
    (re.compile(r"^勾选数量为 (?P<n>\d+)$"), "checked_count", "new_hard", "勾选数量"),
    (re.compile(r"^子表列数大于 (?P<n>\d+)$"), "count_more", "new_hard", "子表列数"),
    (re.compile(r"^接口返回「(?P<a>[^」]+)」$"), "api_response", "new_hard", "接口返回"),
    (re.compile(r"^请求体包含「(?P<a>[^」]+)」$"), "api_request_body", "new_hard", "请求体"),
    (re.compile(r"^响应包含字段"), "api_fields", "nonui", "API 断言"),
    (re.compile(r"^(?:total|price_|BASE|值为|测算单数量|pageSize|类型为|请求未发出|价格库|状态为)"), "api_misc", "nonui", "API 断言"),
]

BANNED = ["正确展示", "正常", "对应刷新", "符合预期", "数据一致", "成功（未写提示原文）", "相关", "合理"]

# 显示文案里属于操作动作的词：页面表未必按位置采集，不做 P01
ACTION_VERBS = {
    "查看", "编辑", "转办", "删除", "复制", "提交", "保存", "取消", "确定", "返回", "查询",
    "搜索", "重置", "新建", "导入", "导出", "添加行", "新增行", "批量删除", "删除所选行",
    "完成", "确认提交", "暂存", "模板导入", "数据导出", "刷新页面", "锁定", "解锁",
}

ISS_LEVEL = {
    "F01": "待修改", "F02": "待修改", "F03": "待修改", "F04": "待修改", "F05": "待修改(警告)",
    "P01": "需求待确认", "P02": "待修改", "P03": "警告", "P04": "页面未就绪",
    "D01": "待修改", "D02": "数据问题", "D03": "待修改",
    "C01": "缺工具能力", "C02": "非 UI", "C03": "需环境配合",
    "V01": "汇总报告阻断", "V02": "需求待确认", "V03": "待修改",
}

MANUAL_TO_STATUS = {
    "已执行(UI)": {"可执行", "需求待确认"},
    "数据问题": {"数据问题"},
    "工具能力缺口": {"缺工具能力"},
    "非UI层(API/事件/DB/SDK)": {"非 UI"},
    "环境/Mock依赖": {"需环境配合"},
}
CATEGORY_OF_STATUS = {
    "可执行": "已执行(UI)", "需求待确认": "已执行(UI)",
    "数据问题": "数据问题", "缺工具能力": "工具能力缺口",
    "非 UI": "非UI层(API/事件/DB/SDK)", "需环境配合": "环境/Mock依赖",
    "待修改": "待修改",
}
STATUS_RANK = {s: i for i, s in enumerate(STATUS_ORDER)}


# ---------------------------------------------------------------- 基础工具

def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _split_items(v: Any) -> List[str]:
    text = _s(v)
    if not text or text in {"—", "-", "无"}:
        return []
    return [x.strip() for x in re.split(r"[、,，;；\n]+", text) if x.strip()]


def _split_lines(v: Any) -> List[str]:
    text = _s(v)
    if not text:
        return []
    out = []
    for line in text.splitlines():
        line = re.sub(r"^\s*\d+\s*[.、)]\s*", "", line).strip()
        if line:
            out.append(line)
    return out


def _norm(text: Any) -> str:
    s = _s(text).replace("　", " ").replace("*", "").replace("＊", "")
    s = s.replace("（", "(").replace("）", ")").replace("：", ":")
    s = s.replace("模版", "模板").replace("添加行", "新增行")
    return re.sub(r"\s+", " ", s).strip()


def _base_page(page_id: str) -> str:
    return _s(page_id).split("?", 1)[0].strip()


def _page_key(page_id: str) -> Tuple[str, Optional[str]]:
    """PG01?tab=manual&pageNum=2 → (PG01, manual)。页面表按「页面+页签」建键。"""
    m = re.match(r"^(PG\d+)(?:\?tab=([^&#]+))?", _s(page_id))
    if m:
        return m.group(1), m.group(2)
    return _s(page_id).split("?", 1)[0], None


def _params(text: str) -> Dict[str, str]:
    raw = _s(text)
    if "?" not in raw:
        return {}
    query = raw.split("?", 1)[1]
    out = {}
    for part in query.split("&"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


IDENTITY_KEYS = ("id", "tab")


def _state_known(page_id: str, page: Optional["PageInfo"]) -> bool:
    """用例页面的关键状态参数是否与已采集页面一致（不一致时不做静态页面对照）。"""
    if page is None:
        return False
    have = _params(page.url)
    used = _params(page_id)
    for k in IDENTITY_KEYS:
        if k in have and used.get(k) != have[k]:
            return False
        if k in used and k not in have:
            return False
    return True


def _case_base(case_id: str) -> str:
    m = re.match(r"^(TC\d+)[A-Z]?$", _s(case_id))
    return m.group(1) if m else _s(case_id)


def _parse_with(patterns, text):
    for rx, kind, cap, note in patterns:
        m = rx.match(text)
        if m:
            return {"kind": kind, "cap": cap, "note": note, "args": m.groupdict(), "raw": text}
    return None


def parse_step(text: str) -> Optional[dict]:
    return _parse_with(STEP_PATTERNS, text)


def parse_expect(text: str) -> Optional[dict]:
    return _parse_with(EXPECT_PATTERNS, text)


# ---------------------------------------------------------------- 数据结构

@dataclass
class PageInfo:
    page_id: str
    name: str = ""
    url: str = ""
    kind: str = "list"
    tabs: List[str] = field(default_factory=list)
    columns: List[str] = field(default_factory=list)
    buttons: List[str] = field(default_factory=list)
    row_actions: List[str] = field(default_factory=list)
    inputs: List[Dict[str, str]] = field(default_factory=list)
    selects: List[Dict[str, str]] = field(default_factory=list)
    dialogs: List[Dict[str, Any]] = field(default_factory=list)
    hints: List[str] = field(default_factory=list)
    body_text: str = ""
    checkbox_count: int = 0
    has_row_menu: bool = False
    collected_at: str = ""


@dataclass
class Issue:
    case_id: str
    location: str
    code: str
    level: str
    problem: str
    suggestion: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)

    def as_row(self) -> List[str]:
        return [self.case_id, self.location, self.code, self.level, self.problem, self.suggestion]

    def as_dict(self) -> Dict[str, Any]:
        d = {
            "用例编号": self.case_id, "位置": self.location, "错误码": self.code,
            "级别": self.level, "问题": self.problem, "修改建议": self.suggestion,
        }
        if self.detail:
            d["detail"] = self.detail
        return d


@dataclass
class RowResult:
    case_id: str
    base_id: str
    title: str
    layer: str
    priority: str
    page_id: str
    issues: List[Issue] = field(default_factory=list)
    status: str = "可执行"
    status_reason: str = ""
    caps: List[Dict[str, str]] = field(default_factory=list)
    data_missing: List[str] = field(default_factory=list)
    missing_detail: List[Dict[str, str]] = field(default_factory=list)
    env_reasons: List[str] = field(default_factory=list)
    p01_hits: List[str] = field(default_factory=list)


class CasebookError(RuntimeError):
    pass


# ---------------------------------------------------------------- 工作簿

class Casebook:
    def __init__(self, path: str, wb):
        self.path = path
        self.wb = wb
        self.rows: List[Dict[str, Any]] = []
        self.pages: Dict[str, PageInfo] = {}
        self.datas: Dict[str, Dict[str, str]] = {}
        self.reqs: Dict[str, Dict[str, str]] = {}
        self.vocab: Dict[str, set] = {}
        self.page_stale_days: Optional[int] = None
        self._parse()

    # ---- 解析
    def _parse(self):
        if "用例" not in self.wb.sheetnames:
            raise CasebookError("缺少「用例」sheet")
        self.rows = _sheet_dicts(self.wb["用例"])
        self.pages = {r["页面编号"]: _page_from_row(r) for r in _sheet_dicts(self.wb["页面表"]) if r.get("页面编号")}
        self.datas = {r["数据编号"]: r for r in _sheet_dicts(self.wb["数据表"]) if r.get("数据编号")}
        self.reqs = {r["需求编号"]: r for r in _sheet_dicts(self.wb["需求点"]) if r.get("需求编号")}
        if "词表" in self.wb.sheetnames:
            cur = None
            for r in _sheet_dicts(self.wb["词表"]):
                if r.get("类别"):
                    cur = r["类别"]
                if cur and r.get("值"):
                    self.vocab.setdefault(cur, set()).add(r["值"])

    # ---- 写回
    def write_back(self, report: "CheckReport", out_path: str):
        ws_case = self.wb["用例"]
        header = [c.value for c in ws_case[1]]
        status_col = header.index("状态") + 1
        reason_col = header.index("状态原因") + 1
        by_id = {r.case_id: r for r in report.rows}
        for i, row in enumerate(ws_case.iter_rows(min_row=2, values_only=True), start=2):
            cid = _s(row[0])
            if cid and cid in by_id:
                res = by_id[cid]
                ws_case.cell(row=i, column=status_col, value=res.status)
                ws_case.cell(row=i, column=reason_col, value=res.status_reason)
        if "检查结果" in self.wb.sheetnames:
            ws = self.wb["检查结果"]
            if ws.max_row > 1:
                ws.delete_rows(2, ws.max_row - 1)
            r = 2
            for res in report.rows:
                for iss in res.issues:
                    for c, v in enumerate(iss.as_row(), start=1):
                        ws.cell(row=r, column=c, value=v)
                    r += 1
        self.wb.save(out_path)
        return out_path


def _sheet_dicts(ws) -> List[Dict[str, Any]]:
    header = [_s(c.value) for c in ws[1]]
    out = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not any(v not in (None, "") for v in row):
            continue
        d = {h: row[i] if i < len(row) else None for i, h in enumerate(header) if h}
        out.append(d)
    return out


def _page_from_row(r: Dict[str, Any]) -> PageInfo:
    p = PageInfo(
        page_id=_s(r.get("页面编号")),
        name=_s(r.get("名称")),
        url=_s(r.get("URL")),
        tabs=_split_items(r.get("页签")),
        columns=_split_items(r.get("列名")),
        hints=_split_items(r.get("提示文案")),
        collected_at=_s(r.get("采集时间")),
    )
    # 按钮列里可能带「行内：」分组
    raw_buttons = _s(r.get("按钮"))
    if "行内：" in raw_buttons:
        top, row_part = raw_buttons.split("行内：", 1)
        p.buttons = _split_items(top)
        p.row_actions = _split_items(row_part)
        p.has_row_menu = any(x in {"更多", "…", "···", "..."} for x in p.row_actions)
    else:
        p.buttons = _split_items(raw_buttons)
    # 输入框：名称（占位符）
    for item in _split_items(r.get("输入框")):
        m = re.match(r"^(.*?)（(.*?)）$", item)
        if m:
            p.inputs.append({"label": m.group(1).strip(), "placeholder": m.group(2).strip()})
        else:
            p.inputs.append({"label": item, "placeholder": ""})
    # 弹框：标题：控件
    for item in _split_items(r.get("弹框")):
        if item in {"—", "-"}:
            continue
        title, _, rest = item.partition("：")
        p.dialogs.append({"title": title.strip(), "text": rest.strip(), "buttons": _split_items(rest)})
    return p


def load_casebook(path: str) -> Casebook:
    wb = load_workbook(path)
    return Casebook(path, wb)


def load_page_model(path_or_obj) -> Dict[str, Any]:
    if isinstance(path_or_obj, dict):
        return path_or_obj
    with open(path_or_obj, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 页面模型

class PageResolver:
    """把 casebook 页面表与采集快照合并成一个可查询的页面视图。"""

    def __init__(self, pages: Dict[str, PageInfo], model: Optional[Dict[str, Any]]):
        self.pages = pages
        self.model = model or {}
        self.model_pages = self.model.get("pages", {}) if isinstance(self.model, dict) else {}
        self.generated_at = self.model.get("generated_at", "") if isinstance(self.model, dict) else ""

    def resolve(self, page_id: str) -> Optional[PageInfo]:
        pid = _s(page_id)
        if not pid:
            return None
        # 1) 快照精确命中
        if pid in self.model_pages:
            return _page_from_model(pid, self.model_pages[pid], self.pages.get(pid))
        # 1.5) 页面名称命中：步骤里常用页面名称而非编号
        for key2, val in self.pages.items():
            if _s(val.name) == pid:
                return val
        for key2, val in self.model_pages.items():
            if _s(val.get("name")) == pid:
                return _page_from_model(key2, val, self.pages.get(key2))
        # 2) 按「页面+页签」命中快照
        key = _page_key(pid)
        for key2, val in self.model_pages.items():
            if _page_key(key2) == key:
                return _page_from_model(key2, val, self.pages.get(pid) or self.pages.get(key2))
        # 3) 按页面表「页面+页签」
        for key2, val in self.pages.items():
            if _page_key(key2) == key:
                return val
        # 4) 退化到页面编号
        base = _base_page(pid)
        for key2, val in self.model_pages.items():
            if _base_page(key2) == base:
                return _page_from_model(key2, val, self.pages.get(pid))
        for key2, val in self.pages.items():
            if _base_page(key2) == base:
                return val
        return None

    def corpus(self, page: Optional[PageInfo]) -> str:
        if not page:
            return ""
        parts = [page.name, page.url, page.body_text]
        parts += page.tabs + page.columns + page.buttons + page.row_actions
        for i in page.inputs:
            parts += [i.get("label", ""), i.get("placeholder", "")]
        for s in page.selects:
            parts += [s.get("label", ""), s.get("control", "")]
        for d in page.dialogs:
            parts += [str(d.get("title", "")), str(d.get("text", "")), str(d.get("body", ""))]
            parts += [str(x) for x in d.get("buttons", [])]
            parts += [str(x) for x in d.get("headers", [])]
        return _norm(" ".join(str(x) for x in parts if x))


def _page_from_model(pid: str, m: Dict[str, Any], fallback: Optional[PageInfo]) -> PageInfo:
    def _l(key):
        v = m.get(key, [])
        return [str(x) for x in v] if isinstance(v, list) else []
    dialogs = [x if isinstance(x, dict) else {"title": str(x)} for x in (m.get("dialogs") or [])]
    columns = _l("columns") or _l("headers")
    for d in dialogs:
        columns += [str(x) for x in d.get("headers", [])]
    inputs = [x if isinstance(x, dict) else {"label": str(x)} for x in (m.get("inputs") or [])]
    for d in dialogs:
        for ph in d.get("inputs", []):
            inputs.append({"label": "", "placeholder": str(ph)})
    p = PageInfo(
        page_id=pid,
        name=str(m.get("name") or (fallback.name if fallback else "")),
        url=str(m.get("url") or (fallback.url if fallback else "")),
        kind=str(m.get("kind") or "list"),
        tabs=_l("tabs"),
        columns=list(dict.fromkeys(columns)),
        buttons=_l("buttons"),
        row_actions=_l("row_actions"),
        inputs=inputs,
        selects=[x if isinstance(x, dict) else {"label": str(x)} for x in (m.get("selects") or [])],
        dialogs=dialogs,
        hints=_l("hints"),
        body_text=str(m.get("body_text") or ""),
        checkbox_count=int(m.get("checkbox_count") or 0),
        has_row_menu=bool(m.get("has_row_menu")),
        collected_at=str(m.get("collected_at") or (fallback.collected_at if fallback else "")),
    )
    return p


PENDING_PAGE_URLS = {"", "待采集", "未采集", "待补充", "—", "-", "无"}


def _page_uncollected(page: Optional[PageInfo]) -> bool:
    """页面表里有这个页面，但没有采集到任何内容（URL 标注为待采集）。"""
    if page is None:
        return False
    if _s(page.url) not in PENDING_PAGE_URLS:
        return False
    return not any([page.body_text, page.columns, page.buttons, page.row_actions,
                    page.inputs, page.selects, page.dialogs, page.tabs, page.collected_at])


def _is_old(collected_at: str, days: int = 7) -> bool:
    s = _s(collected_at)
    if not s:
        return True
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = _dt.datetime.strptime(s, fmt)
            return (_dt.datetime.now() - dt).days > days
        except ValueError:
            continue
    return True


# ---------------------------------------------------------------- 检查

class CheckReport:
    def __init__(self, casebook: Casebook, rows: List[RowResult], p0: Dict[str, Any],
                 page_model_meta: Dict[str, Any], comparison: Optional[Dict[str, Any]] = None):
        self.casebook = casebook
        self.rows = rows
        self.p0 = p0
        self.page_model_meta = page_model_meta
        self.comparison = comparison

    # ---- 汇总
    def issues(self) -> List[Issue]:
        out = []
        for r in self.rows:
            out.extend(r.issues)
        return out

    def by_status(self) -> Dict[str, int]:
        counts = {s: 0 for s in STATUS_ORDER}
        for r in self.rows:
            counts[r.status] = counts.get(r.status, 0) + 1
        return {k: v for k, v in counts.items() if v}

    def by_status_cases(self) -> Dict[str, int]:
        best: Dict[str, str] = {}
        for r in self.rows:
            cur = best.get(r.base_id)
            if cur is None or STATUS_RANK.get(r.status, 99) < STATUS_RANK.get(cur, 99):
                best[r.base_id] = r.status
        counts: Dict[str, int] = {}
        for s in best.values():
            counts[s] = counts.get(s, 0) + 1
        return counts

    def issues_by_code(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for i in self.issues():
            counts[i.code] = counts.get(i.code, 0) + 1
        return dict(sorted(counts.items()))

    def hard_errors(self) -> int:
        hard = {"F01", "F02", "F03", "F04", "P02", "D01", "D03", "V03"}
        return sum(1 for i in self.issues() if i.code in hard)

    def gate(self) -> Dict[str, Any]:
        errors = self.hard_errors()
        conflicts_open = sum(1 for r in self.casebook.reqs.values() if _s(r.get("冲突")) == "冲突")
        p0_total = self.p0.get("total", 0)
        p0_covered = self.p0.get("covered", 0)
        coverage = (p0_covered / p0_total) if p0_total else 1.0
        page_not_ready = sum(1 for r in self.rows if r.status == "页面未就绪")
        return {
            "errors": errors,
            "p0_total": p0_total,
            "p0_covered": p0_covered,
            "p0_coverage": round(coverage, 4),
            "conflicts_open": conflicts_open,
            "page_not_ready": page_not_ready,
            "pass": errors == 0 and coverage >= 1.0 and conflicts_open == 0 and page_not_ready == 0,
        }

    def summary(self) -> Dict[str, Any]:
        def collect(code_prefix=None, status=None):
            out = []
            for r in self.rows:
                for i in r.issues:
                    if code_prefix and not i.code.startswith(code_prefix):
                        continue
                    out.append(i.as_dict())
                if status and r.status == status:
                    pass
            return out

        p01 = [i.as_dict() for i in self.issues() if i.code == "P01"]
        d02 = [i.as_dict() for i in self.issues() if i.code == "D02"]
        c01 = [i.as_dict() for i in self.issues() if i.code == "C01"]
        c02 = [i.as_dict() for i in self.issues() if i.code == "C02"]
        c03 = [i.as_dict() for i in self.issues() if i.code == "C03"]
        p01_cases = sorted({i["用例编号"] for i in p01})
        d02_cases = sorted({i["用例编号"] for i in d02})
        c01_cases = sorted({i["用例编号"] for i in c01})
        c02_cases = sorted({i["用例编号"] for i in c02})
        c03_cases = sorted({i["用例编号"] for i in c03})

        def cases_in_status(status: str) -> List[str]:
            """按根用例聚合后的最终状态计数（TC34A/B/C 记 1 个）。"""
            best: Dict[str, str] = {}
            for r in self.rows:
                cur = best.get(r.base_id)
                if cur is None or STATUS_RANK.get(r.status, 99) < STATUS_RANK.get(cur, 99):
                    best[r.base_id] = r.status
            return sorted(cid for cid, st in best.items() if st == status)
        return {
            "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "casebook": self.casebook.path,
            "rules_version": RULES_VERSION,
            "rules_notes": RULES_NOTES,
            "page_model": self.page_model_meta,
            "totals": {
                "rows": len(self.rows),
                "cases": len({r.base_id for r in self.rows}),
                "issues": len(self.issues()),
                "hard_errors": self.hard_errors(),
            },
            "by_status": self.by_status(),
            "by_status_cases": self.by_status_cases(),
            "issues_by_code": self.issues_by_code(),
            "counts": {
                "p01_cases": len(p01_cases),
                "p01_operands": len(p01),
                "data_problem_cases": len(cases_in_status("数据问题")),
                "data_problem_rows": len(d02),
                "data_problem_hit_cases": len(d02_cases),
                "tool_gap_cases": len(cases_in_status("缺工具能力")),
                "c01_hit_cases": len(c01_cases),
                "env_cases": len(cases_in_status("需环境配合")),
                "non_ui_cases": len(cases_in_status("非 UI")),
                "page_not_ready_cases": len(cases_in_status("页面未就绪")),
            },
            "p01_drift": p01,
            "p01_cases": p01_cases,
            "d02_data_problems": d02,
            "c01_tool_gaps": c01,
            "c02_non_ui": c02,
            "c03_env": c03,
            "data_problem_cases": cases_in_status("数据问题"),
            "tool_gap_cases": cases_in_status("缺工具能力"),
            "env_cases": cases_in_status("需环境配合"),
            "non_ui_cases": cases_in_status("非 UI"),
            "data_missing_secondary_cases": sorted(
                {r.base_id for r in self.rows if r.data_missing and r.status != "数据问题"}),
            "p0_coverage": self.p0,
            "gate": self.gate(),
            "comparison": self.comparison,
        }

    def write_summary(self, path: str):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.summary(), f, ensure_ascii=False, indent=2)
        return path


def _row_text(row: Dict[str, Any], key: str) -> str:
    return _s(row.get(key))


def _parse_row(row: Dict[str, Any]):
    steps = [(s, parse_step(s)) for s in _split_lines(row.get("步骤"))]
    expects = [(e, parse_expect(e)) for e in _split_lines(row.get("预期"))]
    return steps, expects


def _row_required_missing(row: Dict[str, Any]) -> List[str]:
    required = ["用例编号", "标题", "需求编号", "优先级", "层级", "步骤", "预期"]
    return [k for k in required if not _s(row.get(k))]


def _status_reason(res: RowResult) -> str:
    parts = []
    for i in res.issues:
        if i.code in {"P03", "F05"}:
            continue
        parts.append(f"{i.code} {i.problem}")
    if not parts:
        parts = ["通过静态检查，转执行器"]
    if len(parts) > 4:
        parts = parts[:4] + [f"等 {len(parts)} 项"]
    return "；".join(parts)


def check_casebook(cb: Casebook, page_model: Optional[Dict[str, Any]] = None,
                   classified: Optional[List[Dict[str, Any]]] = None) -> CheckReport:
    resolver = PageResolver(cb.pages, page_model)
    results: List[RowResult] = []
    seen_pages: Dict[str, str] = {}

    for row in cb.rows:
        cid = _s(row.get("用例编号"))
        if not cid:
            continue
        base = _case_base(cid)
        res = RowResult(
            case_id=cid, base_id=base, title=_s(row.get("标题")), layer=_s(row.get("层级")),
            priority=_s(row.get("优先级")), page_id=_s(row.get("页面编号")),
        )
        req = cb.reqs.get(_s(row.get("需求编号")))
        page = resolver.resolve(res.page_id)
        corpus = resolver.corpus(page)
        steps, expects = _parse_row(row)

        # ---- F 层：必填/词表/句式/禁用词
        for key in _row_required_missing(row):
            res.issues.append(Issue(cid, key, "F01", ISS_LEVEL["F01"], f"必填列为空：{key}", f"补充「{key}」"))
        vocab_checks = [
            ("优先级", PRIORITIES), ("层级", LAYERS), ("写操作级别", WRITE_LEVELS),
            ("数据状态", DATA_STATES), ("一次性数据", YES_NO),
        ]
        for key, allowed in vocab_checks:
            val = _s(row.get(key))
            if val and val not in allowed and val != "—":
                res.issues.append(Issue(cid, key, "F02", ISS_LEVEL["F02"], f"取值「{val}」不在词表", f"改为 {sorted(allowed)} 之一"))
        if res.layer == "UI":
            for text, parsed in steps:
                if parsed is None:
                    res.issues.append(Issue(cid, "步骤", "F03", ISS_LEVEL["F03"], f"不符合步骤写法：{text}", "按 §5 句式改写"))
                elif parsed["cap"] == "nonui":
                    res.issues.append(Issue(cid, "步骤", "F03", ISS_LEVEL["F03"], f"UI 用例出现非 UI 步骤：{text}", "拆到接口层或改层级"))
            for text, parsed in expects:
                if parsed is None:
                    res.issues.append(Issue(cid, "预期", "F03", ISS_LEVEL["F03"], f"不符合预期写法：{text}", "按 §5 句式改写"))
        text_all = "\n".join([_s(row.get("步骤")), _s(row.get("预期"))])
        if res.layer == "UI":
            for bad in BANNED:
                if bad in text_all:
                    res.issues.append(Issue(cid, "步骤/预期", "F04", ISS_LEVEL["F04"], f"出现禁用表述「{bad}」", "改成可验证的具体文案/数值"))
            if re.search(r"等[。；,，\s]", text_all):
                res.issues.append(Issue(cid, "步骤/预期", "F04", ISS_LEVEL["F04"], "出现禁用表述「等」", "枚举完整或改为具体断言"))
        if re.search(r"[和及并且]", res.title) and res.layer == "UI":
            res.issues.append(Issue(cid, "标题", "F05", ISS_LEVEL["F05"], "标题含「和/及/并且」，疑似一条验证多个点", "拆分为单点用例（警告）"))

        # ---- V 层：需求编号/冲突
        req_id = _s(row.get("需求编号"))
        if req_id and req_id not in cb.reqs:
            res.issues.append(Issue(cid, "需求编号", "V03", ISS_LEVEL["V03"], f"需求编号 {req_id} 不存在", "改为需求点表中的编号"))
        if req and _s(req.get("冲突")) == "冲突":
            res.issues.append(Issue(cid, "需求编号", "V02", ISS_LEVEL["V02"], f"关联冲突需求点 {req_id}", "待冲突关闭后再执行"))

        # ---- P 层：页面编号/采集时效
        if res.layer == "UI" and res.page_id not in {"", "—", "-"}:
            if not _base_page(res.page_id) or page is None:
                res.issues.append(Issue(cid, "页面编号", "P02", ISS_LEVEL["P02"], f"页面编号 {res.page_id} 不存在", "补充页面表"))
            elif not _page_uncollected(page) and _is_old(page.collected_at if page.collected_at else ""):
                res.issues.append(Issue(cid, "页面编号", "P03", ISS_LEVEL["P03"], f"页面表采集时间 {page.collected_at or '空'} 早于 7 天", "执行前快速重采"))
                seen_pages[res.page_id] = page.collected_at

        page_ready = True
        if res.layer == "UI" and page is not None and _page_uncollected(page):
            page_ready = False
            res.issues.append(Issue(
                cid, "页面编号", "P04", ISS_LEVEL["P04"],
                f"页面 {res.page_id} 尚未采集（URL={page.url or '空'}），无法校验目标可达性与页面对照",
                "按页面采集清单采集后重跑检查"))

        # ---- D 层：前置数据
        data_ids = _split_items(row.get("前置数据"))
        for did in data_ids:
            d = cb.datas.get(did)
            if d is None:
                res.issues.append(Issue(cid, "前置数据", "D01", ISS_LEVEL["D01"], f"前置数据 {did} 不存在", "补充数据表或改为「无」"))
                continue
            if _s(d.get("数据状态")) in {"缺", "已失效"}:
                res.data_missing.append(did)
                res.missing_detail.append({
                    "数据编号": did, "数据状态": _s(d.get("数据状态")),
                    "说明": _s(d.get("说明")),
                })
        if _s(row.get("写操作级别")) in {"写", "删除"} and _s(row.get("恢复动作")) in {"", "—", "-"}:
            res.issues.append(Issue(cid, "恢复动作", "D03", ISS_LEVEL["D03"], "写/删除操作没有恢复动作", "补充恢复动作"))
        if _s(row.get("写操作级别")) == "删除":
            one_off = any(_s(cb.datas.get(d, {}).get("一次性数据")) == "是" for d in data_ids)
            if not one_off:
                res.issues.append(Issue(cid, "前置数据", "D03", ISS_LEVEL["D03"], "删除操作未使用一次性数据", "改用一次性数据"))

        # ---- 能力与层级
        hard_action: List[Dict[str, str]] = []   # 结构性动作缺口：补数据也无法执行
        hard_struct: List[Dict[str, str]] = []   # 目标不可达/控件不支持/断言引用不存在的控件
        soft: List[Dict[str, str]] = []
        missing_targets: List[str] = []
        unsupported: List[str] = []
        unreachable: List[str] = []
        interactive = False

        if res.layer != "UI":
            res.issues.append(Issue(cid, "层级", "C02", ISS_LEVEL["C02"], f"层级为「{res.layer}」，不进 UI 执行器", "转接口/人工层执行"))
        elif page_ready:
            req_text = _s(req.get("需求点")) if req else ""
            if re.search(r"依赖链|回调|幂等|ApprovedEvent", req_text):
                res.issues.append(Issue(cid, "层级", "C02", ISS_LEVEL["C02"],
                                        "需求点描述为后端链路/事件（依赖链/回调/幂等），应走接口测试", "改层级为接口或补接口用例"))

            for text, parsed in steps:
                if not parsed:
                    continue
                kind, args = parsed["kind"], parsed["args"]
                if kind != "open":
                    interactive = True
                if parsed["cap"] == "new_hard":
                    hard_action.append({"kind": "new_action", "problem": f"动作需新增：{parsed['note']}（{text}）"})
                if kind in {"click", "click_row", "click_dialog", "switch_tabs"}:
                    target = args.get("target") or args.get("tab") or ""
                    if kind == "click_dialog":
                        if target not in {"确定", "取消", "确认提交", "确认", "关闭"} and not _contains(corpus, target):
                            missing_targets.append(target)
                    elif not _contains(corpus, target):
                        missing_targets.append(target)
                elif kind == "row_menu":
                    target = args.get("target", "")
                    if not page or not page.has_row_menu:
                        hard_action.append({"kind": "row_menu", "problem": f"行内菜单不存在，无法「{target}」"})
                    elif not _contains(corpus, target):
                        hard_action.append({"kind": "row_menu_item", "problem": f"行内菜单无「{target}」"})
                elif kind == "check_row":
                    if not page or page.checkbox_count <= 0:
                        missing_targets.append("行复选框")
                elif kind in {"fill", "select"}:
                    field = args.get("field", "")
                    if not page or not _field_found(page, field):
                        missing_targets.append(field)
                    elif kind == "select" and _is_multi_select(page, field):
                        unsupported.append(field)
                elif kind == "upload":
                    soft.append({"kind": "verify", "problem": "上传动作未验证"})

            if missing_targets:
                hard_struct.append({"kind": "missing_target", "problem": "步骤目标在页面不可达：" + "、".join(dict.fromkeys(missing_targets))})
            if unsupported:
                hard_struct.append({"kind": "unsupported_control", "problem": "控件类型不支持（多选下拉）：" + "、".join(dict.fromkeys(unsupported))})
            if _s(row.get("写操作级别")) == "删除":
                hard_struct.append({"kind": "destructive", "problem": "删除级操作默认策略拦截（需显式授权）"})

            for text, parsed in expects:
                if not parsed:
                    continue
                cap = parsed["cap"]
                if cap == "new_hard":
                    hard_action.append({"kind": "new_oracle", "problem": f"断言需新增：{parsed['note']}（{text}）"})
                elif cap in {"new_soft", "verify"}:
                    soft.append({"kind": cap, "problem": f"断言待验证：{parsed['note']}（{text}）"})
                elif cap == "nonui":
                    soft.append({"kind": "nonui_assert", "problem": f"非 UI 断言：{text}"})
                if parsed["kind"] == "enabled_false":
                    b = parsed["args"].get("b", "")
                    if not _contains(corpus, b):
                        unreachable.append(f"按钮「{b}」不可点")
            if unreachable:
                hard_struct.append({"kind": "unreachable_assert", "problem": "断言引用了页面不存在的控件：" + "、".join(dict.fromkeys(unreachable))})

            # 环境/Mock 依赖（优先于能力与漂移判定）
            body = _s(row.get("步骤")) + "\n" + _s(row.get("预期"))
            for cond, reason in [
                ("执行脚本「", "需脚本注入本地存储/环境状态"),
                ("显示「审批中」", "依赖 BPM 审批回调（外部系统）"),
                ("显示「已驳回」", "依赖 BPM 驳回/撤回（外部系统）"),
                ("显示「成本模板加载失败」", "需 Mock 模板详情接口报错"),
                ("显示「重试」", "需 Mock 模板详情接口报错"),
            ]:
                if cond in body:
                    res.env_reasons.append(reason)
            for text, parsed in expects:
                if parsed and parsed["kind"] == "download_count" and str(parsed["args"].get("n")) == "0":
                    res.env_reasons.append("需 Mock 下载接口返回错误")
            if res.env_reasons:
                res.issues.append(Issue(cid, "预期", "C03", ISS_LEVEL["C03"], "；".join(dict.fromkeys(res.env_reasons)), "提供 Mock/回调环境后执行"))

        # ---- P01：页面对照（结构性预期；状态参数不一致或数据/环境/能力前提不成立时不做）
        state_ok = _state_known(res.page_id, page)
        p01_blocked = (bool(res.data_missing) or bool(res.env_reasons) or ("权限" in res.title)
                       or bool(hard_action) or bool(missing_targets) or bool(unsupported) or bool(unreachable))
        if res.layer == "UI" and page is not None and page_ready and state_ok and not p01_blocked:
            hits = _page_drift(expects, page, corpus, interactive)
            if hits:
                res.p01_hits = hits
                res.issues.append(Issue(cid, "预期", "P01", ISS_LEVEL["P01"],
                                        "页面对照不一致：" + "、".join(hits), "按需求原文确认；若需求变更则更新用例/页面表",
                                        {"page": res.page_id, "operands": hits}))

        # ---- 状态判定
        res.caps = hard_action + hard_struct + soft
        res.status, res.status_reason = _resolve_status(res, hard_action, hard_struct, soft)
        # D02 只在数据缺失就是主阻塞原因时落错误码，保证「数据问题」计数与清单一一对应；
        # 被非 UI/环境/能力先拦下的行，缺数据记录在 data_missing 中作为附带信息。
        if res.status == "数据问题":
            for m in res.missing_detail:
                res.issues.append(Issue(
                    cid, "前置数据", "D02", ISS_LEVEL["D02"],
                    f"前置数据 {m['数据编号']} 状态为「{m['数据状态']}」：{m['说明']}",
                    "补充数据后再执行；统计上归「数据问题」",
                    {"数据编号": m["数据编号"], "说明": m["说明"]},
                ))
            res.status_reason = _status_reason(res)
        results.append(res)

    # ---- 覆盖 V01
    p0 = _p0_coverage(cb, results)
    report = CheckReport(cb, results, p0, {
        "generated_at": resolver.generated_at,
        "pages": len(resolver.model_pages) if resolver.model_pages else len(cb.pages),
        "source": "page_model.json" if resolver.model_pages else "页面表(casebook)",
    })
    if classified:
        report.comparison = compare_with_manual(report, classified)
    return report


def _contains(corpus: str, text: str) -> bool:
    t = _norm(text)
    return bool(t) and t in corpus


def _field_found(page: PageInfo, field: str) -> bool:
    f = _norm(field)
    if not f:
        return False
    for i in page.inputs:
        label, ph = _norm(i.get("label")), _norm(i.get("placeholder"))
        if f == label or f == ph or (label and f in label) or (ph and f in ph):
            return True
    for s in page.selects:
        label = _norm(s.get("label"))
        if f == label or (label and f in label):
            return True
    for col in page.columns:
        if f == _norm(col):
            return True
    # 表格内字段（如「司机数量(人)」）以表头出现
    return f in _norm(" ".join(page.columns))


def _is_multi_select(page: PageInfo, field: str) -> bool:
    f = _norm(field)
    for s in page.selects:
        label = _norm(s.get("label"))
        control = _norm(s.get("control")).lower()
        if (f == label or (label and f in label)) and (
            "check-select" in control or "multiple" in control
            or str(s.get("multi", "")).lower() in {"true", "1", "yes"}
        ):
            return True
    return False


def _near_variant(corpus: str, text: str) -> bool:
    """页面里存在与断言只差前缀的近义词（如断言「已锁定」，页面只有「未锁定」）。"""
    x = _norm(text)
    if len(x) < 3:
        return False
    core = x[-2:]
    for tok in re.split(r"[\s,，、；;:/()\[\]{}]+", corpus):
        if tok and tok != x and tok.endswith(core) and len(tok) <= len(x) + 1:
            return True
    return False


def _page_drift(expects, page: PageInfo, corpus: str, interactive: bool) -> List[str]:
    hits: List[str] = []
    for text, parsed in expects:
        if not parsed:
            continue
        kind, args = parsed["kind"], parsed["args"]
        if kind == "visible_fields":
            for col in _split_items(args.get("a")):
                if _norm(col) not in _norm(" ".join(page.columns)):
                    hits.append(col)
        elif kind == "visibility_true":
            x = _s(args.get("a"))
            if not x or x in ACTION_VERBS:
                continue
            if _contains(corpus, x):
                continue
            # 有交互步骤时，文案可能是操作后才出现的动态提示；只有页面存在近似反义文案才算漂移
            if interactive and not _near_variant(corpus, x):
                continue
            hits.append(x)
        elif kind in {"field_value", "field_empty", "field_length", "field_readonly"}:
            f = _s(args.get("f"))
            if not _field_found(page, f):
                hits.append(f)
        elif kind == "count_text":
            if str(args.get("n")) == "0" and "共 0 条" not in _norm(corpus):
                hits.append("共 0 条")
        elif kind == "page_readonly":
            if any(b in {"保存", "提交"} for b in page.buttons) and page.kind != "detail":
                hits.append("页面为只读")
    return list(dict.fromkeys(hits))


def _resolve_status(res: RowResult, hard_action: List[dict], hard_struct: List[dict],
                    soft: List[dict]) -> Tuple[str, str]:
    codes = {i.code for i in res.issues}
    if codes & {"F01", "F02", "F03", "F04", "P02", "D01", "D03", "V03"}:
        return "待修改", _status_reason(res)
    if "C02" in codes:
        return "非 UI", _status_reason(res)
    if "P04" in codes:
        return "页面未就绪", _status_reason(res)
    if "C03" in codes:
        return "需环境配合", _status_reason(res)
    if "V02" in codes or "P01" in codes:
        return "需求待确认", _status_reason(res)
    if hard_action:
        return "缺工具能力", "；".join(dict.fromkeys(c["problem"] for c in hard_action))
    if hard_struct and not res.data_missing:
        return "缺工具能力", "；".join(dict.fromkeys(c["problem"] for c in hard_struct))
    if res.data_missing:
        return "数据问题", "D02 缺数据：" + "、".join(res.data_missing)
    if hard_struct:
        return "缺工具能力", "；".join(dict.fromkeys(c["problem"] for c in hard_struct))
    if soft:
        return "缺工具能力", "；".join(dict.fromkeys(c["problem"] for c in soft))
    return "可执行", "通过静态检查，转执行器"


def _p0_coverage(cb: Casebook, rows: List[RowResult]) -> Dict[str, Any]:
    p0_reqs = [rid for rid, r in cb.reqs.items() if _s(r.get("优先级")) == "P0"]
    covered = set()
    for row in cb.rows:
        if _s(row.get("优先级")) == "P0":
            covered.add(_s(row.get("需求编号")))
    missing = [rid for rid in p0_reqs if rid not in covered and _s(cb.reqs[rid].get("暂缓原因")) in {"", "—", "-"}]
    return {
        "total": len(p0_reqs),
        "covered": len([rid for rid in p0_reqs if rid in covered]),
        "missing": missing,
    }


# ---------------------------------------------------------------- 人工清单对比

def compare_with_manual(report: CheckReport, manual: List[Dict[str, Any]]) -> Dict[str, Any]:
    expected: Dict[str, List[str]] = {}
    for m in manual:
        cid = _s(m.get("用例"))
        cat = _s(m.get("分类"))
        if cid:
            expected.setdefault(cid, []).append(cat)
    actual: Dict[str, str] = {}
    for r in report.rows:
        cur = actual.get(r.base_id)
        if cur is None or STATUS_RANK.get(r.status, 99) < STATUS_RANK.get(cur, 99):
            actual[r.base_id] = r.status

    diffs = []
    for cid, cats in sorted(expected.items()):
        cat = cats[0]
        allowed = MANUAL_TO_STATUS.get(cat, set())
        got = actual.get(cid, "缺失")
        ok = got in allowed or CATEGORY_OF_STATUS.get(got) == cat
        if not ok:
            diffs.append({
                "用例": cid, "人工分类": cat,
                "检查状态": got, "检查分类": CATEGORY_OF_STATUS.get(got, got),
            })
    missing_in_manual = sorted(set(actual) - set(expected))
    manual_totals: Dict[str, int] = {}
    for cats in expected.values():
        manual_totals[cats[0]] = manual_totals.get(cats[0], 0) + 1
    return {
        "manual_cases": len(expected),
        "checker_cases": len(actual),
        "manual_totals": manual_totals,
        "checker_totals": report.by_status_cases(),
        "diff_count": len(diffs),
        "diffs": diffs,
        "missing_in_manual": missing_in_manual,
        "passed": len(diffs) <= 2,
    }
