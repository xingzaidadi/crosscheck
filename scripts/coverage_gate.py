"""按模块覆盖率分线 CLI:读取 coverage json,逐模块对比策略阈值;不达标 exit 2。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.coverage_policy import evaluate, load_policy  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="按模块覆盖率分线校验")
    parser.add_argument("--json", default="coverage.json", help="coverage json 报告路径")
    parser.add_argument("--policy", default=str(ROOT / "tests" / "fixtures" / "coverage_policy.json"),
                        help="分线策略文件")
    parser.add_argument("--output", help="校验报告保存路径")
    args = parser.parse_args()

    try:
        coverage_json = json.loads(Path(args.json).read_text(encoding="utf-8-sig"))
        report = evaluate(coverage_json, load_policy(args.policy))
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
