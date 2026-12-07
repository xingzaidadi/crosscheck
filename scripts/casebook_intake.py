# -*- coding: utf-8 -*-
"""PRD/技术方案/会议纪要抽取结果 → 原文校验 → casebook 模板。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crosscheck_app.doc_intake import (  # noqa: E402
    RULES_VERSION, IntakeError, build_casebook_from_intake,
)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="文档抽取结果入库（原文可追溯校验）")
    ap.add_argument("--document", required=True, help="md/txt 文档")
    ap.add_argument("--intake", required=True, help="抽取 Agent 输出的 JSON")
    ap.add_argument("--out-xlsx", required=True)
    ap.add_argument("--out-report")
    ap.add_argument("--template", help="可选：沿用已有 casebook 的页面/数据/词表")
    args = ap.parse_args()

    try:
        res = build_casebook_from_intake(args.document, args.intake, args.out_xlsx,
                                         template=args.template)
    except IntakeError as exc:
        raise SystemExit(f"[intake] 校验失败：{exc}")
    if args.out_report:
        res.write_report(args.out_report)

    s = res.summary
    print(f"[intake] {RULES_VERSION} 领域={s['domain'] or '未标注'} 需求点={s['points']} "
          f"页面={s['pages']}（待采集 {s['pages_pending']}） 数据={s['datas']}（缺 {s['datas_missing']}）")
    print(f"[intake] 原文可追溯={res.traceability['ok']}/{res.traceability['total']} "
          f"章节={s['by_section']}")
    print(f"[intake] casebook → {res.workbook_path}")
    if args.out_report:
        print(f"[intake] 报告 → {args.out_report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
