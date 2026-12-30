"""试点验收（pilot）评估 CLI：python scripts/pilot_acceptance.py <manifest.yaml>

pilot 通过只返回 verification_level=pilot，并列出严格 external_pass 还差的项；
退出码 0=试点通过，1=试点未通过。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.pilot_acceptance import assess_pilot  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="试点验收（pilot）manifest 评估")
    parser.add_argument("manifest")
    args = parser.parse_args(argv)
    result = assess_pilot(Path(args.manifest).resolve())
    if not result["passed"]:
        for error in result["errors"]:
            print(f"ERROR: {error}")
        for gap in result.get("strict_external_gaps") or []:
            print(f"GAP(external_pass): {gap}")
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
