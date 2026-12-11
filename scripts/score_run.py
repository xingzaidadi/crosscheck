"""Score a completed case-run directory (summary.json -> run_quality.*)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.run_quality import write_run_quality  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="计算一次 case-run 的运行质量分")
    parser.add_argument("run_dir", help="包含 summary.json 的报告目录")
    parser.add_argument("--json", action="store_true", help="打印完整 JSON")
    args = parser.parse_args()

    directory = Path(args.run_dir)
    if not (directory / "summary.json").is_file():
        print(f"summary.json not found: {directory}", file=sys.stderr)
        return 1
    result = write_run_quality(directory)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"score={result['score']} grade={result['grade']}")
        for dim in result["dimensions"]:
            if dim.get("applicable"):
                print(f"  {dim['name']}: {dim['ratio']:.0%} (weight {dim['weight']:.0%})")
        for item in result.get("penalties") or []:
            print(f"  penalty {item['kind']}: -{item['points']} ({item['count']})")
        for finding in result.get("findings") or []:
            print(f"  - {finding}")
    print(f"json={directory / 'run_quality.json'}")
    print(f"markdown={directory / 'run_quality.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
