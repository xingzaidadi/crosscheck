"""执行 fixture 数据准备 recipe,生成 fixture ledger(R1.2)。

用法:
  python scripts/resolve_fixture_recipes.py --workspace workspace

recipe 配置默认取 <workspace>/config/fixture_recipes.yaml,ledger 输出到
<workspace>/reports/fixture_ledger.json,local_file 夹具落在
<workspace>/reports/fixture_files/(可被 ui_fixture_lifecycle.cleanup_fixtures 清理)。
db_probe 只执行单条只读 SELECT;探测失败/空结果保留 blocked 并写明原因。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.fixture_registry import (  # noqa: E402
    ledger_summary,
    load_recipes,
    recipe_errors,
    resolve_recipes,
    write_ledger,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Resolve fixture data-prep recipes into a ledger")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--recipes", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--run-dir", default="")
    args = parser.parse_args()

    workspace = Path(args.workspace)
    recipes_path = Path(args.recipes) if args.recipes else workspace / "config" / "fixture_recipes.yaml"
    out_path = Path(args.out) if args.out else workspace / "reports" / "fixture_ledger.json"
    run_dir = Path(args.run_dir) if args.run_dir else workspace / "reports" / "fixture_files"

    recipes = load_recipes(recipes_path)
    errors = recipe_errors(recipes)
    if errors:
        print("recipe 配置非法:")
        for item in errors:
            print("  -", item)
        return 2

    ledger = resolve_recipes(recipes, workspace=workspace, run_dir=run_dir)
    write_ledger(ledger, out_path)
    summary = ledger_summary(ledger)
    print(f"ledger -> {out_path}")
    print(f"total={summary['total']} available={summary['available']} blocked={summary['blocked']}")
    for key, entry in ledger["fixtures"].items():
        if entry["status"] == "available":
            detail = f"refs={len(entry.get('refs') or [])}"
            if entry.get("value"):
                detail += f" value={entry['value']}"
        else:
            detail = f"reason={entry.get('reason', '')}"
        print(f"  [{entry['status']:9}] {key}: {detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
