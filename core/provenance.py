"""用例来源追踪(provenance):谁生成的、用什么模型、来自源文件哪一行、哪次提交。

每条生成的用例都应带 ``provenance``:
  generated_by : ai | casegen | manual
  model        : AI 通道使用的模型名(非 AI 为空串)
  source_file  : 用例源文件(散文用例表/生成输入)
  source_row   : 源文件行号/序号
  commit       : 生成时代码仓的提交(取不到为空串)
  generated_at : 生成时间(ISO 秒级)
  page_profile : 生成时使用的页模型 site(无则空串)

零业务、确定性:除 generated_at 外不引入随机或环境相关内容。
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any

ALLOWED_GENERATORS = ("ai", "casegen", "manual")


def git_commit(cwd: str | Path | None = None) -> str:
    """返回当前仓库 HEAD 短提交;不可用(非 git/无 git)时返回空串。"""
    target = str(cwd) if cwd is not None else str(Path(__file__).resolve().parent.parent)
    try:
        done = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=target,
                              capture_output=True, text=True, timeout=5)
    except Exception:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def build_provenance(generated_by: str, *, model: str = "", source_file: str = "",
                     source_row: int = 0, commit: str = "", generated_at: str = "",
                     page_profile: str = "") -> dict[str, Any]:
    """构造 provenance 字典;未知 generated_by 直接拒绝。"""
    if generated_by not in ALLOWED_GENERATORS:
        raise ValueError(f"unsupported generated_by: {generated_by!r} "
                         f"(expected one of {ALLOWED_GENERATORS})")
    return {
        "generated_by": generated_by,
        "model": str(model or ""),
        "source_file": str(source_file or ""),
        "source_row": int(source_row or 0),
        "commit": str(commit or ""),
        "generated_at": str(generated_at or time.strftime("%Y-%m-%dT%H:%M:%S")),
        "page_profile": str(page_profile or ""),
    }


def attach_provenance(case: dict[str, Any], provenance: dict[str, Any]) -> dict[str, Any]:
    """把 provenance 挂到用例上并返回同一对象(便于链式调用)。"""
    case["provenance"] = dict(provenance)
    return case
