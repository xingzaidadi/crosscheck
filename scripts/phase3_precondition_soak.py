"""Phase 3 三.2 验收:20 条 L2/L3 用例自动准备前置 × 5 轮 soak(离线 sqlite 全链路)。

流程:
  workspace 用例目录 → 按复杂度级别选 20 条 L2/L3 → 角色轮转(operator/approver/auditor)
  → 每条用例的前置造数以 capability 契约(db_write + db_verify + delete_by_marker)执行
  → 每轮每用例独立 AUTOTEST_ marker → 轮末残留门禁必须 0
  → 负向演练:写护栏拒绝 / 回读行数不符都要能定位到 capability + failed_action。

不接外部环境;真实 migou 上 20 条用例 × 5 次 soak 属 Phase 5 外部验收。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.precondition_soak import (  # noqa: E402
    PRECONDITION_TABLE,
    assign_roles,
    failure_localization_drill,
    run_precondition_soak,
    select_l2l3_cases,
    summarize_cases,
)
from core.residue import scan_residue  # noqa: E402
from db.client import DbClient  # noqa: E402

DEFAULT_LIMIT = 20
DEFAULT_ROUNDS = 5
DEFAULT_CASE_DIRS = ("cases/migou_v2", "cases/compiled")


def _init_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE precondition_rows (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "case_id TEXT, level TEXT, role TEXT, capability TEXT, status TEXT, marker TEXT);"
    )
    conn.commit()
    conn.close()


def _default_case_dirs(workspace: Path) -> list[Path]:
    return [workspace / rel for rel in DEFAULT_CASE_DIRS]


def _role_summary(rounds: list[dict]) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = {}
    for rnd in rounds or []:
        for item in rnd.get("cases") or []:
            role = str(item.get("role") or "")
            bucket = summary.setdefault(role, {"executions": 0, "passed": 0})
            bucket["executions"] += 1
            if item.get("passed"):
                bucket["passed"] += 1
    return summary


def run_offline(run_id: str, *, case_dirs: list[str | Path] | None = None,
                limit: int = DEFAULT_LIMIT, rounds: int = DEFAULT_ROUNDS,
                workspace: str | Path | None = None) -> dict:
    """在临时 sqlite 库上跑 20 条 L2/L3 用例 × rounds 轮前置自动准备,返回验收报告。"""
    ws = Path(workspace) if workspace else ROOT / "workspace"
    dirs = [Path(p) for p in case_dirs] if case_dirs else _default_case_dirs(ws)
    cases = select_l2l3_cases(dirs, limit=limit)
    if not cases:
        raise ValueError(f"在 {[str(d) for d in dirs]} 未找到 L2/L3 用例")
    cases = assign_roles(cases)
    with tempfile.TemporaryDirectory(prefix="p3-precondition-soak-") as tmp:
        db_path = Path(tmp) / "precondition.sqlite"
        _init_db(db_path)
        url = f"sqlite:///{db_path.as_posix()}"

        def factory(_workspace=None, _db_name=""):
            return DbClient(dsn_readonly=url, dsn_write=url)

        readonly = DbClient(dsn_readonly=url)
        try:
            report = run_precondition_soak(cases, run_id=run_id, rounds=rounds,
                                           factory=factory, readonly=readonly)
            drill = failure_localization_drill(cases[0], run_id=run_id, rounds=rounds,
                                               factory=factory)
            drill_residue = len(scan_residue(readonly, [(PRECONDITION_TABLE, "marker")]))
        finally:
            readonly.close()
    report["selected"] = len(cases)
    report["limit"] = int(limit)
    report["cases"] = [{
        "case_id": c.get("case_id"), "title": c.get("title"), "level": c.get("level"),
        "role": c.get("role"), "capability": c.get("capability"),
        "precondition": c.get("precondition"), "source": c.get("source"),
    } for c in cases]
    report.update(summarize_cases(cases))
    report["role_summary"] = _role_summary(report.get("rounds") or [])
    report["failure_localization"] = drill
    report["drill_residue"] = drill_residue
    report["passed"] = bool(report.get("passed") and drill.get("localized")
                            and drill_residue == 0)
    report["generated_at"] = datetime.now().replace(microsecond=0).isoformat()
    report["mode"] = "offline_sqlite_harness"
    report["scope_note"] = ("离线 sqlite 夹具验证 20 条 L2/L3 用例前置自动准备 / 5 轮残留 0 / "
                            "造数失败定位到 capability / 多角色轮转;真实 migou 20 条用例 × 5 次 "
                            "soak 属 Phase 5 外部验收")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 3:20 条 L2/L3 用例自动准备前置 × 5 轮 soak")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--workspace", default=str(ROOT / "workspace"))
    parser.add_argument("--cases-dir", default="", help="逗号分隔;默认 workspace/cases/migou_v2 + compiled")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS)
    parser.add_argument("--out", default=None)
    parser.add_argument("--json", action="store_true", help="stdout 输出完整报告")
    args = parser.parse_args(argv)
    run_id = args.run_id or f"p3-l2l3-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    workspace = Path(args.workspace)
    dirs = [Path(item.strip()) for item in args.cases_dir.split(",") if item.strip()] or None
    try:
        report = run_offline(run_id, case_dirs=dirs, limit=args.limit, rounds=args.rounds,
                             workspace=workspace)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else (
        workspace / "reports" / "phase3-acceptance" / "l2l3-precondition-soak.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({
            "out": str(out), "passed": report["passed"], "selected": report["selected"],
            "soak_runs": report["soak_runs"], "executions": report["executions"],
            "distinct_markers": report["distinct_markers"],
            "residue_total": report["residue_total"],
            "round_residue": [item["residue_count"] for item in report["rounds"]],
            "levels": report["levels"], "roles": report["roles"],
            "role_summary": report["role_summary"],
            "failure_localization": report["failure_localization"]["localized"],
        }, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
