"""只读库探库 → query_mapping 草稿(等人工审核)。

用法:
    python scripts/db_probe.py --db ebuy_demand --tables demand_request,demand_request_item \
        --feature 需求管理

产物写到 workspace/knowledge_base/query_mapping/<feature>.draft.json,verify_status=draft;
执行链只认人工审核后的 <feature>.json。连接参数按 db.yaml 的只读 profile 读取,
本脚本不接收、不打印任何口令。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import db_params  # noqa: E402
from core.query_mapping_draft import DRAFT_SUFFIX, draft_query_mapping  # noqa: E402
from core.workspace import set_workspace, workspace_root  # noqa: E402
from db.client import DbClient  # noqa: E402


def probe(db_name: str, tables: list[str], *, feature: str = "",
          max_values: int = 20) -> list[dict]:
    """对每张表生成草稿;返回草稿列表(不落盘)。"""
    params = db_params(db_name)
    if not params:
        raise SystemExit(f"库 {db_name!r} 在 db.yaml 里没有可用的只读连接参数")
    client = DbClient(readonly_params=params)
    drafts: list[dict] = []
    try:
        for table in tables:
            drafts.append(draft_query_mapping(
                client, table, feature=(feature or db_name),
                db_name=db_name, max_values=max_values))
    finally:
        client.close()
    return drafts


def _target_path(outdir: Path, feature: str, table: str, total: int) -> Path:
    stem = feature if total == 1 else f"{feature}.{table}"
    return outdir / f"{stem}{DRAFT_SUFFIX}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读库探库生成 query_mapping 草稿")
    parser.add_argument("--db", required=True, help="db.yaml 里的只读库名")
    parser.add_argument("--tables", required=True, help="逗号分隔的表名")
    parser.add_argument("--feature", default="", help="功能名(默认用库名)")
    parser.add_argument("--workspace", default="", help="workspace 目录")
    parser.add_argument("--max-values", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true", help="只打印草稿,不落盘")
    args = parser.parse_args(argv)
    if args.workspace:
        set_workspace(args.workspace)
    tables = [item.strip() for item in args.tables.split(",") if item.strip()]
    drafts = probe(args.db, tables, feature=args.feature, max_values=args.max_values)
    feature = args.feature or args.db
    if args.dry_run:
        print(json.dumps(drafts, ensure_ascii=False, indent=2))
        return 0
    outdir = workspace_root() / "knowledge_base" / "query_mapping"
    outdir.mkdir(parents=True, exist_ok=True)
    written = []
    for draft in drafts:
        path = _target_path(outdir, feature, draft["table"], len(drafts))
        path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(str(path))
    print(json.dumps({"status": "DRAFTED", "written": written,
                      "needs_review": {d["table"]: d["_needs_review"] for d in drafts}},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
