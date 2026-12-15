"""UI 即时测试 CLI 薄壳:执行逻辑已下沉到 core/ui_replay.py。

保留本脚本作为命令行入口(``python scripts/ui_test.py`` / ``crosscheck ui-test``),
``run`` 及执行原语从 core 再导出,旧 import 不破。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.ui_replay import (  # noqa: E402,F401  兼容再导出
    _decide_verdict,
    _run_case,
    _unresolved_on_timeout,
    run,
)
from core.ui_exec import (  # noqa: E402,F401  兼容再导出:执行原语
    _evaluate_oracle,
    _execute_structured_action,
    _is_redundant_click,
    _label_locator,
    _normalize_label_text,
    resolve_click_label,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="从用例文件直接执行 UI 测试")
    parser.add_argument("--cases", required=True)
    parser.add_argument("--url", required=True, help="测试环境入口地址")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--session", help="Playwright storageState 登录态文件")
    parser.add_argument("--run-id")
    parser.add_argument("--only", help="只执行指定用例编号，逗号分隔")
    parser.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                        help="写操作默认放开;--no-allow-write 显式关闭")
    parser.add_argument("--read-only", action="store_true",
                        help="显式关闭写操作(等价 --no-allow-write)")
    parser.add_argument("--write-scope", help="写操作安全声明；默认 environment=test + AUTOTEST 标记")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--visual-baselines", help="已审批视觉 baseline 目录")
    parser.add_argument("--visual-threshold", type=float, default=0.0)
    parser.add_argument("--timeout-ms", type=int, default=20000)
    parser.add_argument("--wait-ms", type=int, default=1000)
    args = parser.parse_args()
    report = run(args)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["status"] == "NEEDS_INPUT":
        return 4
    return 1 if any(key in report["counts"] for key in ("FAIL", "ENV_ERROR")) else 0


if __name__ == "__main__":
    raise SystemExit(main())
