# -*- coding: utf-8 -*-
"""把检查结果与执行结果回写 casebook（幂等，不动人工列）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crosscheck_app.casebook_writeback import (  # noqa: E402
    RULES_VERSION, WritebackError, writeback_casebook,
)


def main():
    ap = argparse.ArgumentParser(description="检查结果 + 运行结果回写 casebook")
    ap.add_argument("--casebook", required=True)
    ap.add_argument("--out-xlsx", required=True)
    ap.add_argument("--check-summary", required=True)
    ap.add_argument("--run", action="append", default=[], help="运行 summary.json 或目录，可重复")
    ap.add_argument("--attribution", help="失败归因覆盖 JSON：{用例编号: 归类}")
    ap.add_argument("--out-summary")
    ap.add_argument("--strict", action="store_true", help="一致性校验失败时返回非 0")
    args = ap.parse_args()

    with open(args.check_summary, "r", encoding="utf-8") as f:
        check = json.load(f)
    attribution = json.loads(Path(args.attribution).read_text(encoding="utf-8")) if args.attribution else None
    try:
        res = writeback_casebook(args.casebook, args.out_xlsx, check_summary=check,
                                 runs=args.run, attribution=attribution)
    except WritebackError as exc:
        raise SystemExit(f"[writeback] 失败：{exc}")

    if args.out_summary:
        res.write_json(args.out_summary)
    s = res.summary
    print(f"[writeback] {RULES_VERSION} 行={s['rows']} 状态={json.dumps(s['status_counts'], ensure_ascii=False)}")
    print(f"[writeback] 执行结果={json.dumps(s['result_counts'], ensure_ascii=False)} "
          f"失败归类={json.dumps(s['failure_counts'], ensure_ascii=False)}")
    print(f"[writeback] 一致性={'通过' if res.consistency['consistent'] else '未通过'} "
          f"运行编号={', '.join(s['run_ids']) or '无'}")
    print(f"[writeback] casebook → {res.out_path}")
    if args.out_summary:
        print(f"[writeback] summary → {args.out_summary}")

    if args.strict and not res.consistency["consistent"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
