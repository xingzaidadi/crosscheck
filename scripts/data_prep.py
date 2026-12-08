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
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_execution import build_plan_from_case  # noqa: E402
from core.data_fixtures import (  # noqa: E402
    apply_overrides,
    env_overrides,
    load_fixtures,
    materialize_case,
)
from scripts.agent_test import run as run_agent_test  # noqa: E402

WRITE_SCOPE = ("测试环境 migou.test.mioffice.cn：仅创建/修改/删除自动化专用测试数据，"
               "运行后清理")


def _state_path(fixtures_dir: Path, data_id: str) -> Path:
    return fixtures_dir / "state" / f"{data_id}.json"


def _write_state(fixtures_dir: Path, data_id: str, payload: dict) -> Path:
    path = _state_path(fixtures_dir, data_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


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
    page = str(fixture.get("page") or "")
    steps = [dict(item) for item in (fixture.get(phase) or [])]
    if page and not any(step.get("action") == "page" for step in steps):
        steps.insert(0, {"action": "page", "target": page})
    return {"case_id": f"{fixture.get('data_id')}-{phase}",
            "title": str(fixture.get("description") or ""),
            "schema_version": 2, "steps": steps, "oracles": [],
            "write_risk": "write" if phase == "prepare" else "delete"}


def _request(plan, args, run_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        url=plan.url, instruction=plan.source_instruction,
        workspace=str(Path(args.workspace).resolve()), role=args.role,
        session=args.session, risk_policy="authorized_write", allow_write=True,
        write_scope=WRITE_SCOPE, run_id=run_id, max_steps=args.max_steps,
        headed=args.headed, no_persist=True,
        no_session_refresh=args.no_session_refresh, interactive_login=False,
        plan=plan,
    )


def run_phase(args, fixtures: dict, phase: str) -> dict:
    data_id = args.prepare or args.cleanup
    fixture = fixtures.get(data_id)
    if fixture is None:
        return {"status": "NEEDS_INPUT", "message": f"fixture 不存在: {data_id}"}
    actions = fixture.get(phase) or []
    if not actions:
        return {"status": "NEEDS_INPUT",
                "message": f"{data_id} 未定义 {phase} 步骤"
                           + (f"（{fixture.get('blocked_reason')}）"
                              if fixture.get("blocked_reason") else ""),
                "fixture": {k: fixture.get(k) for k in
                            ("data_id", "status", "provider", "blocked_reason")}}
    # --set 在解析前并入 values，造数步骤里的 ${data.D10.org} 才能展开。
    set_values = {}
    for pair in args.set or []:
        if "=" in pair:
            key, value = pair.split("=", 1)
            set_values[key.strip()] = value.strip()
    if set_values:
        fixture = dict(fixture)
        fixture["values"] = {**(fixture.get("values") or {}), **set_values}
    # --set 必须同时作用于 ${data.D10.xxx} 的解析视图，否则计划里仍是旧值。
    effective_fixtures = {**fixtures, data_id: fixture}
    case = _fixture_case(fixture, phase=phase)
    case, resolution = materialize_case(case, effective_fixtures)
    if not resolution.ok:
        return {"status": "DATA_MISSING",
                "message": "造数步骤缺少数据：" + ", ".join(resolution.missing),
                "missing": resolution.missing}
    plan = build_plan_from_case(case, risk_policy="authorized_write",
                                allow_write=True, write_scope=WRITE_SCOPE)
    run_id = f"data_{phase}_{data_id}_{time.strftime('%Y%m%d_%H%M%S')}"
    result = run_agent_test(_request(plan, args, run_id))
    status = str(result.get("status") or "")
    execution = result.get("execution") or {}
    replayed = [item for item in execution.get("actions") or []]
    # 造数/清理没有断言，执行器会给出 INCONCLUSIVE；以"所有动作都成功"作为
    # 造数成功的判定，同时保留原始技术状态。
    actions_ok = bool(replayed) and all(
        item.get("ok") and not item.get("error") for item in replayed)
    succeeded = status == "PASSED" or (status == "INCONCLUSIVE" and actions_ok)
    if not succeeded and not status:
        status = "FAILED"
    state = {
        "data_id": data_id,
        "status": ("provisioned" if phase == "prepare" else "cleaned")
        if succeeded else f"{phase}_failed",
        "last_run_id": run_id,
        "last_status": status,
        "actions_ok": actions_ok,
        "last_error": str(result.get("error") or ""),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "values": dict(fixture.get("values") or {}),
    }
    for pair in args.set or []:
        if "=" in pair:
            key, value = pair.split("=", 1)
            state["values"][key.strip()] = value.strip()
    fixture_dir = Path(args.fixtures or "cases/fixtures")
    if succeeded:
        _write_state(fixture_dir, data_id, state)
    return {"status": status, "success": succeeded, "data_id": data_id, "phase": phase,
            "state": state, "report_dir": result.get("report_dir"),
            "actions": [item.get("action") for item in replayed]}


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
