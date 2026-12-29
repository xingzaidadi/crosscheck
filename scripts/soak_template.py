"""soak 模板离线验收:3 系统 × 20 用例 × 5 次,逐轮 AUTOTEST_ 隔离 + 回滚 + 残留门禁。

用本地 sqlite 临时库 + db_seed 读写 recipe + DbWriteGuard 全链路跑模板:
每轮每条用例用 make_round_marker 生成独立 marker → db_seed 造数 + 回读 →
cleanup_seeded 按 marker 删除 → 轮末 scan_residue 必须为 0。

不接外部环境;真实系统上的 3 系统 × 20 用例 × 5 次 soak 属于 Phase 5 外部验收。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.fixture_registry import cleanup_seeded, resolve_recipe  # noqa: E402
from core.residue import scan_residue  # noqa: E402
from core.soak_template import build_soak_matrix, run_template_soak  # noqa: E402
from db.client import DbClient  # noqa: E402

DEFAULT_SYSTEMS = ["system_a", "system_b", "system_c"]


def _init_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, system TEXT, "
        "case_id TEXT, role TEXT, status TEXT, marker TEXT);"
    )
    conn.commit()
    conn.close()


def _seed_recipe(case: dict) -> dict:
    return {
        "kind": "db_seed",
        "db": "aux",
        "table": "orders",
        "allowed_tables": ["orders"],
        "marker_column": "marker",
        "rows": [{"system": case["system"], "case_id": case["case_id"],
                  "role": case["role"], "status": "new", "marker": "{marker}"}],
        "max_rows": 5,
        "ref_column": "case_id",
        "value_column": "id",
    }


def run_offline(run_id: str, *, systems: list[str] | None = None,
                cases_per_system: int = 20, rounds: int = 5,
                workspace: str | None = None) -> dict:
    """在临时 sqlite 库上跑完整模板,返回可落盘的验收报告。"""
    matrix = build_soak_matrix(list(systems or DEFAULT_SYSTEMS),
                               cases_per_system=cases_per_system, rounds=rounds)
    ledgers: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="soak-template-") as tmp:
        db_path = Path(tmp) / "soak.sqlite"
        _init_db(db_path)
        url = f"sqlite:///{db_path.as_posix()}"

        def factory(_workspace=None, _db_name=""):
            return DbClient(dsn_readonly=url, dsn_write=url)

        def prepare(case, marker, round_index):
            entry = resolve_recipe("seed_" + case["case_id"], _seed_recipe(case),
                                   workspace=workspace, db_factory=factory, marker=marker)
            if entry["status"] != "available":
                raise RuntimeError(f"{entry.get('failed_step') or 'seed'}: {entry.get('reason')}")
            ledgers[marker] = entry

        def cleanup(case, marker):
            entry = ledgers.pop(marker, None)
            if entry is None:
                return
            result = cleanup_seeded({"fixtures": {"seed": entry}},
                                    workspace=workspace, db_factory=factory)
            if result["errors"]:
                raise RuntimeError("; ".join(result["errors"]))

        readonly = DbClient(dsn_readonly=url)
        try:
            report = run_template_soak(
                matrix, run_id=run_id, prepare_case=prepare, cleanup_case=cleanup,
                residue_check=lambda: scan_residue(readonly, [("orders", "marker")]))
        finally:
            readonly.close()
    report["generated_at"] = datetime.now().replace(microsecond=0).isoformat()
    report["mode"] = "offline_sqlite_harness"
    report["scope_note"] = ("离线 sqlite 夹具验证模板/轮次隔离/回滚/残留;"
                            "真实系统 3 系统 × 20 用例 × 5 次 soak 属 Phase 5 外部验收")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="soak 模板离线验收:3 系统 × 20 用例 × 5 次")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--systems", default="", help="逗号分隔,默认三个通用系统名")
    parser.add_argument("--cases-per-system", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--out", default=None)
    parser.add_argument("--json", action="store_true", help="stdout 输出完整报告")
    args = parser.parse_args(argv)
    run_id = args.run_id or f"soak-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    systems = [item.strip() for item in args.systems.split(",") if item.strip()] or None
    try:
        report = run_offline(run_id, systems=systems, cases_per_system=args.cases_per_system,
                             rounds=args.rounds)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else (
        ROOT / "workspace" / "reports" / "phase3-acceptance" / "soak-template.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({
            "out": str(out), "passed": report["passed"], "soak_runs": report["soak_runs"],
            "executions": report["executions"], "distinct_markers": report["distinct_markers"],
            "residue_total": report["residue_total"],
            "round_residue": [item["residue_count"] for item in report["rounds"]],
        }, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
