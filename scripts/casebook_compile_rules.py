"""Compile a human case workbook into v2 YAML with deterministic rules.

Usage:
  python scripts/casebook_compile_rules.py --xlsx casebook.xlsx --out compiled/ \
      --report compiled/compile_report.json --min-ui-coverage 0.8
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.rule_case_compiler import compile_workbook  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="规则优先的用例编译（自然语言 → v2 YAML）")
    parser.add_argument("--xlsx", required=True)
    parser.add_argument("--cases-sheet", default="用例")
    parser.add_argument("--pages-sheet", default="页面表")
    parser.add_argument("--out", help="编译产物目录")
    parser.add_argument("--report", help="编译报告 JSON 路径")
    parser.add_argument("--base-url", default="", help="页面表缺失时的回退 URL")
    parser.add_argument("--page", action="append", default=[],
                        help="补充页面映射 NAME=URL，可重复")
    parser.add_argument("--min-ui-coverage", type=float, default=0.0,
                        help="UI 用例编译覆盖率下限，低于则退出码 1")
    args = parser.parse_args()
    overrides = {}
    for item in args.page:
        if "=" not in item:
            parser.error(f"--page 需要 NAME=URL: {item}")
        name, url = item.split("=", 1)
        overrides[name.strip()] = url.strip()
    report = compile_workbook(
        args.xlsx, cases_sheet=args.cases_sheet, pages_sheet=args.pages_sheet,
        out_dir=args.out, fallback_url=args.base_url, page_overrides=overrides,
        report_path=args.report,
        extra_columns={"需求编号": "requirement_ref"})
    summary = {key: report[key] for key in
               ("total", "compiled", "needs_review", "non_ui", "ui_total",
                "ui_coverage", "structured_ratio", "status_counts", "issue_counts")}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out:
        print(f"产物目录: {report.get('out_dir')}")
    if args.report:
        print(f"编译报告: {Path(args.report).resolve()}")
    if report["ui_coverage"] + 1e-9 < args.min_ui_coverage:
        print(f"UI 覆盖率 {report['ui_coverage']:.2%} 低于下限 {args.min_ui_coverage:.2%}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
