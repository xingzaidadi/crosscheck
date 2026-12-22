"""Windows 长路径预算:工作区/证据目录离 260 字符上限太近时,开跑前给出可执行提示。

Windows 传统 MAX_PATH = 260。用例执行会把证据落到多层目录:

    <workspace>/reports/agent-tests/<run_id>/evidence/api-bodies/<文件>
    <workspace>/reports/agent-tests/<run_id>/scenarios/<场景>/evidence/api-bodies/<文件>
    <report_dir>/cases/<case_id>/api-bodies/<文件>

目录层级本身不深,但 workspace 选在云盘同步目录、任务产物目录等长前缀下时,
整条路径会越过上限,表现为 OSError/FileNotFoundError [WinError 206]
"文件名或扩展名太长",一整批用例同时 ENV_ERROR,却看不出根因是路径太长。

这里在开跑前做确定性预算检查(只算字符串,不碰磁盘):

  - over:  预计要用的最深路径超过 260,调用方应拒绝执行并给出改法;
  - tight: 距上限 ≤ margin,允许执行,但结果与 stderr 里提示风险;
  - ok:    不做任何事。

非 Windows 平台整套检查是 no-op(始终 ok)。Python 自身可通过注册表开启
长路径支持,但 Playwright/Node 等外部工具仍可能受 260 限制,因此这里按传统
上限做保守检查。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

WINDOWS_MAX_PATH = 260
# 距离上限不足该值时提示(路径还会继续追加文件名,留出余量)。
SAFE_MARGIN = 20
# 真实落盘形态的样本文件名,用来把"目录 + 文件名"一起算进预算。
_EVIDENCE_FILE = "E-001-response.json"
_SCENARIO_PLACEHOLDER = "scenario-" + "x" * 24
_REMEDIATION = ("请把 --workspace(或环境变量 VTA_WORKSPACE)指向更短的目录,"
                "例如 C:\\vta 或 %TEMP%\\vta,然后重跑。")


def _is_windows(platform: str | None = None) -> bool:
    return (platform or os.name) == "nt"


def _entry(label: str, path: str | Path, *, platform: str | None,
           limit: int, margin: int) -> dict:
    text = str(path)
    if not _is_windows(platform):
        status = "ok"
    elif len(text) > limit:
        status = "over"
    elif len(text) > limit - margin:
        status = "tight"
    else:
        status = "ok"
    return {"label": label, "path": text, "length": len(text),
            "limit": limit, "status": status}


def agent_evidence_paths(workspace: str | Path, run_id: str) -> list[Path]:
    """一次 agent 运行会用到的最深证据路径(主流程 + 场景矩阵)。"""
    base = Path(workspace) / "reports" / "agent-tests" / str(run_id)
    return [
        base / "evidence" / "api-bodies" / _EVIDENCE_FILE,
        base / "scenarios" / _SCENARIO_PLACEHOLDER / "evidence" / "api-bodies" / _EVIDENCE_FILE,
    ]


def report_case_evidence_path(report_dir: str | Path, case_id: str) -> Path:
    """报告目录里每条用例的证据落盘路径。"""
    return (Path(report_dir) / "cases" / str(case_id)
            / "api-bodies" / _EVIDENCE_FILE)


def _message(status: str, offenders: list[dict]) -> str:
    if status == "ok" or not offenders:
        return ""
    # 只列与当前结论同级的路径:over 时不把"仅接近上限"的条目混进越线清单。
    subset = [item for item in offenders if item["status"] == status] or offenders
    lines = [
        ("Windows 长路径上限 260 字符，本次运行会越过上限："
         if status == "over" else
         "路径接近 Windows 长路径上限 260 字符，继续加深可能触发 WinError 206：")
    ]
    for item in subset:
        lines.append(f"- {item['label']}：{item['length']}/{item['limit']}"
                     f" → {item['path']}")
    lines.append(_REMEDIATION)
    return "\n".join(lines)


def check_path_budget(workspace: str | Path, *, report_dir: str | Path | None = None,
                      run_ids: Iterable[str] = (), case_ids: Iterable[str] = (),
                      platform: str | None = None, limit: int = WINDOWS_MAX_PATH,
                      margin: int = SAFE_MARGIN) -> dict:
    """估算本次运行最深的工作区/证据路径,返回 ok / tight / over 预算。

    只做字符串长度计算,不读写磁盘,因此可以在建目录、开浏览器之前调用。
    ``platform`` 仅用于测试注入("nt"/"posix"),默认取 ``os.name``。
    """
    entries = [_entry("工作区", workspace, platform=platform, limit=limit, margin=margin)]
    if report_dir is not None:
        entries.append(_entry("报告目录", report_dir, platform=platform,
                              limit=limit, margin=margin))
    for case_id in case_ids:
        if report_dir is None:
            break
        entries.append(_entry(f"报告证据({case_id})",
                              report_case_evidence_path(report_dir, case_id),
                              platform=platform, limit=limit, margin=margin))
    for run_id in run_ids:
        for path in agent_evidence_paths(workspace, run_id):
            entries.append(_entry(f"运行证据({run_id})", path,
                                  platform=platform, limit=limit, margin=margin))
    statuses = {item["status"] for item in entries}
    status = ("over" if "over" in statuses
              else "tight" if "tight" in statuses else "ok")
    offenders = [item for item in entries if item["status"] != "ok"]
    return {
        "schema_version": 1,
        "platform": platform or os.name,
        "limit": limit,
        "margin": margin,
        "status": status,
        "entries": entries,
        "offenders": offenders,
        "message": _message(status, offenders),
    }
