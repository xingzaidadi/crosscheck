"""conditional 维度签认:写 release-evidence.yaml 的 dimensions.<name> 并重算 manifest_hash。

用法:
  python scripts/release_signoff.py --manifest examples/release-gate-smoke/release-evidence.yaml \
      --dimension uat --status signed --evidence "docs/uat/2026-12-uat-report.pdf" \
      --signed-by "张三" --note "UAT 已由业务方确认"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.release_signoff import SIGNOFF_STATUSES, SignoffError, signoff_manifest  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="conditional 维度签认：写 release-evidence.yaml 并自动重算 manifest_hash")
    parser.add_argument("--manifest", required=True, help="release-evidence.yaml 路径")
    parser.add_argument("--dimension", required=True,
                        help="conditional 维度名（如 uat / non_functional / business_oracle_signoff）")
    parser.add_argument("--status", choices=list(SIGNOFF_STATUSES), default="signed",
                        help="签认状态（默认 signed）")
    parser.add_argument("--evidence", required=True,
                        help="证据引用（非空：报告路径 / SHA-256 / 链接）")
    parser.add_argument("--signed-by", dest="signed_by", required=True,
                        help="签认人（具体人类负责人；AI 名称会被拒绝）")
    parser.add_argument("--note", default="", help="备注（可选）")
    parser.add_argument("--signed-at", dest="signed_at", default="",
                        help="签认时间 ISO 8601（缺省当前 UTC）")
    parser.add_argument("--dry-run", action="store_true", help="只计算不写回文件")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = signoff_manifest(
            args.manifest, args.dimension, status=args.status, evidence=args.evidence,
            signed_by=args.signed_by, signed_at=args.signed_at, note=args.note,
            write=not args.dry_run)
    except (SignoffError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
