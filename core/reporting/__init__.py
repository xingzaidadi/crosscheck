"""报表门面:调用方从 core.reporting 取,不必记各模块各自导出什么。

内部仍是原来的实现模块;这里只做稳定再导出,后续合并/拆模块时对外接口不变。
"""
from __future__ import annotations

from core.report import build_report  # noqa: F401
from core.reporter import Reporter  # noqa: F401
from core.run_report import render, render_index  # noqa: F401
from core.soak_report import (  # noqa: F401
    BLOCKED,
    INCONCLUSIVE,
    PASS as SOAK_PASS,
    aggregate_soak,
    build_soak_summary,
)
from core.stage_report import STAGES, StageVerdict, render_html, summarize  # noqa: F401
from core.reporting.ui_report import render_summary  # noqa: F401

__all__ = [
    "BLOCKED", "INCONCLUSIVE", "SOAK_PASS", "STAGES", "Reporter", "StageVerdict",
    "aggregate_soak", "build_report", "build_soak_summary", "render", "render_html",
    "render_index", "render_summary", "summarize",
]
