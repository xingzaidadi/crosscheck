# -*- coding: utf-8 -*-
"""第 6 步：真实文档接入（casebook-intake/v1）。

PRD / 技术方案 / 会议纪要这类长文档不适合直接套用「原始用例 → 需求点」的抽取器：
需求点由抽取 Agent 产出，本模块负责**入库前校验与落盘**，保证：

- 每个需求点都带原文摘录，且摘录能在文档中逐字找到（忽略零宽字符与空白差异）；
- UI 需求必须引用页面表中的页面编号，页面可以尚未采集（URL=待采集）；
- 需求编号/用例编号唯一，数据编号存在且状态合法；
- 输出统一的 casebook 模板（需求点/页面表/数据表/用例/检查结果/词表），
  后续直接交给 casebook-generate 生成用例。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from openpyxl import Workbook, load_workbook

from .casebook import DATA_STATES
from .casebook_extract import REQ_HEADER

RULES_VERSION = "casebook-intake/v1"

PAGE_HEADER = [
    "页面编号", "名称", "URL", "页签", "列名", "按钮", "输入框", "弹框", "提示文案",
    "采集时间", "快照文件", "依赖角色", "入口", "备注",
]
DATA_HEADER = ["数据编号", "说明", "单号 / ID", "业务状态", "数据状态", "可写入",
               "恢复方式", "一次性数据", "负责人", "关联用例", "前置条件"]
CASE_HEADER = ["用例编号", "标题", "需求编号", "优先级", "层级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因", "人工确认",
               "执行结果", "失败归类", "报告链接", "运行编号"]
CHECK_HEADER = ["用例编号", "位置", "错误码", "级别", "问题", "修改建议"]
VOCAB_HEADER = ["类别", "值", "说明", "能力状态"]

PENDING_URLS = {"待采集", "未采集", "待补充", "—", "-", "无"}
MIN_EXCERPT = 4
ZERO_WIDTH = re.compile(r"[​-‏⁠﻿]")


class IntakeError(RuntimeError):
    pass


@dataclass
class IntakeResult:
    workbook_path: str
    document_path: str
    summary: Dict[str, Any] = field(default_factory=dict)
    traceability: Dict[str, Any] = field(default_factory=dict)
    open_questions: List[str] = field(default_factory=list)

    def write_report(self, path: str) -> str:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "rules_version": RULES_VERSION,
            "document": self.document_path,
            "workbook": self.workbook_path,
            "summary": self.summary,
            "traceability": self.traceability,
            "open_questions": self.open_questions,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return path


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _flat(text: str) -> str:
    """逐字比对口径：去掉零宽字符，去掉全部空白。"""
    return re.sub(r"\s+", "", ZERO_WIDTH.sub("", text or ""))


def _docx_text(p: Path) -> str:
    """从 .docx 抽正文:读 word/document.xml,按段落拼 w:t(含表格内段落)。

    只依赖标准库,不引入 python-docx;找不到主文档或文件损坏时抛 IntakeError。
    """
    import xml.etree.ElementTree as ET
    import zipfile

    try:
        with zipfile.ZipFile(p) as zf:
            xml_bytes = zf.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise IntakeError(f"无法解析 Word 文档（{p.name}）：{exc}") from exc
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise IntakeError(f"Word 文档 XML 解析失败（{p.name}）：{exc}") from exc
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines: List[str] = []
    for para in root.iter(f"{ns}p"):
        parts: List[str] = []
        for node in para.iter():
            if node.tag == f"{ns}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{ns}tab":
                parts.append("\t")
            elif node.tag in {f"{ns}br", f"{ns}cr"}:
                parts.append("\n")
        lines.append("".join(parts))
    return "\n".join(lines)


def _load_document(path: Union[str, Path]) -> str:
    p = Path(path)
    if not p.exists():
        raise IntakeError(f"文档不存在：{path}")
    if p.suffix.lower() in {".md", ".txt"}:
        return p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".docx":
        return _docx_text(p)
    raise IntakeError(f"暂不支持的文档格式：{p.suffix}（支持 md/txt/docx）")


def _load_json(path: Union[str, Path]) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise IntakeError(f"抽取结果不存在：{path}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise IntakeError(f"抽取结果不是合法 JSON：{exc}") from exc


def _validate(intake: Dict[str, Any], doc: str) -> Dict[str, Any]:
    pages = [dict(p) for p in intake.get("pages") or []]
    datas = [dict(d) for d in intake.get("datas") or []]
    points = [dict(p) for p in intake.get("points") or []]
    if not points:
        raise IntakeError("抽取结果里没有需求点")

    page_ids = set()
    for p in pages:
        pid = _s(p.get("page_id"))
        if not pid:
            raise IntakeError("页面缺少 page_id")
        if pid in page_ids:
            raise IntakeError(f"页面编号重复：{pid}")
        page_ids.add(pid)
        p["page_id"] = pid
        p["name"] = _s(p.get("name")) or pid
        p["url"] = _s(p.get("url")) or "待采集"

    data_ids = set()
    for d in datas:
        did = _s(d.get("data_id"))
        if not did:
            raise IntakeError("数据缺少 data_id")
        if did in data_ids:
            raise IntakeError(f"数据编号重复：{did}")
        data_ids.add(did)
        d["data_id"] = did
        state = _s(d.get("数据状态")) or "缺"
        if state not in DATA_STATES:
            raise IntakeError(f"数据 {did} 的数据状态「{state}」不在词表 {sorted(DATA_STATES)} 中")
        d["数据状态"] = state

    req_ids, case_ids = set(), set()
    flat_doc = _flat(doc)
    trace = []
    for p in points:
        rid = _s(p.get("req_id"))
        cid = _s(p.get("case_id"))
        if not rid or not cid:
            raise IntakeError("需求点缺少 req_id 或 case_id")
        if rid in req_ids:
            raise IntakeError(f"需求编号重复：{rid}")
        if cid in case_ids:
            raise IntakeError(f"用例编号重复：{cid}")
        req_ids.add(rid)
        case_ids.add(cid)
        excerpt = _s(p.get("excerpt"))
        if len(_flat(excerpt)) < MIN_EXCERPT:
            raise IntakeError(f"{rid} 缺少可追溯的原文摘录（至少 {MIN_EXCERPT} 个字符）")
        ok = _flat(excerpt) in flat_doc
        trace.append({"req_id": rid, "section": _s(p.get("section")), "ok": ok,
                      "excerpt": excerpt})
        if not ok:
            raise IntakeError(
                f"{rid} 的原文摘录未在文档中找到，禁止无来源需求：{excerpt[:60]}")
        layer = _s(p.get("layer")) or "UI"
        if layer not in {"UI", "接口", "数据库", "人工"}:
            raise IntakeError(f"{rid} 的层级「{layer}」不合法")
        page = _s(p.get("page"))
        if layer == "UI" and not page:
            raise IntakeError(f"{rid} 是 UI 需求，必须给出页面编号")
        if page and page_ids and page not in page_ids:
            raise IntakeError(f"{rid} 引用的页面 {page} 不在页面表中")
        p["layer"], p["page"] = layer, page

    return {"pages": pages, "datas": datas, "points": points, "trace": trace}


def _sheet(wb, title, header, rows):
    ws = wb.create_sheet(title)
    ws.append(header)
    for r in rows:
        ws.append(r)


def _write_workbook(path: str, intake: Dict[str, Any], checked: Dict[str, Any],
                    template: Optional[str] = None):
    src = Path(template) if template else None
    if src and src.exists():
        wb = load_workbook(str(src))
        for name in ["需求点", "页面表", "数据表", "用例", "检查结果", "词表"]:
            if name in wb.sheetnames:
                wb.remove(wb[name])
    else:
        wb = Workbook()
        wb.remove(wb.active)

    title = _s((intake.get("source") or {}).get("title")) or Path(str(path)).stem
    req_rows = []
    for p in checked["points"]:
        section = _s(p.get("section"))
        source = _s(p.get("source")) or (f"{title} · {section}" if section else title)
        req_rows.append([_s(p.get("req_id")), _s(p.get("text")), _s(p.get("type")) or "流程",
                         _s(p.get("priority")) or "P1", source, _s(p.get("excerpt")),
                         _s(p.get("conflict")) or "无", _s(p.get("defer")) or "—"])
    _sheet(wb, "需求点", REQ_HEADER, req_rows)

    page_rows = []
    for p in checked["pages"]:
        page_rows.append([p["page_id"], p["name"], p["url"], _s(p.get("tabs")),
                          _s(p.get("columns")), _s(p.get("buttons")), _s(p.get("inputs")),
                          _s(p.get("dialogs")), _s(p.get("hints")), _s(p.get("collected_at")),
                          _s(p.get("snapshot")), _s(p.get("roles")), _s(p.get("entry")),
                          _s(p.get("notes"))])
    _sheet(wb, "页面表", PAGE_HEADER, page_rows)

    data_rows = []
    for d in checked["datas"]:
        data_rows.append([d["data_id"], _s(d.get("说明")), _s(d.get("单号 / ID")),
                          _s(d.get("业务状态")), d["数据状态"], _s(d.get("可写入")),
                          _s(d.get("恢复方式")) or "—", _s(d.get("一次性数据")) or "否",
                          _s(d.get("负责人")), _s(d.get("关联用例")), _s(d.get("前置条件"))])
    _sheet(wb, "数据表", DATA_HEADER, data_rows)
    _sheet(wb, "用例", CASE_HEADER, [])
    _sheet(wb, "检查结果", CHECK_HEADER, [])
    _sheet(wb, "词表", VOCAB_HEADER, [
        ["优先级", "P0", "用例与需求点共用", ""],
        ["", "P1", "", ""], ["", "P2", "", ""],
        ["层级", "UI", "默认", ""], ["", "接口", "", ""], ["", "数据库", "", ""], ["", "人工", "", ""],
        ["写操作级别", "只读", "默认", ""], ["", "写", "", ""], ["", "删除", "", ""],
    ])
    wb.save(str(path))


def build_casebook_from_intake(document: Union[str, Path],
                               intake: Union[str, Path, Dict[str, Any]],
                               out_path: Union[str, Path],
                               template: Optional[str] = None) -> IntakeResult:
    doc = _load_document(document)
    payload = intake if isinstance(intake, dict) else _load_json(intake)
    checked = _validate(payload, doc)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    _write_workbook(str(out_path), payload, checked, template=template)

    points = checked["points"]
    by_section: Dict[str, int] = {}
    for p in points:
        sec = _s(p.get("section")) or "未标注"
        by_section[sec] = by_section.get(sec, 0) + 1
    summary = {
        "rules_version": RULES_VERSION,
        "domain": _s(payload.get("domain")),
        "points": len(points),
        "pages": len(checked["pages"]),
        "pages_pending": sum(1 for p in checked["pages"] if p["url"] in PENDING_URLS),
        "datas": len(checked["datas"]),
        "datas_missing": sum(1 for d in checked["datas"] if d["数据状态"] == "缺"),
        "by_section": dict(sorted(by_section.items())),
        "by_priority": _count(points, "priority"),
        "by_layer": _count(points, "layer"),
    }
    trace = checked["trace"]
    return IntakeResult(
        workbook_path=str(out_path), document_path=str(document), summary=summary,
        traceability={"ok": sum(1 for t in trace if t["ok"]), "total": len(trace),
                      "items": trace},
        open_questions=[_s(x) for x in payload.get("open_questions") or [] if _s(x)],
    )


def _count(items: List[Dict[str, Any]], key: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for x in items:
        v = _s(x.get(key)) or "未标注"
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))
