# -*- coding: utf-8 -*-
"""把检查后的 casebook 转换为执行器可加载的 v2 YAML。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crosscheck_app.casebook import load_casebook, load_page_model  # noqa: E402
from crosscheck_app.casebook_export import (  # noqa: E402
    RULES_VERSION, ExportError, ExportOptions, export_casebook,
)


def _split_only(values) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out.extend(x.strip() for x in str(value).split(",") if x.strip())
    return out


def main():
    ap = argparse.ArgumentParser(description="casebook → v2 YAML 转换器（不调用大模型）")
    ap.add_argument("--casebook", required=True, help="检查后的 casebook.xlsx")
    ap.add_argument("--page-model", help="crawl 生成的 page_model.json")
    ap.add_argument("--out-dir", required=True, help="v2 YAML 输出目录（teardown 在子目录）")
    ap.add_argument("--base-url", default="https://migou.test.mioffice.cn")
    ap.add_argument("--allow-unconfirmed", action="store_true",
                    help="允许「人工确认」为空的行（「否」仍然拒绝）")
    ap.add_argument("--force", action="store_true", help="忽略状态列强制转换（仍要求人工确认）")
    ap.add_argument("--only", action="append", default=[], help="只转换指定用例编号，可重复或逗号分隔")
    ap.add_argument("--out-report", help="报告路径；缺省写到 <out-dir>/export_report.json")
    ap.add_argument("--strict", action="store_true", help="存在转换错误时返回非 0")
    args = ap.parse_args()

    if not Path(args.casebook).exists():
        raise SystemExit(f"casebook 不存在：{args.casebook}")
    model = None
    if args.page_model:
        if not Path(args.page_model).exists():
            raise SystemExit(f"page_model 不存在：{args.page_model}")
        model = load_page_model(args.page_model)

    cb = load_casebook(args.casebook)
    options = ExportOptions(base_url=args.base_url,
                            allow_unconfirmed=args.allow_unconfirmed,
                            force=args.force,
                            only=_split_only(args.only) or None)
    try:
        result = export_casebook(cb, model, options)
    except ExportError as exc:
        raise SystemExit(f"[export] {exc}")

    out_dir = Path(args.out_dir)
    report = result.write(out_dir)
    if args.out_report:
        report_path = Path(args.out_report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    totals = report["totals"]
    print(f"[export] {RULES_VERSION} 行={totals['rows']} 选中={totals['selected_rows']} "
          f"跳过={totals['skipped_rows']} YAML={totals['exported_cases']} "
          f"teardown={totals['teardown_cases']} 错误行={totals['error_rows']}")
    for item in report["items"]:
        if item["errors"]:
            print(f"[export] 错误 {item['source_id']}: " + "；".join(item["errors"]))
        elif item["open_questions"]:
            print(f"[export] 待确认 {item['source_id']}: " + "；".join(item["open_questions"]))
        if item["manual_teardown"]:
            print(f"[export] 人工恢复 {item['source_id']}: {item['manual_teardown']['reason']}")
    print(f"[export] → {out_dir}")
    if args.strict and not report["gate"]["pass"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
