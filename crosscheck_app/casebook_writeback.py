# -*- coding: utf-8 -*-
"""第 5 步：检查结果与执行结果回写（casebook-writeback/v1）。

回写内容（方案 §8.6）：
- 「用例」sheet：状态/状态原因（来自检查报告）、执行结果、失败归类、报告链接、运行编号；
- 「检查结果」sheet：按检查报告重写；
- 「数据表」sheet：关联用例由「前置数据」反查生成；
- 不动「人工确认」等人工列；重复回写结果一致（幂等）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union

from openpyxl import load_workbook

RULES_VERSION = "casebook-writeback/v1"

CHECK_HEADER = ["用例编号", "位置", "错误码", "级别", "问题", "修改建议"]
ENV_PATTERN = re.compile(r"401|登录失效|登录态|令牌过期|环境|超时|BPM 回调")
TOOL_PATTERN = re.compile(r"断言不支持|断言缺失|缺工具能力|不支持下载|无法断言")


class WritebackError(RuntimeError):
    pass


@dataclass
class WritebackResult:
    out_path: str
    summary: Dict[str, Any] = field(default_factory=dict)
    consistency: Dict[str, Any] = field(default_factory=dict)
    rows: List[Dict[str, Any]] = field(default_factory=list)

    def write_json(self, path: str) -> str:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"rules_version": RULES_VERSION, "summary": self.summary,
                       "consistency": self.consistency}, f, ensure_ascii=False, indent=2)
        return path


def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _base(cid: str) -> str:
    m = re.match(r"^(TC\d+[A-Za-z]?)", cid or "")
    return m.group(1) if m else cid


def _run_base(cid: str) -> str:
    s = _s(cid)
    if s.startswith("V2-"):
        s = s[3:]
    s = re.sub(r"-\d+$", "", s)
    return _base(s)


def _load_run(run: Union[str, Path, Dict[str, Any]]) -> Dict[str, Any]:
    if isinstance(run, dict):
        return run
    p = Path(run)
    if p.is_dir():
        p = p / "summary.json"
    if not p.exists():
        raise WritebackError(f"运行报告不存在：{run}")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def _latest_run(base: str, runs: List[Dict[str, Any]]):
    chosen = None
    for run in runs:
        matched = [c for c in run.get("cases", []) if _run_base(_s(c.get("case_id"))) == base]
        if matched:
            chosen = (run, matched)
    return chosen


def _classify(base: str, status: str, reason: str, attribution: Dict[str, str]) -> str:
    if base in attribution:
        return _s(attribution[base])
    if status == "缺工具能力" or TOOL_PATTERN.search(reason):
        return "工具缺陷"
    if status in {"需环境配合", "非 UI"} or ENV_PATTERN.search(reason):
        return "环境问题"
    if status in {"数据问题", "需求待确认"}:
        return "数据问题"
    return "产品 Bug"


def _check_rows(check_summary: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out = {}
    for row in check_summary.get("rows", []) or []:
        cid = _s(row.get("用例编号"))
        if cid:
            out[cid] = row
    return out


def _issues(check_summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    seen = []
    for row in check_summary.get("rows", []) or []:
        for issue in row.get("issues", []) or []:
            key = (_s(issue.get("用例编号")), _s(issue.get("错误码")), _s(issue.get("位置")), _s(issue.get("问题")))
            if key not in [(_s(x.get("用例编号")), _s(x.get("错误码")), _s(x.get("位置")), _s(x.get("问题"))) for x in seen]:
                seen.append(issue)
    if not seen:
        for key in ("p01_drift", "d02_data_problems", "c01_tool_gaps", "c02_non_ui", "c03_env"):
            for issue in check_summary.get(key, []) or []:
                seen.append(issue)
    return seen


def writeback_casebook(casebook: Union[str, Path], out_path: Union[str, Path],
                       check_summary: Optional[Dict[str, Any]] = None,
                       runs: Optional[Iterable[Union[str, Path, Dict[str, Any]]]] = None,
                       attribution: Optional[Dict[str, str]] = None) -> WritebackResult:
    if not check_summary:
        raise WritebackError("缺少检查报告 check_summary")
    runs = [_load_run(r) for r in (runs or [])]
    attribution = {_s(k): _s(v) for k, v in (attribution or {}).items()}

    wb = load_workbook(str(casebook))
    ws = wb["用例"]
    header = [_s(c.value) for c in ws[1]]
    if not header or header[0] != "用例编号":
        raise WritebackError("「用例」sheet 表头不正确")
    idx = {h: i for i, h in enumerate(header)}
    required = ["用例编号", "前置数据", "状态", "状态原因", "执行结果", "失败归类", "报告链接", "运行编号"]
    missing = [c for c in required if c not in idx]
    if missing:
        raise WritebackError(f"「用例」sheet 缺少列：{'、'.join(missing)}")

    check_by_id = _check_rows(check_summary)
    records: List[Dict[str, Any]] = []
    status_counts: Dict[str, int] = {}
    result_counts = {"通过": 0, "失败": 0, "阻塞": 0}
    failure_counts: Dict[str, int] = {}
    run_ids: List[str] = []

    for r in range(2, ws.max_row + 1):
        cid = _s(ws.cell(row=r, column=idx["用例编号"] + 1).value)
        if not cid:
            continue
        base = _base(cid)
        check = check_by_id.get(cid) or check_by_id.get(base) or {}
        status = _s(check.get("状态"))
        reason = _s(check.get("状态原因"))
        if status:
            ws.cell(row=r, column=idx["状态"] + 1, value=status)
            ws.cell(row=r, column=idx["状态原因"] + 1, value=reason)
            status_counts[status] = status_counts.get(status, 0) + 1

        existing_status = _s(ws.cell(row=r, column=idx["状态"] + 1).value)
        chosen = _latest_run(base, runs)
        result = ""
        failure = ""
        link = ""
        run_id = ""
        if chosen:
            run, matched = chosen
            run_id = _s(run.get("run_id")) or ""
            link = _s(matched[0].get("report_dir")) or run_id
            if all(_s(c.get("verdict")) == "PASS" for c in matched):
                result = "通过"
            else:
                result = "失败"
                failed = next(c for c in matched if _s(c.get("verdict")) != "PASS")
                failure = _classify(base, status or existing_status, _s(failed.get("reason")), attribution)
            if run_id and run_id not in run_ids:
                run_ids.append(run_id)
        else:
            result = "阻塞"
            failure = "未执行" if (status or existing_status) in {"", "可执行"} else f"未执行（{status or existing_status}）"

        result_counts[result] = result_counts.get(result, 0) + 1
        if failure:
            failure_counts[failure] = failure_counts.get(failure, 0) + 1
        ws.cell(row=r, column=idx["执行结果"] + 1, value=result)
        ws.cell(row=r, column=idx["失败归类"] + 1, value=failure)
        ws.cell(row=r, column=idx["报告链接"] + 1, value=link)
        ws.cell(row=r, column=idx["运行编号"] + 1, value=run_id)
        records.append({"用例编号": cid, "状态": status or existing_status,
                        "执行结果": result, "失败归类": failure, "运行编号": run_id})

    # 检查结果 sheet
    if "检查结果" in wb.sheetnames:
        cws = wb["检查结果"]
        if cws.max_row > 1:
            cws.delete_rows(2, cws.max_row - 1)
        for i, h in enumerate(CHECK_HEADER, start=1):
            cws.cell(row=1, column=i, value=h)
        for r, issue in enumerate(_issues(check_summary), start=2):
            vals = [_s(issue.get("用例编号")), _s(issue.get("位置")), _s(issue.get("错误码")),
                    _s(issue.get("级别")), _s(issue.get("问题")),
                    _s(issue.get("修改建议")) or _s(issue.get("建议"))]
            for c, v in enumerate(vals, start=1):
                cws.cell(row=r, column=c, value=v)

    # 数据表：前置数据 → 关联用例
    if "数据表" in wb.sheetnames:
        dws = wb["数据表"]
        dh = [_s(c.value) for c in dws[1]]
        didx = {h: i for i, h in enumerate(dh)}
        if "数据编号" in didx and "关联用例" in didx:
            refs: Dict[str, List[str]] = {}
            for r in range(2, ws.max_row + 1):
                cid = _s(ws.cell(row=r, column=idx["用例编号"] + 1).value)
                data = _s(ws.cell(row=r, column=idx["前置数据"] + 1).value)
                for d in re.split(r"[、,，\s]+", data):
                    if not d or d in {"无", "—", "-"}:
                        continue
                    refs.setdefault(d, [])
                    if cid not in refs[d]:
                        refs[d].append(cid)
            for r in range(2, dws.max_row + 1):
                did = _s(dws.cell(row=r, column=didx["数据编号"] + 1).value)
                if not did:
                    continue
                existing = _s(dws.cell(row=r, column=didx["关联用例"] + 1).value)
                old = [x for x in re.split(r"[、,，\s]+", existing) if re.match(r"^TC\d+[A-Za-z]?$", x)]
                merged = old + [x for x in refs.get(did, []) if x not in old]
                if merged:
                    dws.cell(row=r, column=didx["关联用例"] + 1, value="、".join(merged))

    wb.save(str(out_path))

    summary = {
        "rules_version": RULES_VERSION,
        "rows": len(records),
        "status_counts": dict(sorted(status_counts.items())),
        "result_counts": result_counts,
        "failure_counts": dict(sorted(failure_counts.items())),
        "run_ids": run_ids,
        "issues": len(_issues(check_summary)),
    }
    consistent = all(
        _s(rec["状态"]) == _s((check_by_id.get(rec["用例编号"]) or check_by_id.get(_base(rec["用例编号"])) or {}).get("状态"))
        for rec in records
        if (check_by_id.get(rec["用例编号"]) or check_by_id.get(_base(rec["用例编号"])))
    )
    consistency = {
        "consistent": bool(consistent),
        "rows": len(records),
        "status_counts": summary["status_counts"],
        "check_summary_status_counts": dict(sorted((check_summary.get("by_status") or {}).items())),
    }
    return WritebackResult(out_path=str(out_path), summary=summary,
                           consistency=consistency, rows=records)
