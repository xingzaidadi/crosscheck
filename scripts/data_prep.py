"""Fixture 数据准备 CLI：按 D 编号造数、清理、查看状态。

用法::

  python scripts/data_prep.py --list
  python scripts/data_prep.py --prepare D10 --set org=集团采购部 --set handler=刘四星 \
      --workspace <workspace> --session <workspace>/.auth/migou.json
  python scripts/data_prep.py --cleanup D10 --set record_id=123 \
      --workspace <workspace> --session <...>

造数使用用例执行器同一条链路（build_plan_from_case + agent_test.run），
写操作遵循测试环境授权：页面仅限 *.test.mioffice.cn，执行记录写入
``<fixtures>/state/<D>.json``（不入库）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.data_fixtures import apply_overrides, env_overrides, load_fixtures  # noqa: E402
from scripts.case_phases import run_fixture_phase, write_state  # noqa: E402

WRITE_SCOPE = ("测试环境 migou.test.mioffice.cn：仅创建/修改/删除自动化专用测试数据，"
               "运行后清理")


def _state_path(fixtures_dir: Path, data_id: str) -> Path:
    return fixtures_dir / "state" / f"{data_id}.json"


def _write_state(fixtures_dir: Path, data_id: str, payload: dict) -> Path:
    return write_state(
        fixtures_dir, data_id,
        status=str(payload.get("status") or ""),
        last_run_id=str(payload.get("last_run_id") or ""),
        last_status=str(payload.get("last_status") or ""),
        actions_ok=bool(payload.get("actions_ok")),
        last_error=str(payload.get("last_error") or ""),
        values=payload.get("values") or {})


def list_fixtures(fixtures: dict[str, dict]) -> dict:
    rows = []
    for data_id in sorted(fixtures):
        item = fixtures[data_id]
        rows.append({
            "data_id": data_id,
            "description": str(item.get("description") or ""),
            "status": str(item.get("status") or ""),
            "write": bool(item.get("write")),
            "one_time": bool(item.get("one_time")),
            "provider": str(item.get("provider") or ""),
            "has_steps": bool(item.get("prepare")),
            "has_cleanup": bool(item.get("cleanup")),
            "blocked_reason": str(item.get("blocked_reason") or ""),
            "values": sorted((item.get("values") or {}).keys()),
        })
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"] or "unknown"] = counts.get(row["status"] or "unknown", 0) + 1
    return {"total": len(rows), "status_counts": counts, "fixtures": rows}


def _fixture_case(fixture: dict, *, phase: str) -> dict:
    """保留的兼容构造：供外部脚本按 fixture 生成阶段用例。"""
    from scripts.case_phases import build_phase_case

    return build_phase_case(fixture.get(phase) or [],
                            page=str(fixture.get("page") or ""),
                            data_id=str(fixture.get("data_id") or ""),
                            phase="prepare" if phase == "prepare" else "cleanup")


def run_phase(args, fixtures: dict, phase: str) -> dict:
    data_id = args.prepare or args.cleanup
    fixture = fixtures.get(data_id)
    if fixture is None:
        return {"status": "NEEDS_INPUT", "message": f"fixture 不存在: {data_id}"}
    if not (fixture.get(phase) or []):
        return {"status": "NEEDS_INPUT",
                "message": f"{data_id} 未定义 {phase} 步骤"
                           + (f"（{fixture.get('blocked_reason')}）"
                              if fixture.get("blocked_reason") else ""),
                "fixture": {k: fixture.get(k) for k in
                            ("data_id", "status", "provider", "blocked_reason")}}
    set_values = {}
    for pair in args.set or []:
        if "=" in pair:
            key, value = pair.split("=", 1)
            set_values[key.strip()] = value.strip()
    settings = {
        "workspace": str(Path(args.workspace).resolve()),
        "session": getattr(args, "session", None),
        "role": args.role,
        "max_steps": args.max_steps,
        "headed": args.headed,
        "no_session_refresh": args.no_session_refresh,
        "write_scope": WRITE_SCOPE,
        "fixtures": fixtures,
    }
    run_id = f"data_{phase}_{data_id}_{time.strftime('%Y%m%d_%H%M%S')}"
    entry = run_fixture_phase(
        Path(args.fixtures or "cases/fixtures"), fixtures, data_id, phase,
        settings=settings, run_id=run_id, values=set_values or None,
        force=bool(getattr(args, "force", False)))
    if entry.get("status") == "DATA_MISSING":
        return {"status": "DATA_MISSING", "success": False,
                "message": "造数步骤缺少数据：" + ", ".join(entry.get("missing") or []),
                "missing": entry.get("missing") or []}
    updated = fixtures.get(data_id) or {}
    merged_values = dict(updated.get("state_values") or updated.get("values") or {})
    if entry.get("skip"):
        final_status = str(updated.get("status") or "skipped")
    elif entry.get("ok"):
        final_status = "provisioned" if phase == "prepare" else "cleaned"
    else:
        final_status = f"{phase}_failed"
    state = {
        "data_id": data_id,
        "status": final_status,
        "last_run_id": run_id,
        "last_status": str(entry.get("status") or ""),
        "actions_ok": bool(entry.get("actions_ok")),
        "last_error": str(entry.get("error") or entry.get("reason") or ""),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "values": merged_values,
    }
    return {"status": str(entry.get("status") or ("SKIPPED" if entry.get("skip")
                                                  else "FAILED")),
            "success": bool(entry.get("ok")),
            "skipped": bool(entry.get("skip")),
            "data_id": data_id, "phase": phase, "state": state,
            "report_dir": entry.get("report_dir"),
            "actions": entry.get("actions") or [],
            "reason": entry.get("reason") or ""}


def main() -> int:
    parser = argparse.ArgumentParser(description="Fixture 造数 / 清理")
    parser.add_argument("--fixtures", help="fixture 目录（默认 cases/fixtures）")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--session")
    parser.add_argument("--role", default="default")
    parser.add_argument("--list", action="store_true", help="列出全部数据定义")
    parser.add_argument("--prepare", help="造数：D 编号")
    parser.add_argument("--cleanup", help="清理：D 编号")
    parser.add_argument("--set", action="append", help="写入 state 的键值对 k=v，可重复")
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--no-session-refresh", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="忽略幂等判定，强制执行该阶段")
    args = parser.parse_args()
    fixture_dir = args.fixtures or str(Path(__file__).resolve().parent.parent
                                       / "cases" / "fixtures")
    args.fixtures = fixture_dir
    fixtures = apply_overrides(load_fixtures(fixture_dir), env_overrides())
    if args.list or not (args.prepare or args.cleanup):
        print(json.dumps(list_fixtures(fixtures), ensure_ascii=False, indent=2))
        return 0
    if args.prepare and args.cleanup:
        parser.error("--prepare 与 --cleanup 不能同时使用")
    phase = "prepare" if args.prepare else "cleanup"
    result = run_phase(args, fixtures, phase)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
