"""唯一标记值:所有造数带 AUTOTEST_ 前缀,用于隔离 + 清理 + diff 排除。"""
from __future__ import annotations

import re
import time

_SLUG_RE = re.compile(r"[^A-Za-z0-9_.:-]+")


def _slug(value: str) -> str:
    """marker 片段只保留 [A-Za-z0-9_.:-],其余折叠成 '-'。"""
    return _SLUG_RE.sub("-", str(value or "")).strip("-")[:80]


def make_marker(case_id: str) -> str:
    """AUTOTEST_{case_id}_{时间戳}。全局唯一,贯穿造数/校验/清理。"""
    return f"AUTOTEST_{case_id}_{int(time.time() * 1000)}"


def run_namespace(run_id: str, round_index: int = 1) -> str:
    """一轮执行的命名空间:AUTOTEST_{run_id}_r{轮次}。每轮/每次 run 互不相同。"""
    if not str(run_id or "").strip():
        raise ValueError("run_id 不能为空")
    round_no = int(round_index)
    if round_no < 1:
        raise ValueError("round_index 必须 ≥1")
    return f"AUTOTEST_{_slug(run_id) or 'run'}_r{round_no}"


def make_round_marker(case_id: str, *, run_id: str, round_index: int = 1) -> str:
    """轮次隔离 marker:run_id + 轮次 + case。--repeat 时每轮数据独立、可逐轮清理。"""
    return f"{run_namespace(run_id, round_index)}_{_slug(case_id) or 'case'}"


def is_marker(value: str) -> bool:
    return isinstance(value, str) and value.startswith("AUTOTEST_")
