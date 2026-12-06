"""新旧输出接口级差分 CLI:解析两棵树,输出稳定差异报告;有差异 exit 2。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.differential import diff  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _load(path: str) -> object:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main() -> int:
    parser = argparse.ArgumentParser(description="比较旧/新输出(JSON)并输出差异报告")
    parser.add_argument("--old", required=True, help="旧实现输出 JSON 文件")
    parser.add_argument("--new", required=True, help="新实现输出 JSON 文件")
    parser.add_argument("--ignore", action="append", default=[],
                        help="忽略的路径,可重复,如 $.request_id 或 $.items[*].updated_at")
    parser.add_argument("--unordered", action="append", default=[],
                        help="按集合比较的列表路径,可重复")
    parser.add_argument("--tolerance", type=float, default=0.0, help="数值绝对容差")
    parser.add_argument("--output", help="差异报告保存路径")
    args = parser.parse_args()

    try:
        report = diff(_load(args.old), _load(args.new),
                      ignore_paths=args.ignore, unordered_paths=args.unordered,
                      tolerance=args.tolerance)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"passed": False, "error": str(exc)}, ensure_ascii=False))
        return 2

    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report = {**report, "output": str(path)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
