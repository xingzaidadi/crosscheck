# -*- coding: utf-8 -*-
"""从原始测试用例抽取需求点（确定性，不调用大模型）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crosscheck_app.casebook_extract import (  # noqa: E402
    RULES_VERSION, extract_requirements, load_source_cases, write_requirements,
)
from openpyxl import load_workbook  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="原始用例 → 需求点（保留原文摘录）")
    ap.add_argument("--source", required=True, help="原始用例 xlsx/json")
    ap.add_argument("--out-json", help="需求点 JSON 输出")
    ap.add_argument("--casebook", help="写入「需求点」sheet 的 casebook")
    ap.add_argument("--out-xlsx", help="写入后的 casebook 副本（缺省则原地保存）")
    args = ap.parse_args()

    cases = load_source_cases(args.source)
    res = extract_requirements(cases, source_file=args.source)
    if args.out_json:
        res.write_json(args.out_json)
    if args.casebook:
        wb = load_workbook(args.casebook)
        write_requirements(wb, res.points)
        wb.save(args.out_xlsx or args.casebook)

    s = res.summary
    print(f"[extract] {RULES_VERSION} 需求点={s['total']} 冲突={s['conflicts']} "
          f"带原文={s['with_excerpt']} 带步骤={s['with_steps']}")
    print(f"[extract] 类型分布: {json.dumps(s['by_type'], ensure_ascii=False)}")
    print(f"[extract] 优先级分布: {json.dumps(s['by_priority'], ensure_ascii=False)}")
    if args.out_json:
        print(f"[extract] json → {args.out_json}")
    if args.casebook:
        print(f"[extract] casebook → {args.out_xlsx or args.casebook}")


if __name__ == "__main__":
    main()
