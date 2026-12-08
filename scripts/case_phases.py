"""事务阶段的通用执行器：fixture prepare/cleanup 与用例 setup/teardown。

与主用例走同一条链路（materialize → build_plan_from_case → agent_test.run），
阶段默认不带断言，因此以"所有动作都成功"作为完成判定；原始技术状态
（PASSED / INCONCLUSIVE / FAILED）保留在 last_status 里。

fixture 的 prepare/cleanup 结果写入 ``<fixtures>/state/<D>.json``，供幂等判断
与报告审计（测试环境真实写入了什么）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from core.case_execution import build_plan_from_case
from core.case_transaction import parse_phase, plan_phases
from core.data_fixtures import materialize_case
from scripts.agent_test import run as run_agent_test

WRITE_SCOPE = ("测试环境 migou.test.mioffice.cn：仅创建/修改/删除自动化专用测试数据，"
               "运行后清理")

STATE_STATUS = {"setup": "provisioned", "teardown": "cleaned"}


def build_phase_case(steps: list[dict], *, page: str = "", data_id: str = "",
                     phase: str = "setup") -> dict:
    copy = [dict(step) for step in steps]
    if page and not any(step.get("action") == "page" for step in copy):
        copy.insert(0, {"action": "page", "target": page})
    return {
        "case_id": f"{data_id or 'phase'}--{phase}",
        "title": f"{data_id} {phase}".strip(),
        "schema_version": 2,
        "steps": copy,
        "oracles": [],
        # 阶段是显式授权的写操作：setup 创建/修改，teardown 删除。
        "write_risk": "write" if phase in {"setup", "prepare"} else "delete",
    }


def _request(plan, settings: dict, run_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        url=plan.url or "",
        instruction=plan.source_instruction,
        workspace=settings["workspace"],
        role=plan.role or settings["role"],
        session=settings.get("session"),
        risk_policy="authorized_write",
        allow_write=True,
        write_scope=settings.get("write_scope") or WRITE_SCOPE,
        run_id=run_id,
        max_steps=int(settings.get("max_steps") or 30),
        headed=bool(settings.get("headed")),
        no_persist=True,
        no_session_refresh=bool(settings.get("no_session_refresh")),
        interactive_login=False,
        plan=plan,
    )


def _action_name(item: dict) -> str:
    """执行记录的动作名：action 字段可能是字符串或带 action/text 的对象。"""
    action = item.get("action")
    if isinstance(action, dict):
        return str(action.get("action") or action.get("text") or "")
    return str(action or "")


def execute_steps(case: dict, *, settings: dict, run_id: str) -> dict:
    """执行一个阶段用例；返回 status/success/actions/error/missing。"""
    case, resolution = materialize_case(case, settings.get("fixtures") or {})
    if not resolution.ok:
        return {"status": "DATA_MISSING", "success": False,
                "actions": [], "error": "", "missing": resolution.missing,
                "actions_ok": False, "report_dir": ""}
    plan = build_plan_from_case(
        case, risk_policy="authorized_write", allow_write=True,
        write_scope=settings.get("write_scope") or WRITE_SCOPE)
    result = run_agent_test(_request(plan, settings, run_id))
    execution = result.get("execution") or {}
    actions = [item for item in execution.get("actions") or []]
    actions_ok = bool(actions) and all(
        item.get("ok") and not item.get("error") for item in actions)
    status = str(result.get("status") or "")
    success = status == "PASSED" or (status == "INCONCLUSIVE" and actions_ok)
    return {"status": status, "success": success, "actions": actions,
            "actions_ok": actions_ok, "error": str(execution.get("error") or ""),
            "missing": [], "report_dir": str(result.get("report_dir") or "")}


def write_state(fixture_dir: str | Path, data_id: str, *,
                status: str, last_run_id: str, last_status: str,
                actions_ok: bool, last_error: str = "",
                values: dict | None = None) -> Path:
    path = Path(fixture_dir) / "state" / f"{data_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "data_id": data_id,
        "status": status,
        "last_run_id": last_run_id,
        "last_status": last_status,
        "actions_ok": actions_ok,
        "last_error": last_error,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "values": dict(values or {}),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def run_fixture_phase(fixture_dir: str | Path,
                      fixtures: dict[str, dict],
                      fixture_id: str, phase: str, *,
                      settings: dict, run_id: str,
                      values: dict | None = None,
                      force: bool = False) -> dict:
    """按 plan_phases 的决策执行 fixture 的 prepare/cleanup。

    返回事务报告条目：{phase, fixture, skip, reason, ok, status, actions, report_dir}。
    """
    fixture = fixtures.get(fixture_id)
    if fixture is None:
        return {"phase": phase, "fixture": fixture_id, "skip": True,
                "ok": False, "reason": f"fixture 不存在: {fixture_id}"}
    if values:
        # 就地合并，保证后续 materialize 读到覆盖后的值（不能只改局部副本）。
        fixture = fixtures[fixture_id]
        merged = {**(fixture.get("state_values") or fixture.get("values") or {}),
                  **values}
        fixture["values"] = merged
        fixture["state_values"] = merged
    case = {("setup" if phase == "setup" else "teardown"): {
        "fixture": fixture_id, **({"force": True} if force else {})}}
    plan = plan_phases(case, phase, fixtures)[0]
    if plan.skip:
        return {"phase": phase, "fixture": fixture_id, "skip": True,
                "ok": True, "reason": plan.reason, "status": "SKIPPED",
                "actions": [], "actions_ok": False, "missing": [],
                "report_dir": ""}
    phase_case = build_phase_case(
        plan.steps, page=str(fixture.get("page") or ""),
        data_id=fixture_id, phase="prepare" if phase == "setup" else "cleanup")
    result = execute_steps(phase_case, settings={**settings, "fixtures": fixtures},
                           run_id=run_id)
    entry = {"phase": phase, "fixture": fixture_id, "skip": False,
             "ok": bool(result["success"]), "status": result["status"],
             "actions": [_action_name(item) for item in result["actions"]],
             "actions_ok": bool(result["actions_ok"]),
             "missing": result["missing"],
             "report_dir": result.get("report_dir") or "",
             "reason": ("缺少数据：" + ", ".join(result["missing"]))
                       if result["missing"] else ""}
    if result["success"]:
        final_values = dict(fixture.get("state_values")
                            or fixture.get("declared_values")
                            or fixture.get("values") or {})
        state_path = write_state(
            fixture_dir, fixture_id, status=STATE_STATUS[phase],
            last_run_id=run_id, last_status=result["status"],
            actions_ok=result["actions_ok"],
            last_error=result["error"], values=final_values)
        entry["state_file"] = str(state_path)
        # 就地更新内存视图，同轮后续用例能看到最新状态（幂等/清理判断）。
        fixture.update({"status": STATE_STATUS[phase],
                        "state_values": final_values,
                        "state_file": str(state_path)})
    else:
        entry["error"] = (result["error"] or entry["reason"]
                          or f"阶段动作未全部成功（{result['status'] or 'UNKNOWN'}）")
    return entry


def run_inline_phase(case: dict, phase: str, *, settings: dict,
                     run_id: str, page: str = "") -> dict:
    """执行用例内联的 setup/teardown 步骤。"""
    plans = plan_phases(case, phase, settings.get("fixtures") or {})
    plan = plans[0] if plans else None
    if plan is None or plan.source != "inline":
        return {"phase": phase, "source": "inline", "skip": True,
                "ok": True, "reason": "未声明内联步骤", "actions": []}
    phase_case = build_phase_case(plan.steps, page=page,
                                  data_id=str(case.get("case_id") or ""),
                                  phase=phase)
    result = execute_steps(phase_case, settings=settings, run_id=run_id)
    return {"phase": phase, "source": "inline", "skip": False,
            "ok": bool(result["success"]), "status": result["status"],
            "actions": [_action_name(item) for item in result["actions"]],
            "report_dir": result.get("report_dir") or "",
            "reason": "" if result["success"] else (result["error"] or "阶段失败")}


def case_page(case: dict) -> str:
    step = next((item for item in case.get("steps") or []
                 if isinstance(item, dict) and item.get("action") == "page"), None)
    return str(step.get("target") or "") if step else ""


def fixture_ids(case: dict) -> list[str]:
    """用例 setup/teardown 引用的 fixture 编号（去重保序）。"""
    ids: list[str] = []
    for phase in ("setup", "teardown"):
        for spec in parse_phase(case, phase):
            fixture_id = str(spec.get("fixture") or "")
            if fixture_id and fixture_id not in ids:
                ids.append(fixture_id)
    return ids


def run_phase_plans(case: dict, phase: str, *, settings: dict,
                    run_id: str) -> list[dict]:
    """执行某个阶段声明的全部 fixture / 内联步骤。"""
    fixtures = settings.get("fixtures") or {}
    entries: list[dict] = []
    for plan in plan_phases(case, phase, fixtures):
        if plan.source == "fixture":
            entries.append(run_fixture_phase(
                settings.get("fixture_dir") or "cases/fixtures",
                fixtures, plan.fixture_id, phase,
                settings=settings, run_id=f"{run_id}-{phase}"))
        else:
            entries.append(run_inline_phase(
                case, phase, settings=settings, run_id=f"{run_id}-{phase}",
                page=case_page(case)))
    return entries


def cleanup_fixtures(fixture_ids_: list[str], *, settings: dict,
                     run_id: str) -> list[dict]:
    """清理本用例创建的 fixture；没有 cleanup 步骤时记为待人工清理。"""
    fixtures = settings.get("fixtures") or {}
    entries: list[dict] = []
    for fixture_id in fixture_ids_:
        fixture = fixtures.get(fixture_id) or {}
        if not fixture.get("cleanup"):
            entries.append({
                "phase": "teardown", "fixture": fixture_id, "skip": False,
                "ok": False, "status": "NO_CLEANUP", "actions": [],
                "reason": "fixture 未定义 cleanup 步骤，需人工清理",
                "pending": True, "report_dir": "",
            })
            continue
        entries.append(run_fixture_phase(
            settings.get("fixture_dir") or "cases/fixtures",
            fixtures, fixture_id, "teardown", settings=settings,
            run_id=f"{run_id}-teardown"))
    return entries
