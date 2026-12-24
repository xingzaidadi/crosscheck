"""Validate evidence from three real, unrelated external-system acceptance runs.

Thin CLI wrapper; the mechanism lives in ``core/external_acceptance.py`` so
``core.release_gate`` can reuse ``assess`` without importing ``scripts``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.external_acceptance import assess, validate  # noqa: E402,F401


def main() -> int:
    parser = argparse.ArgumentParser(description="验证三个真实外部系统的验收证据")
    parser.add_argument("manifest")
    args = parser.parse_args()
    result = assess(Path(args.manifest).resolve())
    if not result["passed"]:
        errors = result["errors"]
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
