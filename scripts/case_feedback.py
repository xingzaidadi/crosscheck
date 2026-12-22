"""crosscheck case-feedback —— 执行失败归因回流到用例 issues。

  python scripts/case_feedback.py --cases workspace/cases/generated/cost-baseline \\
      --run workspace/reports/case-runs/<run-id>/summary.json --out feedback.json

--cases:v2 用例目录或文件(按 case_id 匹配);--run:summary.json 或报告目录;
--out:回流报告 JSON(可选)。失败行按 step/selector/assertion 归因追加到对应用例的
issues(幂等:重复执行不重复追加),未匹配到用例文件的失败行在报告 unmatched 中登记。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_feedback import apply_feedback  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="执行失败归因回流到用例 issues")
    parser.add_argument("--cases", required=True, help="v2 用例目录或文件")
    parser.add_argument("--run", required=True, help="summary.json 或报告目录")
    parser.add_argument("--out", help="回流报告 JSON 输出路径")
    args = parser.parse_args()
    try:
        report = apply_feedback(args.cases, args.run, out=args.out)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps({key: report[key] for key in
                      ("run_id", "total_rows", "failed_rows", "issues_added",
                       "skipped_existing", "updated_cases", "by_code", "unmatched", "out") if key in report},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
