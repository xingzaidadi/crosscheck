"""兼容入口:实现已迁到 ``core.reporting.ui_report``;保留本文件供旧命令与测试使用。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.reporting.ui_report import (  # noqa: E402,F401
    _actual_text,
    _cross_layer_rows,
    _layer_outcome,
    main,
    render_summary,
)

if __name__ == "__main__":
    raise SystemExit(main())
