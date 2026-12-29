"""Natural-language autonomous UI testing entrypoint."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.agent_test_intake import AgentTestRequest, build_agent_plan, validate_request  # noqa: E402
from core.api_events import ApiEventCollector  # noqa: E402
from core.layer_assertions import evaluate_api_layer, evaluate_db_layer  # noqa: E402
from core.config import site_credentials  # noqa: E402
from core.login import LoginError, ensure_session, login_preflight  # noqa: E402
from core.session_keepalive import classify_login_wall, remediation_for  # noqa: E402
from core.ui_agent.hardening import find_reusable_asset, harden_run  # noqa: E402
from core.ui_agent.auth import login_signal, wait_for_human_login  # noqa: E402
from core.ui_agent.runtime import AgentRuntime  # noqa: E402
from core.ui_agent.capabilities import (  # noqa: E402
    connector_readiness,
    generate_scenarios,
    scenario_execution_drafts,
    history_summary,
)
from core.ui_agent.connectors import cross_layer_plan, event_readiness  # noqa: E402
from core.workspace import set_workspace  # noqa: E402
from core.path_limits import check_path_budget  # noqa: E402
from core.write_policy import DEFAULT_RISK_POLICY, normalize_write_args  # noqa: E402
from core.write_cleanup import (  # noqa: E402
    marker_for,
    run_with_snapshot_restore,
    substitute_marker_in_actions,
)
from scripts.ui_run import _profile_for_url, _profile_for  # noqa: E402


# 必测场景:这些场景只要被纳入本次运行,其结果就必须参与整体聚合。
# authorized_write 等需显式授权、不自动执行的场景不在必测集内(不跑不记红)。
_REQUIRED_SCENARIO_VERDICT_WEIGHT = {
    "PASSED": 0,
    # 任一必测场景 FAILED → 整体 FAILED(最高优先级)。
    "FAILED": 3,
    "DRAFT_FAILED": 3,
    "ENV_ERROR": 3,
    # 未完成/未判定 → 整体最多 PARTIAL,绝不冒充全量 PASSED。
    "BLOCKED": 2,
    "INCONCLUSIVE": 2,
    "SKIPPED_NEEDS_AUTH": 2,
    "SKIPPED_UNKNOWN_STATE": 2,
    "NOT_RUN": 2,
    "UNKNOWN": 2,
}


def aggregate_scenario_status(scenario_matrix: dict) -> str:
    """把逐场景 verdict 聚合成整体状态(确定性、纯函数)。

    铁律『聚合不漏』:
      - 任一必测场景 FAILED/DRAFT_FAILED/ENV_ERROR → 整体 FAILED。
      - 否则任一必测场景 BLOCKED/INCONCLUSIVE/SKIPPED_*/NOT_RUN → 整体 PARTIAL(禁止 PASSED)。
      - 全部必测场景 PASSED 且至少有一条 → 整体 PASSED。
      - 没有任何场景可聚合 → INCONCLUSIVE(不无依据判绿)。

    主流程结果单独保留在 happy_path_status,不与整体混同。
    """
    rows = (scenario_matrix or {}).get("scenarios") or []
    if not rows:
        return "INCONCLUSIVE"
    worst = 0
    counted = 0
    for row in rows:
        verdict = str(row.get("verdict") or "UNKNOWN")
        weight = _REQUIRED_SCENARIO_VERDICT_WEIGHT.get(verdict, 2)
        worst = max(worst, weight)
        counted += 1
    if counted == 0:
        return "INCONCLUSIVE"
    if worst >= 3:
        return "FAILED"
    if worst == 2:
        return "PARTIAL"
    return "PASSED"


def _resolve_session(workspace: Path, explicit: str, profile) -> dict:
    """缺陷6:按优先级自动发现登录态,返回 {session, source}。

    优先级(高→低):
      1. --session 显式指定且文件存在     → source="explicit"
      2. 站点档案的 .auth/<site>.json      → source="profile_auth"
      3. 工作区 .auth/discovered-session.json(上次人工接管后沉淀) → source="discovered"
      4. 都没有                             → source="none"(session="")

    诚实:只认**真实存在**的 session 文件;discovered-session.json 此前只写不读,
    导致人工登录一次后续仍反复要求登录——这里补上回读。不伪造、不猜路径。
    """
    if explicit and Path(explicit).is_file():
        return {"session": explicit, "source": "explicit"}
    if profile is not None:
        profile_session = getattr(profile, "session_file", None)
        profile_session = profile_session() if callable(profile_session) else profile_session
        if profile_session and Path(profile_session).is_file():
            return {"session": str(profile_session), "source": "profile_auth"}
    discovered = workspace / ".auth" / "discovered-session.json"
    if discovered.is_file():
        return {"session": str(discovered), "source": "discovered"}
    return {"session": "", "source": "none"}


def _summarize_planning_source(execution: dict) -> dict:
    """缺陷6:如实汇报本次规划用了什么来源(确定性 vs 插件/LLM),不含糊其辞。

    默认无 LLM:规划是确定性/同义/子串匹配。若 workspace 注册了 ui_planner 插件(可接 LLM),
    其决策会在步骤里标 source="provider"。这里统计各来源步数,给出 provider_used 布尔,
    让报告读者清楚"这条 PASS 是规则判的还是模型判的"。
    """
    decisions = execution.get("planner_decisions") or []
    counts: dict[str, int] = {}
    for dec in decisions:
        src = str(dec.get("source") or "")
        if src == "provider":
            counts["provider"] = counts.get("provider", 0) + 1
        elif dec.get("kind") == "explore" and dec.get("confidence") and not dec.get("candidates"):
            counts["provider"] = counts.get("provider", 0) + 1
        else:
            counts["deterministic"] = counts.get("deterministic", 0) + 1
    provider_used = counts.get("provider", 0) > 0
    return {
        "provider_used": provider_used,
        "mode": "provider_plugin" if provider_used else "deterministic",
        "step_source_counts": counts,
        "note": ("workspace ui_planner 插件参与了部分决策(可能含 LLM)"
                 if provider_used else "全程确定性规划(精确/同义/子串匹配),未使用 LLM"),
    }


def _mark_auth_uncertain(execution: dict, signal_level: str) -> dict:
    """疑似登录页 + 没有任何可判定断言 + 非确定结论 → 如实标 AUTH_UNCERTAIN。

    不覆盖 PASSED/FAILED:有确定结论时登录信号不能改写业务判定。
    """
    if signal_level == "uncertain" and not (execution.get("assertions") or []) \
            and execution.get("status") not in {"PASSED", "FAILED"}:
        execution["status"] = "AUTH_UNCERTAIN"
        execution["error"] = execution.get("error") or (
            "suspected login page: no judgeable assertion was evaluated; "
            "the result is likely blocked by authentication")
    return execution


def _login_wall(page=None, reason: str = "") -> str:
    """把登录拦截归到 SSO/验证码/MFA/权限/过期,便于报告直接指出补救方向。"""
    url = str(getattr(page, "url", "") or "")
    text = ""
    if page is not None:
        try:
            text = page.locator("body").inner_text(timeout=1000)[:1500]
        except Exception:  # noqa: BLE001 取正文失败只影响分类精度,不阻断
            text = ""
    return classify_login_wall(url=url, text=text, reason=reason)


def _auth_required(profile, reason: str, *, page=None, extra: dict | None = None) -> dict:
    """统一 AUTH_REQUIRED 载荷:原因 + 登录墙 + 可执行补救动作(不含任何凭据值)。"""
    wall = _login_wall(page, reason)
    payload = {"status": "AUTH_REQUIRED", "reason": reason, "login_wall": wall,
               "remediation": remediation_for(profile, wall)}
    if extra:
        payload.update(extra)
    return payload


def _path_blocked(run_id: str, budget: dict) -> dict:
    """证据路径越过 Windows 260 上限:开跑前拒绝,给出改法而不是 WinError 206。"""
    message = str(budget.get("message") or "工作区或证据路径过长")
    print(f"路径检查：{message}", file=sys.stderr)
    return {"status": "ENV_ERROR", "run_id": run_id, "path_budget": budget,
            "error": message,
            "execution": {"status": "ENV_ERROR", "actions": [], "assertions": [],
                          "error": message, "duration_s": 0}}


def _session_state(args, workspace: Path, plan, run_id: str) -> dict:
    """登录态解析(含刷新与回退):返回 {auth_error, profile, session, session_source, login_warning}。"""
    session = args.session or ""
    profile = _profile_for(workspace, args.url, getattr(args, "site", "") or "")
    credential_site = profile.credential_site if profile else ""
    creds = site_credentials(credential_site) if credential_site else {}
    session_source = "explicit" if session else "none"
    login_warning = ""
    auth_error = None
    if profile and not args.no_session_refresh:
        try:
            session = ensure_session(profile, creds, session_file=session,
                                     headless=not args.headed)
            session_source = "ensure_session" if session else session_source
        except (LoginError, OSError, ValueError) as exc:
            # 重登失败但手上已有可用的登录态文件(显式 --session 或 profile .auth):
            # 先用它跑,真过期了页面级登录墙会照实报;不要因为"刷不了新凭据"整批硬拦。
            if session and Path(session).is_file():
                login_warning = f"登录态刷新失败,沿用已有登录态: {exc}"[:300]
                session_source = "explicit_unverified"
            else:
                auth_error = _auth_required(profile, str(exc), extra={
                    "run_id": run_id, "login": login_preflight(profile, creds),
                    "plan": plan.to_dict()})
    elif session and not Path(session).is_file():
        auth_error = _auth_required(profile, "session file does not exist", extra={
            "run_id": run_id, "plan": plan.to_dict()})
    # 缺陷6:凭据登录拿不到 session 时,回退到已沉淀的登录态(profile .auth / discovered),
    # 不再无视上次人工登录结果反复要求登录。优先级在 _resolve_session 内保证。
    if auth_error is None and (not session or not Path(session).is_file()):
        resolved = _resolve_session(workspace, args.session or "", profile)
        session = resolved["session"]
        session_source = resolved["source"]
    return {"auth_error": auth_error, "profile": profile, "session": session,
            "session_source": session_source, "login_warning": login_warning}


def _api_only_plan(plan) -> bool:
    """纯接口计划(R1.3):有 api_calls、没有任何 ui 断言、也没有浏览器动作。"""
    calls = [item for item in (getattr(plan, "api_calls", None) or []) if isinstance(item, dict)]
    if not calls:
        return False
    if any(str(item.get("proof") or "") == "ui" for item in plan.oracles or []):
        return False
    return not any(str(action.get("action") or "") not in {"", "page", "goto", "observe"}
                   for action in plan.actions or [])


def _run_ui_plan(page, plan, runtime, run_dir: Path, run_id: str) -> dict:
    """UI 路径执行:写用例把动作里的 ``${marker}`` 换成运行时 marker;
    契约声明 restore=strategy snapshot 时先快照原值(可逆守卫)→执行→回填原值并保存。"""
    from core.ui_actions import replay
    from core.ui_exec import read_field_text

    cleanup = plan.cleanup if isinstance(getattr(plan, "cleanup", None), dict) else {}
    marker = marker_for({"case_id": str(getattr(plan, "case_id", "") or ""),
                         "cleanup": cleanup}, run_id) if cleanup else ""
    if marker:
        plan.actions = substitute_marker_in_actions(plan.actions, marker)
        plan.oracles = substitute_marker_in_actions(plan.oracles, marker)
    return run_with_snapshot_restore(
        plan.actions, cleanup,
        run=lambda: runtime.run(page, plan, run_dir / "evidence").to_dict(),
        read_field=lambda label: read_field_text(page, label),
        apply_restore=lambda actions: replay(page, actions))


def _run_api_only(args, request, plan, workspace: Path, run_dir: Path, run_id: str, *,
                  session: str, session_source: str, login_warning: str,
                  reusable_asset: dict | None) -> dict:
    """纯接口计划执行:不开浏览器,用登录态 cookie 发请求(受写策略约束)并原生评估 api 层。"""
    from core.api_execution import ApiTransportError, WriteBlockedError, execute_api_calls
    from core.write_cleanup import marker_for

    api_kinds = {"api_request", "api_status", "api_field", "api_state", "api_value",
                 "api_params", "api_absent", "api_observed"}
    api_oracles = [item for item in plan.oracles
                   if item.get("proof") == "api" or item.get("kind") in api_kinds]
    login_meta = {"level": "not_checked", "score": 0, "reasons": ["api_only"],
                  "url": "", "title": "", "warning": ""}
    collector = ApiEventCollector()
    outcome: dict = {"events": [], "calls": [], "duration_s": 0}
    cleanup = getattr(plan, "cleanup", None) or {}
    cleanup = cleanup if isinstance(cleanup, dict) else {}
    marker = marker_for({"case_id": str(getattr(plan, "case_id", "") or ""),
                         "cleanup": cleanup}, run_id)
    marker_field = str(cleanup.get("marker_field") or "")
    blocked = ""
    error = ""
    try:
        outcome = execute_api_calls(
            plan.api_calls, base_url=plan.url or args.url, session_file=session or None,
            policy=request.risk_policy, allow_write=bool(request.allow_write),
            write_scope=str(request.write_scope or ""),
            allow_destructive=bool(getattr(request, "allow_destructive", False)),
            marker=marker, marker_field=marker_field)
    except WriteBlockedError as exc:
        # 写闸门拦截:一个请求都没发,按 BLOCKED 呈现(不冒充业务 FAILED/环境错误)。
        blocked = str(exc)[:500]
    except (ApiTransportError, ValueError) as exc:
        error = str(exc)[:500]
    collector.events.extend(outcome["events"])
    flushed = collector.flush(run_dir / "evidence")
    evidence_paths = [str(flushed["path"])]
    if blocked:
        api_layer = {"layer": "api", "status": "NEEDS_CONFIG",
                     "counts": {"passed": 0, "failed": 0, "needs_config": 1,
                                "inconclusive": 0, "blocking": False},
                     "blocks": False, "results": [], "message": blocked,
                     "evidence": evidence_paths, "events": 0}
        execution = {"status": "BLOCKED", "actions": [], "assertions": [],
                     "evidence": evidence_paths, "duration_s": 0, "error": blocked,
                     "api_calls": []}
    elif error:
        api_layer = {"layer": "api", "status": "NEEDS_CONFIG",
                     "counts": {"passed": 0, "failed": 0, "needs_config": 1,
                                "inconclusive": 0, "blocking": False},
                     "blocks": False, "results": [], "message": error,
                     "evidence": evidence_paths, "events": len(outcome["events"])}
        execution = {"status": "ENV_ERROR", "actions": [], "assertions": [],
                     "evidence": evidence_paths, "duration_s": 0, "error": error,
                     "api_calls": outcome["calls"]}
    else:
        api_layer = evaluate_api_layer(api_oracles, outcome["events"])
        api_layer["evidence"] = evidence_paths
        exec_status = {"PASSED": "PASSED", "FAILED": "FAILED"}.get(
            str(api_layer.get("status") or ""), "INCONCLUSIVE")
        execution = {
            "status": exec_status,
            "actions": [{"action": "api_request", "method": call["method"],
                         "target": call["url"]} for call in outcome["calls"]],
            "assertions": [],
            "evidence": evidence_paths,
            "duration_s": outcome["duration_s"],
            "error": "" if exec_status == "PASSED" else str(api_layer.get("message") or ""),
            "api_calls": outcome["calls"],
        }
    layer_status = {"api": api_layer}
    hardening = harden_run(workspace=workspace, plan=plan.to_dict(), result=execution) \
        if request.persist_regression else {
            "status": "NOT_SAVED",
            "message": "即时测试默认不沉淀回归资产；使用 --save-regression 可保存成功轨迹",
        }
    readiness = connector_readiness(workspace)
    cross_layer = cross_layer_plan(workspace, plan.requested_layers)
    failed_layers = [layer for layer, value in layer_status.items()
                     if layer != "ui" and value.get("status") == "FAILED"]
    blocking_layers = [layer for layer, value in layer_status.items()
                       if layer != "ui" and value.get("blocks")]
    if failed_layers and execution.get("status") == "PASSED":
        execution["status"] = "FAILED"
        execution["error"] = "cross-layer expectation failed: " + ", ".join(failed_layers)
    elif blocking_layers and execution.get("status") == "PASSED":
        execution["status"] = "INCONCLUSIVE"
        execution["error"] = "cross-layer evidence incomplete: " + ", ".join(blocking_layers)
    report = {"status": execution["status"], "run_id": run_id, "plan": plan.to_dict(),
              "execution": execution, "layers": layer_status, "hardening": hardening,
              "login_signal": login_meta,
              "capabilities": {
                  "scenarios": generate_scenarios(request.instruction),
                  "scenario_drafts": scenario_execution_drafts(request),
                  "connector_readiness": readiness,
                  "cross_layer_plan": cross_layer,
                  "visual": {"status": "NOT_REQUESTED"},
                  "role": request.role,
                  "history": history_summary(workspace),
              },
              "report_dir": str(run_dir)}
    report["asset_reused"] = bool(reusable_asset)
    if reusable_asset:
        report["asset_id"] = reusable_asset.get("asset_id")
    if plan.unresolved_expectations:
        report["unverified_expectations"] = {
            "status": "INCONCLUSIVE",
            "items": list(plan.unresolved_expectations),
            "note": "这些预期未能抽成可判断言,本轮未验证;其余可绑断言已真实执行判定。",
        }
    report["provenance"] = {
        "session_source": session_source,
        "planning": _summarize_planning_source(execution),
    }
    if login_warning:
        report["login_warning"] = login_warning
    (run_dir / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    return report


def run(args) -> dict:
    # 写操作默认放开;--read-only / --no-allow-write 显式关闭。
    normalize_write_args(args)
    workspace = Path(args.workspace).resolve()
    workspace_budget = check_path_budget(workspace)
    if workspace_budget["status"] == "over":
        return _path_blocked(str(getattr(args, "run_id", "") or ""), workspace_budget)
    workspace.mkdir(parents=True, exist_ok=True)
    set_workspace(workspace)
    instruction = args.instruction
    if getattr(args, "answer", None):
        instruction = f"{instruction}\n用户补充：" + "；".join(args.answer)
    request = AgentTestRequest(
        url=args.url, instruction=instruction, role=args.role,
        risk_policy=args.risk_policy, allow_write=args.allow_write,
        write_scope=args.write_scope or "",
        allow_destructive=bool(getattr(args, "allow_destructive", False)),
        persist_regression=not args.no_persist,
    )
    missing = validate_request(request)
    run_id = args.run_id or f"agent_test_{time.strftime('%Y%m%d_%H%M%S')}"
    # run_id 会拼进 reports/agent-tests/<run_id>/evidence/api-bodies 等深层目录,
    # 单独再按真实 run_id 算一次;workspace 短但 run_id 长时同样会越线。
    run_budget = check_path_budget(workspace, run_ids=[run_id])
    if run_budget["status"] == "over":
        return _path_blocked(run_id, run_budget)
    run_dir = workspace / "reports" / "agent-tests" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if missing:
        return {"status": "NEEDS_INPUT", "missing_information": missing, "run_id": run_id}
    # 编译用例直连:调用方已完成确定性解析,直接把 plan 交进来执行,
    # 不再用散文正则二次解析(否则 steps 契约等于白立)。
    injected_plan = getattr(args, "plan", None)
    plan = injected_plan if injected_plan is not None else build_agent_plan(request)
    if plan.clarifications:
        return {
            "status": "NEEDS_INPUT",
            "run_id": run_id,
            "plan": plan.to_dict(),
            "clarifications": plan.clarifications,
        }
    # 未解析预期的处理(诚实、不假通过、也不过度拦截):
    # 旧行为:只要有任一条预期没抽成断言,就在开浏览器前整轮硬卡 NEEDS_INPUT,
    #         且 --answer 补的话会被同一解析器重新解析、还是抽不出 → 等于死锁。
    # 新行为:只有当**一条可判断言都没有**(无 oracle 可绑)且没有可观察动作时,
    #         才判 NEEDS_INPUT(确实无从验证)。只要存在至少一条可绑断言,就照常真跑,
    #         把未解析的预期作为**非阻断的 unverified 记录**带进报告(结尾按 INCONCLUSIVE
    #         呈现,绝不冒充 PASS)。这既修了"问了也解不开"的死锁,又守住"不假通过"。
    has_bindable_oracle = bool(plan.oracles)
    has_observable_action = any(
        item.get("action") in {"observe", "open_first_record", "select_first_row",
                                "switch_tabs", "go_to_page", "reach", "click"}
        for item in plan.actions
    )
    if plan.unresolved_expectations and not (has_bindable_oracle or has_observable_action):
        return {"status": "NEEDS_INPUT", "run_id": run_id, "plan": plan.to_dict(),
                "missing_information": [{
                    "field": "expected_result",
                    "message": "以下预期无法从页面客观判定，请补充可观察标准",
                    "value": item,
                } for item in plan.unresolved_expectations]}
    state = _session_state(args, workspace, plan, run_id)
    if state["auth_error"]:
        return state["auth_error"]
    profile = state["profile"]
    session = state["session"]
    session_source = state["session_source"]
    login_warning = state["login_warning"]
    reusable_asset = None if injected_plan is not None else find_reusable_asset(workspace, plan.to_dict())
    if reusable_asset:
        plan.actions = list((reusable_asset.get("payload") or {}).get("actions") or plan.actions)
        plan.oracles = list((reusable_asset.get("payload") or {}).get("oracles") or plan.oracles)
    if _api_only_plan(plan):
        return _run_api_only(args, request, plan, workspace, run_dir, run_id,
                             session=session, session_source=session_source,
                             login_warning=login_warning, reusable_asset=reusable_asset)
    from core.browser_session import SessionOptions, open_session
    with open_session(SessionOptions(headless=not args.headed,
                                     browser=getattr(args, "browser", "chromium"),
                                     storage_state=session or None)) as browser_session:
        context = browser_session.context
        page = browser_session.page
        # 统一证据模型:与 ui_test 共用同一采集器,每步带 step_id + 请求体 + 响应体。
        collector = ApiEventCollector().attach(context)
        collector.begin_step("page-load", {"action": "page", "target": plan.url})
        page.goto(plan.url, wait_until="domcontentloaded", timeout=20000)
        # 登录判定改为加权评分:只有明确登录页才拦截/人工接管;
        # 疑似(uncertain)不阻断业务页执行,信号如实带回报告供复核。
        signal = login_signal(page)
        login_meta = signal.to_dict()
        if signal.level == "login":
            if not args.interactive_login:
                return _auth_required(profile, "login page detected", page=page, extra={
                    "run_id": run_id, "login_signal": login_meta, "plan": plan.to_dict()})
            if not args.headed:
                return _auth_required(
                    profile, "login page detected; rerun with --headed for one-time human handoff",
                    page=page, extra={"run_id": run_id, "login_signal": login_meta,
                                      "plan": plan.to_dict()})
            if not wait_for_human_login(page):
                return _auth_required(profile, "human login timed out", page=page, extra={
                    "run_id": run_id, "login_signal": login_meta, "plan": plan.to_dict()})
            discovered_session = workspace / ".auth" / "discovered-session.json"
            discovered_session.parent.mkdir(parents=True, exist_ok=True)
            context.storage_state(path=str(discovered_session))
            login_meta = login_signal(page).to_dict()
            login_meta["human_handoff"] = True
        elif signal.level == "uncertain":
            login_meta["warning"] = (
                "疑似登录态但信号不足,未阻断执行;若后续无可判定断言,按 AUTH_UNCERTAIN 呈现")
        def _make_runtime():
            return AgentRuntime(policy=request.risk_policy, allow_write=request.allow_write,
                                write_scope=request.write_scope,
                                allow_destructive=request.allow_destructive,
                                max_steps=args.max_steps, collector=collector)

        scenario_matrix = None
        if getattr(args, "scenarios", False):
            # 场景执行闭环:逐条只读真跑、分别报告(复用同一已登录 context/page)。
            # 写操作场景绝不执行(risk_policy=read_only + driver 内跳过 双保险)。
            from core.ui_agent.scenario_runner import run_scenarios
            drafts = scenario_execution_drafts(request)
            scenario_matrix = run_scenarios(
                page=page, request=request, scenario_drafts=drafts,
                run_dir=run_dir, runtime_factory=_make_runtime,
            )
            happy = next((row for row in scenario_matrix["scenarios"]
                          if row.get("scenario") == "happy_path"), None)
            happy_dir = run_dir / "scenarios" / "happy_path" / "evidence"
            happy_trace = happy_dir / "trace.json"
            if happy_trace.is_file():
                execution = json.loads(happy_trace.read_text(encoding="utf-8"))
            else:
                execution = {"status": (happy or {}).get("verdict", "INCONCLUSIVE"),
                             "assertions": [], "evidence": [], "error": (happy or {}).get("error", "")}
        else:
            runtime = _make_runtime()
            execution = _run_ui_plan(page, plan, runtime, run_dir, run_id)
        # 统一证据落盘:原始 body 在 api-bodies/,列表只带摘要与 body_path。
        flushed = collector.flush(run_dir / "evidence")
        if "api" in plan.requested_layers or collector.events:
            execution.setdefault("evidence", []).append(str(flushed["path"]))
        # 疑似登录页上一条可判定断言都没评出来、且不是确定结论:
        # 与其笼统报 BLOCKED/INCONCLUSIVE,不如如实说"很可能是登录态问题"(AUTH_UNCERTAIN)。
        _mark_auth_uncertain(execution, signal.level)
    hardening = harden_run(workspace=workspace, plan=plan.to_dict(), result=execution) \
        if request.persist_regression else {
            "status": "NOT_SAVED",
            "message": "即时测试默认不沉淀回归资产；使用 --save-regression 可保存成功轨迹",
        }
    layer_status = {"ui": {"status": execution["status"], "evidence": execution.get("evidence", [])}}
    api_kinds = {"api_request", "api_status", "api_field", "api_state", "api_value",
                 "api_params", "api_absent", "api_observed"}
    db_kinds = {"db_scalar", "db_row_exists", "db_observed"}
    if "api" in plan.requested_layers:
        api_oracles = [item for item in plan.oracles
                       if item.get("proof") == "api" or item.get("kind") in api_kinds]
        layer_status["api"] = evaluate_api_layer(api_oracles, collector.events)
    if "db" in plan.requested_layers:
        db_oracles = [item for item in plan.oracles
                      if item.get("proof") == "db" or item.get("kind") in db_kinds]
        # 用站点 profile 声明的只读库;oracle 自身的 db 字段优先(在层内处理)。
        layer_status["db"] = evaluate_db_layer(
            db_oracles, workspace, db_name=getattr(profile, "db_readonly", "") or "")
    if "event" in plan.requested_layers:
        layer_status["event"] = event_readiness(workspace)
    readiness = connector_readiness(workspace)
    cross_layer = cross_layer_plan(workspace, plan.requested_layers)
    # 连接器"可用"只说明环境就绪,不能覆盖真正的 PASSED/FAILED 判定。
    for layer in ("db", "event"):
        if layer not in plan.requested_layers:
            continue
        current = layer_status.get(layer) or {}
        if readiness[layer]["status"] != "AVAILABLE" or current.get("results"):
            continue
        current["status"] = "READY"
        current["message"] = readiness[layer]["message"]
        layer_status[layer] = current
    failed_layers = [layer for layer, value in layer_status.items()
                     if layer != "ui" and value.get("status") == "FAILED"]
    blocking_layers = [layer for layer, value in layer_status.items()
                       if layer != "ui" and value.get("blocks")]
    if failed_layers and execution.get("status") == "PASSED":
        execution["status"] = "FAILED"
        execution["error"] = "cross-layer expectation failed: " + ", ".join(failed_layers)
    elif blocking_layers and execution.get("status") == "PASSED":
        execution["status"] = "INCONCLUSIVE"
        execution["error"] = "cross-layer evidence incomplete: " + ", ".join(blocking_layers)
    visual = {"status": "NOT_REQUESTED"}
    if any(term in request.instruction.lower() for term in ("视觉", "截图", "布局", "样式", "visual", "layout")):
        from core.visual_gate import compare
        from core.visual_store import VisualBaselineStore
        after_image = run_dir / "evidence" / "after.png"
        component = plan.plan_id
        store = VisualBaselineStore(workspace / "artifacts" / "visual-baselines")
        try:
            baseline = store.get(component)
            visual = {"status": "PASSED" if after_image.is_file() and compare(
                baseline["path"], after_image, threshold=0.01).get("passed") else "FAILED",
                "component": component, "baseline": baseline}
            if after_image.is_file():
                visual["comparison"] = compare(baseline["path"], after_image, threshold=0.01)
        except FileNotFoundError:
            visual = {"status": "CANDIDATE", "component": component,
                      "message": "no approved baseline; review the captured after.png before recording it"}
    report = {"status": execution["status"], "run_id": run_id, "plan": plan.to_dict(),
              "execution": execution, "layers": layer_status, "hardening": hardening,
              "login_signal": login_meta,
              "capabilities": {
                  "scenarios": generate_scenarios(request.instruction),
                  "scenario_drafts": scenario_execution_drafts(request),
                  "connector_readiness": readiness,
                  "cross_layer_plan": cross_layer,
                  "visual": visual,
                  "role": request.role,
                  "history": history_summary(workspace),
              },
              "report_dir": str(run_dir)}
    if scenario_matrix is not None:
        report["scenario_matrix"] = scenario_matrix
        # 缺陷1 修复:区分"主流程结果"与"本次全部要求的结果"。
        # happy_path_status 保留主流程单条结果;report["status"] 改读整体聚合,
        # 存在必测场景失败/未完成时整体绝不显示全量 PASSED。
        report["happy_path_status"] = execution["status"]
        report["status"] = aggregate_scenario_status(scenario_matrix)
    report["asset_reused"] = bool(reusable_asset)
    if reusable_asset:
        report["asset_id"] = reusable_asset.get("asset_id")
    # 未解析预期:不阻断执行,但如实带进报告(unverified,按 INCONCLUSIVE 口径呈现,
    # 绝不冒充 PASS)。读者一眼可见"哪些预期没能客观判定、需要人工补标准或补绑定"。
    if plan.unresolved_expectations:
        report["unverified_expectations"] = {
            "status": "INCONCLUSIVE",
            "items": list(plan.unresolved_expectations),
            "note": "这些预期未能抽成可判断言,本轮未验证;其余可绑断言已真实执行判定。",
        }
    # 缺陷6:诚实标注本次运行的来源——登录态从哪来、规划用确定性还是插件/LLM。
    report["provenance"] = {
        "session_source": session_source,
        "planning": _summarize_planning_source(execution),
    }
    if login_warning:
        report["login_warning"] = login_warning
    (run_dir / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="自然语言驱动的自主 UI 测试")
    parser.add_argument("--url", required=True)
    parser.add_argument("--instruction", required=True)
    parser.add_argument("--answer", action="append", default=[], help="回答澄清问题，可重复")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--role", default="default")
    parser.add_argument("--session")
    parser.add_argument("--site",
                        help="指定站点 profile(同一 host 多系统时避免按 URL 猜错站点)")
    parser.add_argument("--risk-policy", choices=("read_only", "authorized_write"),
                        default=DEFAULT_RISK_POLICY,
                        help="默认 authorized_write(写操作默认放开);read_only 显式关闭")
    parser.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                        help="写操作默认放开;--no-allow-write 显式关闭")
    parser.add_argument("--read-only", action="store_true",
                        help="显式关闭写操作(等价 --risk-policy read_only --no-allow-write)")
    parser.add_argument("--allow-destructive", action="store_true",
                        help="在写授权之上再放行删除/作废类不可逆动作(仅限测试环境)")
    parser.add_argument("--write-scope")
    parser.add_argument("--run-id")
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--scenarios", action="store_true",
                        help="场景执行闭环:逐条只读执行主流程/异常/边界场景并分别报告(写场景不自动执行)")
    parser.add_argument("--headed", action="store_true")
    persistence = parser.add_mutually_exclusive_group()
    persistence.add_argument("--save-regression", action="store_true",
                             help="将成功轨迹保存为 provisional 回归资产")
    persistence.add_argument("--no-persist", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-session-refresh", action="store_true")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"),
                        default="chromium", help="浏览器内核;默认 Chromium")
    parser.add_argument("--interactive-login", action="store_true", default=True,
                        help="遇到复杂登录时允许一次人工接管，完成后自动继续")
    args = parser.parse_args()
    args.no_persist = not args.save_regression
    report = run(args)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    status = report["status"]
    # 退出码:只有整体 PASSED 才 0;PARTIAL/未完成类非 0(CI 可据此阻断),FAILED → 1。
    if status == "PASSED":
        return 0
    if status in {"NEEDS_INPUT", "AUTH_REQUIRED", "AUTH_UNCERTAIN", "BLOCKED", "PARTIAL"}:
        return 4
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
