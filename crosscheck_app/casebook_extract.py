# -*- coding: utf-8 -*-
"""第 5 步：需求点抽取（casebook-extract/v1）。

输入：原始测试用例工作簿（68 条）。
输出：需求点（R-xxx）+ 原文摘录，供 casebook 生成 Agent 使用。

约束（方案 §8.2）：
- 不补充原文没有的需求；
- 每个需求点必须带原文摘录（逐字保留，不改写）；
- 冲突只标注不取舍；无法判断优先级的默认 P1；
- 抽取是确定性的，不调用大模型。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from openpyxl import load_workbook

RULES_VERSION = "casebook-extract/v1"

SOURCE_HEADER = ["用例名称", "用例等级", "所属模块", "标签", "前置条件", "备注",
                 "步骤描述", "预期结果", "编辑模式", "责任人(名称)", "责任人(ID)"]
REQUIRED_COLUMNS = ["用例名称", "用例等级", "所属模块", "标签", "步骤描述", "预期结果"]

REQ_HEADER = ["需求编号", "需求点", "类型", "优先级", "来源文档", "原文摘录", "冲突", "暂缓原因"]

# 与 casebook_68条回填的判定口径一致
TYPE_BY_TAG = {
    "列表页": "流程", "权限": "规则", "URL路由": "规则", "异常处理": "风险",
    "边界条件": "规则", "手工新建": "流程", "编辑页": "流程", "跨境汽运": "流程",
    "子表操作": "流程", "锁定机制": "状态", "编辑状态": "状态", "性能/UI": "规则",
    "公式计算": "规则", "跨表带入": "规则", "状态流转": "状态", "状态控制": "状态",
    "幂等性": "风险", "草稿": "数据", "草稿兼容": "数据", "转办": "流程", "复制": "流程",
    "无需测算": "流程", "删除": "流程", "导入导出": "流程", "接口验证": "数据",
    "数据回填": "数据", "价格库": "数据", "模板链": "状态", "导入": "流程",
    "基础信息": "流程", "手工测算": "流程",
}
TYPE_KEYWORDS = [
    ("接口", "数据"), ("API", "数据"), ("幂等", "风险"), ("异常", "风险"),
    ("失败", "风险"), ("锁定", "状态"), ("状态", "状态"), ("草稿", "数据"),
    ("公式", "规则"), ("带入", "规则"), ("导入", "流程"),
]


class ExtractError(RuntimeError):
    pass


@dataclass
class RequirementPoint:
    req_id: str
    text: str
    type: str
    priority: str
    source: str
    excerpt: str
    conflict: str = "无"
    conflict_detail: str = ""
    defer: str = ""
    case_id: str = ""
    module: str = ""
    tag: str = ""
    source_steps: str = ""
    source_preconditions: str = ""

    def as_row(self) -> List[str]:
        return [self.req_id, self.text, self.type, self.priority, self.source,
                self.excerpt, self.conflict, self.defer]

    def as_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class ExtractResult:
    points: List[RequirementPoint] = field(default_factory=list)
    source_file: str = ""
    summary: Dict[str, Any] = field(default_factory=dict)

    def write_json(self, path: str) -> str:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "rules_version": RULES_VERSION,
            "source_file": self.source_file,
            "summary": self.summary,
            "points": [p.as_dict() for p in self.points],
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return path


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _case_id(name: str) -> str:
    m = re.match(r"^(TC\d+[A-Za-z]?)", name)
    return m.group(1) if m else name.split("-")[0].strip()


def _title(name: str, cid: str) -> str:
    if name.startswith(cid) and "-" in name[len(cid):]:
        return name[len(cid):].lstrip("-").strip()
    parts = name.split("-", 1)
    return parts[1].strip() if len(parts) > 1 else name.strip()


def _classify_type(tag: str, title: str, expected: str) -> str:
    if tag in TYPE_BY_TAG:
        # 模板链里的「导入」类用例仍按流程处理
        if tag == "模板依赖链" and "导入" in title:
            return "流程"
        return TYPE_BY_TAG[tag]
    blob = f"{title} {expected}"
    for kw, tp in TYPE_KEYWORDS:
        if kw in blob:
            return tp
    return "流程"


def load_source_cases(path: str) -> List[Dict[str, str]]:
    p = Path(path)
    if not p.exists():
        raise ExtractError(f"原始用例文件不存在：{path}")
    if p.suffix.lower() == ".json":
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("cases", data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ExtractError("原始用例 JSON 必须是数组或包含 cases 数组")
        return [{k: _s(v) for k, v in r.items()} for r in rows]
    try:
        wb = load_workbook(path, read_only=True)
        ws = wb.worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
    except Exception as exc:
        raise ExtractError(f"读取原始用例失败：{exc}") from exc
    if not rows:
        raise ExtractError("原始用例工作簿为空")
    header = [_s(c) for c in rows[0]]
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ExtractError(f"原始用例缺少列：{'、'.join(missing)}")
    out = []
    for r in rows[1:]:
        if not any(v not in (None, "") for v in r):
            continue
        out.append({h: _s(r[i]) if i < len(r) else "" for i, h in enumerate(header) if h})
    if not out:
        raise ExtractError("原始用例没有数据行")
    return out


def extract_requirements(source_cases: List[Dict[str, str]],
                         page_model: Optional[Dict[str, Any]] = None,
                         source_file: str = "") -> ExtractResult:
    if not source_cases:
        raise ExtractError("没有可抽取的原始用例")
    points: List[RequirementPoint] = []
    for idx, row in enumerate(source_cases, start=1):
        name = _s(row.get("用例名称"))
        if not name:
            raise ExtractError(f"第 {idx} 行缺少用例名称")
        cid = _case_id(name)
        title = _title(name, cid)
        expected = _s(row.get("预期结果"))
        steps = _s(row.get("步骤描述"))
        module = _s(row.get("所属模块"))
        tag = _s(row.get("标签"))
        remark = _s(row.get("备注"))
        text = f"{title}：{_norm_ws(expected)}" if expected else title
        conflict = "无"
        detail = ""
        if "冲突" in remark or "冲突" in expected:
            conflict = "冲突"
            detail = remark or "原文出现「冲突」标记"
        defer = ""
        m = re.search(r"暂缓[：:]\s*(.+)", remark)
        if m:
            defer = m.group(1).strip()
        points.append(RequirementPoint(
            req_id=f"R-{idx:03d}",
            text=text,
            type=_classify_type(tag, title, expected),
            priority=_s(row.get("用例等级")) or "P1",
            source=f"原始用例 {cid}（{module or tag or '未标注模块'}）",
            excerpt=expected,
            conflict=conflict,
            conflict_detail=detail,
            defer=defer,
            case_id=cid,
            module=module,
            tag=tag,
            source_steps=steps,
            source_preconditions=_s(row.get("前置条件")),
        ))

    by_type: Dict[str, int] = {}
    by_priority: Dict[str, int] = {}
    for p in points:
        by_type[p.type] = by_type.get(p.type, 0) + 1
        by_priority[p.priority] = by_priority.get(p.priority, 0) + 1
    summary = {
        "total": len(points),
        "by_type": dict(sorted(by_type.items())),
        "by_priority": dict(sorted(by_priority.items())),
        "conflicts": sum(1 for p in points if p.conflict == "冲突"),
        "with_steps": sum(1 for p in points if p.source_steps),
        "with_excerpt": sum(1 for p in points if p.excerpt),
    }
    return ExtractResult(points=points, source_file=source_file, summary=summary)


def write_requirements(workbook, points: List[RequirementPoint]):
    """把需求点写入工作簿的「需求点」sheet（保留其他 sheet）。"""
    wb = load_workbook(workbook) if isinstance(workbook, (str, Path)) else workbook
    if "需求点" in wb.sheetnames:
        ws = wb["需求点"]
        if ws.max_row > 1:
            ws.delete_rows(2, ws.max_row - 1)
    else:
        ws = wb.create_sheet("需求点", 0)
    for i, h in enumerate(REQ_HEADER, start=1):
        ws.cell(row=1, column=i, value=h)
    for r, p in enumerate(points, start=2):
        for c, v in enumerate(p.as_row(), start=1):
            ws.cell(row=r, column=c, value=v)
    return wb
