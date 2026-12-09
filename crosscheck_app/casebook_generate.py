# -*- coding: utf-8 -*-
"""第 5 步：用例生成 Agent（casebook-generate/v1）。

输入：需求点（casebook-extract 输出）+ 页面表 + 数据表 + 词表 + Agent 草稿/修复指令。
输出：填好「用例」sheet 的 casebook + 逐轮检查指标 + open_questions。

设计（方案 §8.3）：
- 生成 Agent 只接收需求点、页面表、数据表、词表；
- 文案只能取自页面表；需求与页面不一致时按需求原文写，让检查工具报 P01；
- 自修复只修「待修改」类问题，最多 3 轮；每轮都重新跑确定性检查；
- 转不了的原文不丢弃，进入 open_questions。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union

from openpyxl import load_workbook

from .casebook import BANNED, check_casebook, load_casebook, parse_expect, parse_step
from .casebook_extract import RequirementPoint, write_requirements

RULES_VERSION = "casebook-generate/v1"
HARD_CODES = {"F01", "F02", "F03", "F04", "P02", "D01", "D03", "V03"}

CASE_HEADER = ["用例编号", "标题", "需求编号", "优先级", "层级", "页面编号", "前置数据",
               "写操作级别", "恢复动作", "步骤", "预期", "状态", "状态原因", "人工确认",
               "执行结果", "失败归类", "报告链接", "运行编号"]

# 页面选择的知识表：只放无法由标签规则直接推出的例外
CASE_PAGE = {
    "TC05": "PG04?id=0",
    "TC06": "PG01?tab=manual&pageNum=2&pageSize=10",
    "TC25": "PG03?id=447",
    "TC27": "PG03?id=447",
    "TC28": "PG03?id=447",
    "TC29": "PG02?id=471",
    "TC36": "PG03?id=447",
    "TC37": "PG03?id=447",
    "TC38": "PG02?id=471",
    "TC39": "PG02?id=474",
    "TC40": "PG03?id=447",
    "TC41": "PG01?tab=waiting",
    "TC66": "—",
}
CASE_DATA = {
    "TC06": "D04",
    "TC28": "D05",
    "TC29": "D09",
    "TC36": "D02",
    "TC37": "D16",
    "TC39": "D03",
    "TC41": "D12",
    "TC48": "D03",
    "TC51": "D01",
    "TC55": "D01",
    "TC56": "D01",
    "TC58": "D01",
    "TC59": "D17",
    "TC60": "D01",
    "TC61": "D14",
    "TC66": "D01",
    "TC67": "D15、F01",
}
INTERFACE_TAGS = {"接口验证", "幂等性", "需求触发建单", "数据回填", "价格库"}


class GenerateError(RuntimeError):
    pass


@dataclass
class GenerateOptions:
    out_path: str
    max_rounds: int = 3
    auto_repair: bool = True
    draft: Optional[Dict[str, Any]] = None
    repairs: Optional[Dict[str, Any]] = None
    only: Optional[List[str]] = None
    page_model: Any = None


@dataclass
class GenerateResult:
    workbook_path: str
    rows: List[Dict[str, Any]] = field(default_factory=list)
    rounds: List[Dict[str, Any]] = field(default_factory=list)
    open_questions: List[str] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)
    check_summary: Dict[str, Any] = field(default_factory=dict)

    def write_report(self, path: str) -> str:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "rules_version": RULES_VERSION,
            "workbook": self.workbook_path,
            "summary": self.summary,
            "rounds": self.rounds,
            "open_questions": self.open_questions,
            "check_summary": self.check_summary,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return path


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _lines(text: Any) -> List[str]:
    if isinstance(text, (list, tuple)):
        items = [str(x) for x in text]
    else:
        items = re.split(r"\r?\n", _s(text))
    out = []
    for line in items:
        line = re.sub(r"^\s*\d+[.、]\s*", "", line).strip()
        if line:
            out.append(line)
    return out


def _numbered(lines: Iterable[str]) -> str:
    return "\n".join(f"{i}. {x}" for i, x in enumerate(lines, start=1))


def _req_title(req: Dict[str, Any]) -> str:
    text = _s(req.get("text"))
    return text.split("：", 1)[0].strip() or _s(req.get("case_id"))


def _as_requirements(requirements: Any) -> List[Dict[str, Any]]:
    if requirements is None:
        raise GenerateError("缺少需求点输入")
    if hasattr(requirements, "points"):
        items = [p.as_dict() for p in requirements.points]
    elif isinstance(requirements, dict):
        items = requirements.get("points", [])
    else:
        items = list(requirements)
    out = []
    for item in items:
        if isinstance(item, RequirementPoint):
            out.append(item.as_dict())
        elif isinstance(item, dict):
            out.append(dict(item))
        else:
            raise GenerateError(f"无法识别的需求点类型：{type(item).__name__}")
    for r in out:
        if not _s(r.get("req_id")) or not _s(r.get("case_id")):
            raise GenerateError("需求点缺少 req_id 或 case_id")
    return out


# ---------------------------------------------------------------- 计划

def _layer(req: Dict[str, Any]) -> str:
    tag = _s(req.get("tag"))
    module = _s(req.get("module"))
    blob = f"{req.get('text', '')} {req.get('source_steps', '')}"
    if tag in INTERFACE_TAGS or "API接口" in module:
        return "接口"
    if tag == "模板依赖链" and "导入" not in _req_title(req):
        return "接口"
    if re.search(r"依赖链|回调|幂等|ApprovedEvent", blob) and "导入" not in blob:
        return "接口"
    return "UI"


def _page(req: Dict[str, Any]) -> str:
    cid = _s(req.get("case_id"))
    tag = _s(req.get("tag"))
    module = _s(req.get("module"))
    title = _req_title(req)
    if _layer(req) == "接口":
        return "—"
    if cid in CASE_PAGE:
        return CASE_PAGE[cid]
    if tag in {"需求触发", "跨境汽运", "编辑页"}:
        return "PG03?id=447"
    if tag in {"状态流转", "状态机与审批", "状态控制"}:
        if "可编辑态" in title:
            return "PG02?id=471"
        if "不可提交" in title or "只读" in title:
            return "PG02?id=474"
        if "招采" in title:
            return "PG03?id=447"
        if "废弃" in title:
            return "PG01?tab=waiting"
        return "PG03?id=447"
    if tag in {"锁定机制", "编辑状态"}:
        return "PG03?id=447"
    if tag in {"测算模型", "公式计算", "跨表带入"}:
        return "PG03?id=447"
    if tag == "子表操作":
        return "PG02?id=471"
    if tag in {"草稿", "草稿兼容", "导入导出", "导入", "基础信息", "手工测算"}:
        return "PG02?id=471"
    if tag == "手工新建":
        return "PG01?tab=manual"
    if tag in {"列表页", "权限", "URL路由", "其他操作", "转办", "复制", "无需测算", "删除"} or module.endswith("列表页"):
        if "已完成" in title or tag == "复制":
            return "PG01?tab=completed"
        if tag == "删除":
            return "PG01?tab=manual"
        return "PG01?tab=waiting"
    return "PG01?tab=waiting"


def _data(req: Dict[str, Any]) -> str:
    cid = _s(req.get("case_id"))
    blob = f"{req.get('text', '')} {req.get('source_steps', '')} {req.get('excerpt', '')}"
    if cid in CASE_DATA:
        return CASE_DATA[cid]
    if _layer(req) == "接口":
        if "详情" in blob or "提交" in blob or "模板数据分页" in blob:
            return "D01"
        return "无"
    if _s(req.get("tag")) in {"列表页", "权限", "URL路由"} and not re.search(r"删除|导入|复制|转办|无需测算", blob):
        return "无"
    multi: List[str] = []
    if "多模板" in blob or "多个报价模板" in blob:
        multi.append("D05")
    if "非跨境" in blob:
        multi.append("D06")
    if "无关联模板" in blob or "templates 为空" in blob:
        multi.append("D07")
    if "孤立" in blob or "无有效依赖链" in blob:
        multi.append("D08")
    if "超过40列" in blob or "多列" in blob:
        multi.append("D09")
    if "跨境" in blob:
        multi.append("D10")
    if "招采" in blob:
        multi.append("D11")
    if "废弃" in blob:
        multi.append("D12")
    if "删除" in blob and "手工" in blob:
        multi.append("D13")
    if "转办" in blob or "无需测算" in blob:
        multi.append("D14")
    if "旧数据" in blob:
        multi.append("D15")
    if "审批中" in blob or "已驳回" in blob or "撤回" in blob:
        multi.append("D16")
    if "不同品类" in blob:
        multi.append("D17")
    if "导入" in blob:
        if "部分" in blob:
            multi.append("F02")
        elif "全量不合规" in blob or "格式完全错误" in blob:
            multi.append("F03")
        elif "合规" in blob:
            multi.append("F01")
    if "已完成" in blob or "COMPLETED" in blob:
        multi.append("D03")
    if not multi:
        if "需求触发" in blob or "需求行" in blob:
            multi.append("D02")
        elif re.search(r"手工测算|子表|草稿|基础信息|名称|添加行|暂存|批量删除|数据导出|模板导入", blob):
            multi.append("D01")
    # 去重且保持顺序
    seen = set()
    out = []
    for d in multi:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return "、".join(out) if out else "无"


def _write_level(req: Dict[str, Any]) -> str:
    title = _req_title(req)
    blob = " ".join([title, _s(req.get("source_steps"))])
    blob = blob.replace("未保存", "").replace("不保存", "")
    if re.search(r"删除|作废|废弃|无需测算", title) or re.search(r"点击「删除」|点击「废弃」|点击「无需测算」", blob):
        return "删除"
    if re.search(r"提交|保存|锁定|解锁|导入|上传|复制|转办|创建|驳回|撤回|修改名称|修改测算名称", blob):
        return "写"
    return "只读"


def _recovery(write: str, data: str, req: Dict[str, Any], cb) -> str:
    if write == "只读":
        return "—"
    blob = f"{req.get('text', '')} {req.get('source_steps', '')}"
    ids = [x for x in re.split(r"[、,，\s]+", data) if x and x != "无"]
    if write == "删除":
        if any(_s(cb.datas.get(d, {}).get("一次性数据")) == "是" for d in ids):
            return "一次性数据，无需恢复"
    if "锁定" in blob:
        return "再点击「已锁定」解锁"
    if "导入" in blob or "上传" in blob:
        return "先导出备份，导入后回导原数据"
    if "转办" in blob:
        return "转回原经办人"
    if "复制" in blob or "创建" in blob:
        return "删除新生成单（一次性遗留）"
    for d in ids:
        rec = _s(cb.datas.get(d, {}).get("恢复方式"))
        if rec and rec not in {"—", "-"}:
            return rec
    if "提交" in blob or "审批" in blob or "驳回" in blob or "撤回" in blob:
        return "撤回或产品侧回滚"
    return ""


def _page_columns(cb, page: str) -> List[str]:
    p = cb.pages.get(page) or cb.pages.get(page.split("?")[0])
    return list(p.columns) if p else []


def _translate_steps(req: Dict[str, Any], page: str, layer: str) -> List[str]:
    source = _lines(req.get("source_steps"))
    if layer != "UI":
        return source or ["查看实现"]
    out: List[str] = [f"打开「{page}」"]
    for line in source:
        if re.match(r"^(进入|访问|打开)", line):
            continue
        if "切换" in line and "页签" in line:
            tabs = re.findall(r"「([^」]+)」", line)
            if tabs:
                out.extend(f"切换页签「{t}」" for t in tabs)
                continue
        m = re.match(r"^点击「([^」]+)」", line)
        if m:
            out.append(f"点击「{m.group(1)}」")
            continue
        m = re.match(r"^(?:在)?「?([^」]+?)」?(?:输入框)?(?:中|里)?输入「([^」]*)」", line)
        if m:
            out.append(f"在「{m.group(1).strip()}」输入「{m.group(2)}」")
            continue
        m = re.match(r"^在「([^」]+)」选择「([^」]+)」", line)
        if m:
            out.append(f"在「{m.group(1)}」选择「{m.group(2)}」")
            continue
        if "勾选" in line:
            out.append("勾选第 1 行")
            continue
        if "刷新" in line:
            out.append("刷新页面")
            continue
        if line in {"返回", "点击「返回」"}:
            out.append("返回")
            continue
        # 未识别的原文保留，交给检查器报 F03，再由自修复记录为待人工确认
        out.append(line)
    dedup = []
    for x in out:
        if x not in dedup:
            dedup.append(x)
    return dedup or [f"打开「{page}」"]


def _translate_expects(req: Dict[str, Any], page: str, layer: str, cb) -> List[str]:
    source = _lines(req.get("excerpt"))
    if layer != "UI":
        return source or ["响应包含字段 id"]
    out: List[str] = []
    for line in source:
        if parse_expect(line):
            out.append(line)
            continue
        norm = line.replace("展示", "显示").replace("不显示", "不显示")
        if parse_expect(norm):
            out.append(norm)
            continue
        m = re.match(r"^.*?显示[：:]\s*(.+)$", line)
        if m and ("/" in m.group(1) or "、" in m.group(1)):
            items = [x.strip() for x in re.split(r"[/、，,]", m.group(1)) if x.strip()]
            if len(items) >= 2:
                out.append("列表列为：" + "、".join(items))
                continue
        m = re.match(r"^(?:表格)?展示空数据状态$", line)
        if m:
            out.append("共 0 条")
            continue
        m = re.match(r"^(.+?)为空$", line)
        if m:
            out.append(f"字段「{m.group(1).strip()}」为空")
            continue
        m = re.match(r"^「?([^」]+?)」?按钮不可(?:用|点)$", line)
        if m:
            out.append(f"按钮「{m.group(1).strip()}」不可点")
            continue
        m = re.search(r"URL[^「]*「?([^」]*tab=[^」\s]+)」?", line)
        if m:
            out.append(f"URL 包含「{m.group(1)}」")
            continue
        m = re.search(r"total\s*=\s*0", line)
        if m:
            out.append("共 0 条")
            continue
        if re.search(r"每页\s*(\d+)\s*条", line):
            n = re.search(r"每页\s*(\d+)\s*条", line).group(1)
            out.append(f"每页 {n} 条")
            continue
        m = re.search(r"(?:状态(?:变为|为|更新为)|→)\s*([A-Z_]{3,})", line)
        if m:
            out.append(f"状态为「{m.group(1)}」")
            continue
        # 未识别的原文保留，交给检查器报 F03，再由自修复记录为待人工确认
        out.append(line)
    if not out:
        cols = _page_columns(cb, page)
        out.append(f"显示「{cols[0]}」" if cols else "页面为只读")
    return out


def _plan_row(req: Dict[str, Any], cb, override: Optional[Dict[str, Any]] = None,
              open_q: Optional[List[str]] = None) -> Dict[str, Any]:
    ov = dict(override or {})
    layer = _s(ov.get("layer")) or _layer(req)
    # 显式页面优先:抽取出来的需求点带 page(页面表编号)时,不能被 TCxx 硬编码/标签
    # 推断覆盖,否则 PRD 输入会被塞进与需求无关的页面。
    page = _s(ov.get("page")) or _s(req.get("page")) or _page(req)
    data = _s(ov.get("data")) or _data(req)
    if not _s(ov.get("data")) and data not in {"", "无"}:
        # 启发式推断出的数据编号必须真实存在于数据表,否则会制造「数据不存在」的
        # 硬错误(PRD 接入时按关键词猜出 D16/D02 即属此类)。剔除并记录待确认。
        known = [d for d in re.split(r"[、,，\s]+", data) if d]
        missing = [d for d in known if d not in cb.datas]
        if missing:
            data = "、".join(d for d in known if d in cb.datas) or "无"
            if open_q is not None:
                open_q.append(
                    f"{_s(req.get('case_id'))} 依据关键词推断的前置数据 {'、'.join(missing)} "
                    "不在数据表中,已忽略;如用例确需该数据状态,请补充数据后重生成")
    write = _s(ov.get("write")) or _write_level(req)
    recovery = _s(ov.get("recovery"))
    if not recovery:
        recovery = _recovery(write, data, req, cb)
    steps = ov.get("steps")
    expects = ov.get("expects")
    if expects is None:
        # 兼容用例生成器输出契约里的 expect/expected 写法,避免草稿按键名不符被静默丢弃
        expects = ov.get("expect", ov.get("expected"))
    if steps is None:
        steps = _translate_steps(req, page, layer)
    elif isinstance(steps, str):
        steps = _lines(steps)
    if expects is None:
        expects = _translate_expects(req, page, layer, cb)
    elif isinstance(expects, str):
        expects = _lines(expects)
    row = {
        "用例编号": _s(ov.get("case_id")) or _s(req.get("case_id")),
        "标题": _s(ov.get("title")) or _req_title(req),
        "需求编号": _s(req.get("req_id")),
        "优先级": _s(ov.get("priority")) or _s(req.get("priority")) or "P1",
        "层级": layer,
        "页面编号": page,
        "前置数据": data,
        "写操作级别": write,
        "恢复动作": recovery or "—",
        "步骤": _numbered(steps),
        "预期": _numbered(expects),
        "状态": "",
        "状态原因": "",
        "人工确认": "",
        "执行结果": "",
        "失败归类": "",
        "报告链接": "",
        "运行编号": "",
    }
    return row


def _plan(req: Dict[str, Any], cb, draft: Dict[str, Any],
          open_q: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    cid = _s(req.get("case_id"))
    override = draft.get(cid)
    if override is None:
        return [_plan_row(req, cb, open_q=open_q)]
    if isinstance(override, list):
        out = []
        for i, item in enumerate(override):
            item = dict(item or {})
            if not item.get("case_id"):
                letters = "ABCDEFGH"
                item["case_id"] = f"{cid}{letters[i] if i < len(letters) else i}"
            out.append(_plan_row(req, cb, item, open_q))
        return out
    return [_plan_row(req, cb, dict(override), open_q)]


# ---------------------------------------------------------------- 写回工作簿 / 检查

def _write_use_sheet(path: str, rows: List[Dict[str, Any]]):
    wb = load_workbook(path)
    ws = wb["用例"]
    header = [_s(c.value) for c in ws[1]]
    if not header or header[0] != "用例编号":
        header = CASE_HEADER
        for i, h in enumerate(header, start=1):
            ws.cell(row=1, column=i, value=h)
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)
    for r, row in enumerate(rows, start=2):
        for c, h in enumerate(header, start=1):
            ws.cell(row=r, column=c, value=row.get(h, ""))
    wb.save(path)


def _check(path: str, page_model=None):
    cb = load_casebook(path)
    report = check_casebook(cb, page_model)
    return cb, report


def _row_hard(row) -> List[Any]:
    return [i for i in row.issues if i.code in HARD_CODES]


def _drop_open(lines: List[str], case_id: str, kind: str, open_q: List[str]) -> List[str]:
    kept = []
    for line in lines:
        if kind == "步骤" and parse_step(line) is None:
            open_q.append(f"{case_id} 步骤「{line}」未映射为模板动作，已从生成结果移除，待人工确认")
            continue
        if kind == "步骤" and parse_step(line) and parse_step(line)["cap"] == "nonui":
            open_q.append(f"{case_id} 步骤「{line}」属于非 UI 步骤，已从生成结果移除，待拆到接口层")
            continue
        if kind == "预期" and parse_expect(line) is None:
            open_q.append(f"{case_id} 预期「{line}」未映射为模板句式，已从生成结果移除，待人工确认")
            continue
        if any(b in line for b in BANNED) or re.search(r"等[。；,，\s]", line):
            open_q.append(f"{case_id} {kind}「{line}」含禁用表述，已从生成结果移除，待改写")
            continue
        kept.append(line)
    return kept


def _auto_repair(row: Dict[str, Any], cb, open_q: List[str]) -> bool:
    changed = False
    cid = row["用例编号"]
    if row["层级"] == "UI":
        steps = _drop_open(_lines(row["步骤"]), cid, "步骤", open_q)
        if not steps:
            page = row["页面编号"]
            steps = [f"打开「{page}」"] if page and page != "—" else ["刷新页面"]
        new_steps = _numbered(steps)
        if new_steps != row["步骤"]:
            row["步骤"] = new_steps
            changed = True
        expects = _drop_open(_lines(row["预期"]), cid, "预期", open_q)
        if not expects:
            cols = _page_columns(cb, row["页面编号"])
            expects = [f"显示「{cols[0]}」"] if cols else ["页面为只读"]
        new_expects = _numbered(expects)
        if new_expects != row["预期"]:
            row["预期"] = new_expects
            changed = True
    if row["写操作级别"] in {"写", "删除"} and _s(row.get("恢复动作")) in {"", "—", "-"}:
        req = {"text": row["标题"], "source_steps": row["步骤"]}
        rec = _recovery(row["写操作级别"], row["前置数据"], req, cb)
        if rec:
            row["恢复动作"] = rec
            changed = True
    return changed


def _apply_override(row: Dict[str, Any], ov: Dict[str, Any]):
    for key in ("标题", "优先级", "层级", "页面编号", "前置数据", "写操作级别", "恢复动作"):
        if key in ov and _s(ov.get(key)):
            row[key] = _s(ov.get(key))
    for key, field in (("steps", "步骤"), ("expects", "预期")):
        if key in ov:
            val = ov[key]
            row[field] = _numbered(_lines(val)) if not isinstance(val, str) else _numbered(_lines(val))
    if "case_id" in ov and _s(ov.get("case_id")):
        row["用例编号"] = _s(ov.get("case_id"))


def generate_casebook(casebook: Union[str, Path], requirements: Any,
                      page_model: Any = None,
                      options: Optional[GenerateOptions] = None) -> GenerateResult:
    if options is None:
        raise GenerateError("缺少 GenerateOptions")
    reqs = _as_requirements(requirements)
    if not reqs:
        raise GenerateError("没有可生成的需求点")
    only = set(options.only or [])
    if only:
        reqs = [r for r in reqs if _s(r.get("case_id")) in only]
        if not reqs:
            raise GenerateError("only 过滤后没有需求点")
    out_path = str(options.out_path)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)

    wb = load_workbook(str(casebook))
    points = [RequirementPoint(
        req_id=_s(r.get("req_id")), text=_s(r.get("text")), type=_s(r.get("type")) or "流程",
        priority=_s(r.get("priority")) or "P1", source=_s(r.get("source")),
        excerpt=_s(r.get("excerpt")), conflict=_s(r.get("conflict")) or "无",
        defer=_s(r.get("defer")), case_id=_s(r.get("case_id")), module=_s(r.get("module")),
        tag=_s(r.get("tag")), source_steps=_s(r.get("source_steps")),
        source_preconditions=_s(r.get("source_preconditions")),
    ) for r in reqs]
    write_requirements(wb, points)
    wb.save(out_path)

    cb = load_casebook(out_path)
    draft = options.draft or {}
    open_q: List[str] = []
    rows: List[Dict[str, Any]] = []
    for req in reqs:
        rows.extend(_plan(req, cb, draft, open_q))
    _write_use_sheet(out_path, rows)

    rounds: List[Dict[str, Any]] = []
    cb, report = _check(out_path, page_model)
    rounds.append({
        "round": 1,
        "rows": len(report.rows),
        "hard_errors": report.hard_errors(),
        "fixed": 0,
        "by_status": report.by_status(),
    })
    repaired = 0
    repairs = options.repairs or {}
    for round_no in range(2, max(1, options.max_rounds) + 1):
        if report.hard_errors() == 0:
            break
        changed = 0
        by_id = {r["用例编号"]: r for r in rows}
        for res in report.rows:
            if not _row_hard(res):
                continue
            row = by_id.get(res.case_id)
            if row is None:
                continue
            ov = repairs.get(res.case_id)
            if ov:
                _apply_override(row, ov)
                changed += 1
            elif options.auto_repair:
                if _auto_repair(row, cb, open_q):
                    changed += 1
        repaired += changed
        _write_use_sheet(out_path, rows)
        cb, report = _check(out_path, page_model)
        rounds.append({
            "round": round_no,
            "rows": len(report.rows),
            "hard_errors": report.hard_errors(),
            "fixed": changed,
            "by_status": report.by_status(),
        })
        if changed == 0:
            break

    # 最终回写状态与检查结果
    cb.write_back(report, out_path)
    final_hard = report.hard_errors()
    bad_rows = sum(1 for r in report.rows if _row_hard(r))
    pass_rate = round((len(report.rows) - bad_rows) / len(report.rows), 4) if report.rows else 0.0
    issue_list = [{
        "case_id": i.case_id, "code": i.code, "level": i.level,
        "problem": i.problem, "location": i.location,
    } for i in report.issues()]
    summary = {
        "rules_version": RULES_VERSION,
        "rows": len(report.rows),
        "totals": {"rows": len(report.rows), "cases": len({r.base_id for r in report.rows}),
                   "issues": len(report.issues()), "hard_errors": final_hard},
        "hard_errors": final_hard,
        "pass_rate": pass_rate,
        "by_status": report.by_status(),
        "issues_by_code": report.issues_by_code(),
        "issues": issue_list,
        "rounds": len(rounds),
        "auto_fixed": repaired,
        "open_questions": len(open_q),
        "gate": report.gate(),
    }
    return GenerateResult(
        workbook_path=out_path, rows=rows, rounds=rounds, open_questions=open_q,
        summary=summary, check_summary=_with_rows(report),
    )


def _with_rows(report) -> Dict[str, Any]:
    """summary() 不含逐行明细，这里补上供回写与外部工具消费。"""
    data = report.summary()
    data["rows"] = [{
        "用例编号": r.case_id,
        "状态": r.status,
        "状态原因": r.status_reason,
        "issues": [i.as_dict() for i in r.issues],
    } for r in report.rows]
    return data
