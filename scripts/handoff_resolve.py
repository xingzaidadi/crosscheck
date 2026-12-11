"""手工解除一条 BLOCKED_NEEDS_HUMAN 交接单(留名、可追溯、append-only)。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.circuit_breaker import open_handoffs, resolve_handoff  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="解除一条熔断交接单")
    parser.add_argument("--run-dir", required=True, help="交接单所在运行目录")
    parser.add_argument("--hash", required=True, help="交接单 content_hash(sha256:...)")
    parser.add_argument("--resolved-by", required=True, help="处理人(必填,用于审计)")
    parser.add_argument("--reason", default="", help="处理结论/修复说明")
    args = parser.parse_args()

    try:
        ledger = resolve_handoff(args.run_dir, args.hash,
                                 resolved_by=args.resolved_by, reason=args.reason)
    except ValueError as exc:
        print(json.dumps({"resolved": False, "error": str(exc)}, ensure_ascii=False))
        return 2

    remaining = len(open_handoffs(args.run_dir))
    print(json.dumps({
        "resolved": True,
        "content_hash": args.hash,
        "ledger": str(ledger),
        "open_remaining": remaining,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
