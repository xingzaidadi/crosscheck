# -*- coding: utf-8 -*-
"""需求点 + 页面表/数据表/词表 → 生成用例 → 检查 → 自修复（最多 N 轮）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crosscheck_app.casebook import load_page_model  # noqa: E402
from crosscheck_app.casebook_generate import (  # noqa: E402
    GenerateError, GenerateOptions, generate_casebook,
)


def _load_requirements(path: str):
    p = Path(path)
    if p.suffix.lower() == ".json":
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    from openpyxl import load_workbook
    ws = load_workbook(path, read_only=True)["需求点"]
    rows = list(ws.iter_rows(values_only=True))
    header = [str(c) for c in rows[0]]
    return [{h: ("" if v is None else str(v)) for h, v in zip(header, r)} for r in rows[1:] if r and r[0]]


def main():
    ap = argparse.ArgumentParser(description="用例生成 Agent + 自修复闭环")
    ap.add_argument("--casebook", required=True, help="含页面表/数据表/词表的 casebook 模板")
    ap.add_argument("--requirements", required=True, help="需求点 JSON 或含「需求点」sheet 的 xlsx")
    ap.add_argument("--out-xlsx", required=True)
    ap.add_argument("--out-report")
    ap.add_argument("--draft", help="Agent 草稿 JSON（按用例编号）")
    ap.add_argument("--repairs", help="Agent 修复指令 JSON（按用例编号）")
    ap.add_argument("--page-model")
    ap.add_argument("--max-rounds", type=int, default=3)
    ap.add_argument("--no-auto-repair", action="store_true")
    ap.add_argument("--strict", action="store_true", help="硬错误 > 0 时返回非 0")
    args = ap.parse_args()

    draft = json.loads(Path(args.draft).read_text(encoding="utf-8")) if args.draft else None
    repairs = json.loads(Path(args.repairs).read_text(encoding="utf-8")) if args.repairs else None
    model = load_page_model(args.page_model) if args.page_model else None
    opts = GenerateOptions(
        out_path=args.out_xlsx, max_rounds=args.max_rounds,
        auto_repair=not args.no_auto_repair, draft=draft, repairs=repairs,
    )
    try:
        res = generate_casebook(args.casebook, _load_requirements(args.requirements),
                                page_model=model, options=opts)
    except GenerateError as exc:
        raise SystemExit(f"[generate] 失败：{exc}")

    if args.out_report:
        res.write_report(args.out_report)
    s = res.summary
    for r in res.rounds:
        print(f"[generate] 第 {r['round']} 轮 行={r['rows']} 硬错误={r['hard_errors']} 修复={r['fixed']}")
    print(f"[generate] 通过率={s['pass_rate']:.2%} 硬错误={s['hard_errors']} "
          f"待人工确认问题={s['open_questions']} 状态分布={json.dumps(s['by_status'], ensure_ascii=False)}")
    print(f"[generate] casebook → {res.workbook_path}")
    if args.out_report:
        print(f"[generate] report → {args.out_report}")

    if args.strict and s["hard_errors"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
