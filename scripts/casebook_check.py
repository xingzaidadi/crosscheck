# -*- coding: utf-8 -*-
"""执行 casebook 静态检查：F/P/D/C/V 规则 + 状态回写 + check_summary.json。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crosscheck_app.casebook import RULES_VERSION, check_casebook, load_casebook, load_page_model  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="casebook 检查工具（确定性规则，不调用大模型）")
    ap.add_argument("--casebook", required=True)
    ap.add_argument("--page-model", help="crawl 生成的 page_model.json；缺省时退回页面表")
    ap.add_argument("--classified", help="人工分类清单（JSON 数组），用于差异对比")
    ap.add_argument("--out-xlsx", help="回写状态后的 casebook 副本")
    ap.add_argument("--out-summary", help="check_summary.json 输出路径")
    ap.add_argument("--strict", action="store_true", help="门禁不通过时返回非 0")
    args = ap.parse_args()

    if not Path(args.casebook).exists():
        raise SystemExit(f"casebook 不存在：{args.casebook}")
    model = None
    if args.page_model:
        if not Path(args.page_model).exists():
            raise SystemExit(f"page_model 不存在：{args.page_model}")
        model = load_page_model(args.page_model)
    classified = None
    if args.classified:
        with open(args.classified, "r", encoding="utf-8") as f:
            classified = json.load(f)

    cb = load_casebook(args.casebook)
    report = check_casebook(cb, model, classified)
    summary = report.summary()

    if args.out_summary:
        Path(args.out_summary).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out_summary, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    if args.out_xlsx:
        Path(args.out_xlsx).parent.mkdir(parents=True, exist_ok=True)
        cb.write_back(report, args.out_xlsx)

    counts = summary["counts"]
    gate = summary["gate"]
    print(f"[check] {RULES_VERSION} 行={summary['totals']['rows']} 用例={summary['totals']['cases']}")
    print(f"[check] P01 需求漂移: {counts['p01_cases']} 个用例 / {counts['p01_operands']} 处  "
          f"→ {', '.join(summary['p01_cases']) or '无'}")
    print(f"[check] D02 数据问题: {counts['data_problem_cases']} 个用例 / {counts['data_problem_rows']} 条"
          f"（D02 命中 {counts['data_problem_hit_cases']} 个用例，部分行因更高优先级状态归入其他分类）"
          f"  → {', '.join(summary['data_problem_cases']) or '无'}")
    print(f"[check] 工具缺口: {counts['tool_gap_cases']} 个用例"
          f"（C01 显式命中 {counts['c01_hit_cases']} 个，其余由能力缺口规则判定）"
          f"  → {', '.join(summary['tool_gap_cases']) or '无'}")
    print(f"[check] C03 环境依赖: {counts['env_cases']} 个用例  "
          f"→ {', '.join(summary['env_cases']) or '无'}")
    print(f"[check] C02 非 UI: {counts['non_ui_cases']} 个用例  "
          f"→ {', '.join(summary['non_ui_cases']) or '无'}")
    print(f"[check] 硬错误={gate['errors']} P0 覆盖={gate['p0_covered']}/{gate['p0_total']} "
          f"冲突={gate['conflicts_open']} 门禁={'通过' if gate['pass'] else '未通过'}")
    if summary.get("comparison"):
        cmp = summary["comparison"]
        print(f"[check] 人工清单对比: 差异 {cmp['diff_count']} 条（阈值 2）"
              f" → {'通过' if cmp['passed'] else '未通过'}")
        for d in cmp["diffs"]:
            print(f"         - {d['用例']}: 人工={d['人工分类']} 检查={d['检查分类']}（{d['检查状态']}）")
    if args.out_summary:
        print(f"[check] summary → {args.out_summary}")
    if args.out_xlsx:
        print(f"[check] casebook → {args.out_xlsx}")

    if args.strict and not gate["pass"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
