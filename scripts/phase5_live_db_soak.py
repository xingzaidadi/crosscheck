"""Phase 5 真机 DB 层 soak 入口:3 个测试库 × 20 用例 × 5 次。

默认从 workspace/config/db.yaml 取三个测试库(p2p / ebuy / ebuy_demand)的显式参数建
DbClient,在各自专用表 autotest_soak_rows 上跑 core.live_db_soak.run_live_db_soak:
每轮每用例独立 AUTOTEST_ marker → 白名单写入 → 回读 → 删除 → 轮末残留门禁 0。
报告只含系统名/方言与计数,不含 host、账号、口令。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import db_params  # noqa: E402
from core.live_db_soak import run_live_db_soak  # noqa: E402
from db.client import DbClient  # noqa: E402

DEFAULT_SYSTEMS = ["p2p", "ebuy", "ebuy_demand"]


def build_live_clients(systems: list[str]) -> dict[str, DbClient]:
    """按 db.yaml 的显式参数为每个系统建只读+写 DbClient(配置缺失直接报错)。"""
    clients: dict[str, DbClient] = {}
    missing: list[str] = []
    for name in systems:
        params = db_params(name)
        if not params:
            missing.append(name)
            continue
        clients[name] = DbClient(readonly_params=params, write_params=params)
    if missing:
        raise ValueError(f"db.yaml 缺少系统的连接配置: {missing}")
    return clients


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 5 真机 DB 层 soak:3 系统 × 20 用例 × 5 次")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--systems", default="", help="逗号分隔,默认 p2p,ebuy,ebuy_demand")
    parser.add_argument("--cases-per-system", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--out", default=None)
    parser.add_argument("--json", action="store_true", help="stdout 输出完整报告")
    args = parser.parse_args(argv)
    run_id = args.run_id or f"p5-live-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    systems = [item.strip() for item in args.systems.split(",") if item.strip()] or list(DEFAULT_SYSTEMS)
    if len(systems) != 3:
        print(json.dumps({"error": f"soak 模板固定 3 系统,收到 {len(systems)} 个"},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    clients: dict[str, DbClient] = {}
    try:
        clients = build_live_clients(systems)
        report = run_live_db_soak(run_id, clients=clients, systems=systems,
                                  cases_per_system=args.cases_per_system, rounds=args.rounds)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    finally:
        for client in clients.values():
            try:
                client.close()
            except Exception:  # noqa: BLE001 — 收尾关闭失败不影响报告
                pass
    out = Path(args.out) if args.out else (
        ROOT / "workspace" / "reports" / "phase5-acceptance" / "live-db-soak.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({
            "out": str(out), "passed": report["passed"], "soak_runs": report["soak_runs"],
            "executions": report["executions"],
            "distinct_markers": report["distinct_markers"],
            "residue_total": report["residue_total"],
            "round_residue": [item["residue_count"] for item in report["rounds"]],
        }, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
