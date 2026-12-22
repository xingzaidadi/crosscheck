"""crosscheck case-review —— 用例人工复核:接受写回 human_verified,驳回写回 rejected。

  python scripts/case_review.py --cases workspace/cases/generated/cost-baseline \\
    --accept TC01,TC02 --reject TC03 --reviewer alice --note "人工确认"

--cases 可以是目录(读其中 *.yaml)或单个 YAML 文件;--accept/--reject 可重复,
值可以是 case_id 或文件名(不含扩展名)。未被点名的用例保持原样。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_review import review_files  # noqa: E402


def _case_paths(target: str | Path) -> list[Path]:
    path = Path(target)
    if path.is_dir():
        return sorted(item for item in path.glob("*.yaml") if not item.name.startswith("_"))
    if path.is_file():
        return [path]
    raise FileNotFoundError(path)


def run(cases: str | Path, *, accept: list[str] | None = None,
        reject: list[str] | None = None, reviewer: str = "", note: str = "",
        output: str | Path | None = None) -> dict:
    report = review_files(_case_paths(cases), accept=accept or [], reject=reject or [],
                          reviewer=reviewer, note=note)
    if output:
        Path(output).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="用例人工复核:accept → human_verified")
    parser.add_argument("--cases", required=True, help="用例目录或单个 YAML 文件")
    parser.add_argument("--accept", action="append", default=[], help="接受的 case_id(可重复)")
    parser.add_argument("--reject", action="append", default=[], help="驳回的 case_id(可重复)")
    parser.add_argument("--reviewer", default="", help="复核人")
    parser.add_argument("--note", default="", help="复核备注")
    parser.add_argument("--output", help="复核台账 JSON 输出路径")
    args = parser.parse_args()
    if not args.accept and not args.reject:
        print("至少需要 --accept 或 --reject 之一", file=sys.stderr)
        return 2
    report = run(args.cases, accept=args.accept, reject=args.reject,
                 reviewer=args.reviewer, note=args.note, output=args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
