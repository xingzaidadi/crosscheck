"""把散文用例批量生成工具可执行的 v2 用例。

  python scripts/casegen.py \\
    --cases workspace/cases/成本测算·基线测算_测试用例.xlsx \\
    --profile workspace/profiles/migou-cost-baseline.page.yaml \\
    --out workspace/cases/generated/cost-baseline

产物:
  <out>/<case_id>.yaml        结构化用例(executable / blocked_by_data / needs_api / needs_review)
  <out>/_casegen-report.json  逐条状态、问题码、数据缺口与覆盖率台账

退出码:0 表示生成完成(无论是否全部可执行);2 表示输入/页模型错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_source import read_cases  # noqa: E402
from core.casegen import PageProfile, generate_all, report, write_outputs  # noqa: E402
from core.provenance import git_commit  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="散文用例 → 工具可执行的结构化用例")
    parser.add_argument("--cases", required=True, help="xlsx/csv/json 用例文件")
    parser.add_argument("--profile", required=True, help="页面模型 YAML(路由/页签/列名/控件/夹具)")
    parser.add_argument("--out", required=True, help="结构化用例输出目录")
    parser.add_argument("--only", help="只生成指定 case_id,逗号分隔")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    profile = PageProfile.load(args.profile)
    raws = read_cases(args.cases)
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        raws = [raw for raw in raws if raw.case_id in wanted]
    results = generate_all(raws, profile, source_file=str(Path(args.cases)),
                           commit=git_commit(ROOT))
    written = write_outputs(results, args.out)
    summary = report(results)
    if not args.quiet:
        print(json.dumps({
            "total": summary["total"],
            "by_status": summary["by_status"],
            "by_issue": summary["by_issue"],
            "data_blocked": {key: len(value) for key, value in summary["data_blocked"].items()},
            "oracles_total": summary["oracles_total"],
            "strict_oracles_total": summary["strict_oracles_total"],
            "strict_ratio": summary["strict_ratio"],
            "cases_with_strict_oracles": summary["cases_with_strict_oracles"],
            "out": str(Path(args.out).resolve()),
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
