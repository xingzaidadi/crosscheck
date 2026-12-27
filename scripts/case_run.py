"""Primary use-case-driven test entrypoint.

The case file is the source of truth. Supporting code, design and database
paths are read-only evidence inputs used for traceability and future planning.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_evidence import ingest_sources  # noqa: E402
from core.case_execution import (  # noqa: E402
    build_plan_from_case,
    compiled_coverage,
    load_compiled_cases,
    to_report_case,
)
from core.agent_test_intake import AgentTestPlan  # noqa: E402
from core.case_orchestration import (  # noqa: E402
    build_case_plans,
    coverage_report,
    plan_report_case,
)
from core.case_schedule import schedule  # noqa: E402
from core.case_source import read_cases  # noqa: E402
from core.manual_confirmations import load_confirmations  # noqa: E402
from core.path_limits import check_path_budget  # noqa: E402
from core.run_quality import score_run, write_run_quality  # noqa: E402
from core.session_keepalive import (  # noqa: E402
    classify_login_wall,
    keepalive,
    remediation_for,
    should_retry_auth,
)
from core.risk_score import (  # noqa: E402
    load_risk_config,
    score_v2_case,
    select_indices,
)
from core.suite_plan import classify_case  # noqa: E402
from core.write_cleanup import (  # noqa: E402
    append_registry,
    apply_cleanup_verdict,
    check_residue,
    execute_cleanup,
)
from core.write_policy import DEFAULT_RISK_POLICY, normalize_write_args  # noqa: E402
from scripts.agent_test import run as run_agent_test  # noqa: E402


# ui-run 的 UI-first 判定:与旧 ui_replay 一致——声明 UI 层或出现页面动作词才执行,
# 其余标 DEFERRED,不能因为它们让整轮"0 执行"。
_UI_TOKENS = ("页面", "点击", "进入", "查看", "切换", "列表", "弹窗", "按钮", "展示", "显示")


def _is_ui_case(raw) -> bool:
    text = f"{raw.name}\n{raw.steps_text}\n{raw.expected_text}"
    return "ui" in classify_case(raw)["required_layers"] or any(
        token in text for token in _UI_TOKENS)


# 运行证据清单:截图按 before/after/step 顺序,结构化产物进 data。
_EVIDENCE_SHOTS = ("before.png", "after.png")
_EVIDENCE_DATA = ("trace.json", "api-events.json", "planner-decisions.json",
                  "quality.json", "semantic-map.json", "explored-path.yaml")
_EVIDENCE_DIRS = ("api-bodies", "downloads")


def _stash_evidence(result: dict, report_dir: Path, dir_name: str) -> dict:
    """把 agent 运行证据复制进报告目录,返回报告可直接渲染的 evidence 结构。

    所有路径都相对报告根目录;缺失项显式写进 ``missing``,由报告红字提示——
    之前只带 trace,报告里的证据块等于空,读者无法回看截图和接口响应。
    """
    evidence: dict = {"screenshots": [], "data": [], "missing": []}
    agent_dir = Path(str(result.get("report_dir") or ""))
    if not agent_dir.is_dir():
        evidence["missing"].append("未找到本轮 agent 运行目录")
        return evidence
    source = agent_dir / "evidence"
    dest = report_dir / "cases" / dir_name
    dest.mkdir(parents=True, exist_ok=True)

    def rel(path: Path) -> str:
        return path.resolve().relative_to(report_dir.resolve()).as_posix()

    for name in _EVIDENCE_SHOTS:
        shot = source / name
        if shot.is_file():
            shutil.copy2(shot, dest / shot.name)
            evidence["screenshots"].append(rel(dest / shot.name))
    for shot in sorted(source.glob("step-*.png")):
        shutil.copy2(shot, dest / shot.name)
        evidence["screenshots"].append(rel(dest / shot.name))
    if not evidence["screenshots"]:
        evidence["missing"].append("无截图")

    page_html = source / "after.html"
    if not page_html.is_file():
        page_html = source / "before.html"
    if page_html.is_file():
        shutil.copy2(page_html, dest / page_html.name)
        evidence["html"] = rel(dest / page_html.name)

    for name in _EVIDENCE_DATA:
        item = source / name
        if item.is_file():
            shutil.copy2(item, dest / item.name)
            evidence["data"].append(rel(dest / item.name))
    for name in _EVIDENCE_DIRS:
        folder = source / name
        if folder.is_dir():
            shutil.copytree(folder, dest / name, dirs_exist_ok=True)
            evidence["data"].extend(
                rel(path) for path in sorted((dest / name).rglob("*")) if path.is_file())
    if not evidence["data"]:
        evidence["missing"].append("无结构化产物(运行轨迹/接口响应)")
    return evidence


def _trace_rel(evidence: dict) -> str:
    """evidence 里的 trace.json 相对路径;报告和 run_quality 都按它认轨迹。"""
    for path in evidence.get("data") or []:
        if str(path).endswith("trace.json"):
            return str(path)
    return ""


def _run_batches(batches: list[list[int]], run_one) -> dict[int, object]:
    """按批次执行用例:单条批次就地串行跑,多条批次用线程池并发。

    每个用例本来就有独立 run 目录、独立浏览器 context(``run_agent_test`` 每次
    自起 sync_playwright),并发不共享页面状态。返回值按原下标回填,报告顺序稳定。
    """
    outcomes: dict[int, object] = {}
    for batch in batches:
        if len(batch) == 1:
            index = batch[0]
            outcomes[index] = run_one(index)
            continue
        with ThreadPoolExecutor(max_workers=len(batch),
                                thread_name_prefix="case-run") as pool:
            futures = {pool.submit(run_one, index): index for index in batch}
            for future in as_completed(futures):
                outcomes[futures[future]] = future.result()
    return outcomes


def _parallel_session(args, workspace: Path) -> tuple[str, str]:
    """并发前在主线程把登录态定一次,返回 (session 路径, 告警)。

    各 worker 以 ``no_session_refresh`` 跑:否则 N 个 worker 会各自触发
    并发登录、或在同一份 session 文件上并发刷新。预取失败不阻断 —— worker
    会各自如实报 AUTH_REQUIRED,而不是让整轮崩掉。
    """
    session = str(getattr(args, "session", "") or "")
    if getattr(args, "no_session_refresh", False):
        return session, ""
    try:
        from core.config import site_credentials
        from core.login import LoginError, ensure_session
        from core.workspace import set_workspace
        from scripts.ui_run import _profile_for
        set_workspace(workspace)   # profile 发现以本次 --workspace 为准
        profile = _profile_for(workspace, args.url, getattr(args, "site", "") or "")
        if profile is None:
            return session, ""
        creds = site_credentials(profile.credential_site) if profile.credential_site else {}
        return ensure_session(profile, creds, session_file=session,
                              headless=not getattr(args, "headed", False)) or session, ""
    except (LoginError, OSError, ValueError) as exc:
        return session, f"并发前登录态预取失败: {exc}"


def _parallel_note(workers: int, batches: list[list[int]]) -> dict:
    return {"workers": max(1, int(workers or 1)),
            "concurrent_batches": sum(1 for batch in batches if len(batch) > 1),
            "serial_cases": sum(1 for batch in batches if len(batch) == 1),
            "cases": sum(len(batch) for batch in batches)}


def _auth_recovery(args, workspace: Path, url: str, *, reason: str = "") -> dict:
    """AUTH_REQUIRED 后的串行恢复:credential 模式自动重登,manual/SSO 给人工兜底。

    返回状态、登录墙类别与补救动作;绝不包含 session 内容或任何凭据值。
    """
    from core.config import site_credentials
    from core.workspace import set_workspace
    from scripts.ui_run import _profile_for

    try:
        set_workspace(workspace)   # profile 发现以本次 --workspace 为准
        profile = _profile_for(workspace, url, getattr(args, "site", "") or "")
        if profile is None:
            return {"status": "skipped", "reason": "未匹配到站点 profile,无法自动重登"}
        mode = str(getattr(getattr(profile, "login", None), "mode", "manual") or "manual")
        if mode != "credential":
            wall = classify_login_wall(reason=reason) or "sso"
            return {"status": "needs_manual", "wall": wall,
                    "reason": "manual/SSO 登录态不能自动重建,需要一次人工登录",
                    "remediation": remediation_for(profile, wall)}
        creds = site_credentials(profile.credential_site) if profile.credential_site else {}
        return keepalive(profile, creds, force=True,
                         session_file=str(getattr(args, "session", "") or "")).to_dict()
    except Exception as exc:  # noqa: BLE001  重登失败只影响重试,不推翻原结论
        return {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"[:300]}


def _retry_after_auth(result: dict, args, workspace: Path, url: str, *,
                      concurrent: bool, rerun) -> dict:
    """串行用例报 AUTH_REQUIRED 时重登一次并重跑;并发/显式 no_session_refresh 不重试。

    ``rerun(session_path)`` 用恢复出的登录态重跑同一条用例。重登失败时保留原始
    结论,只把登录墙类别与补救动作附在 ``auth_recovery``/``remediation`` 上。
    """
    if not should_retry_auth(result.get("status"), concurrent=concurrent) \
            or getattr(args, "no_session_refresh", False):
        return result
    reason = str(result.get("reason") or result.get("error") or "")
    recovery = _auth_recovery(args, workspace, url, reason=reason)
    result["auth_recovery"] = recovery
    if recovery.get("status") not in {"refreshed", "reused"}:
        if recovery.get("remediation"):
            result.setdefault("remediation", recovery["remediation"])
        return result
    retried = rerun(str(recovery.get("session_file") or ""))
    retried["auth_recovery"] = {**recovery, "retried": True}
    return retried


def _env_error_result(case_id: str, title: str, run_id: str, exc: Exception) -> dict:
    """并发下某条用例抛异常:收敛成 ENV_ERROR,不拖垮同批其他用例。"""
    message = f"{type(exc).__name__}: {exc}"
    return {"case_id": case_id, "title": title, "status": "ENV_ERROR", "run_id": run_id,
            "error": message,
            "execution": {"status": "ENV_ERROR", "actions": [], "assertions": [],
                          "error": message, "duration_s": 0}}


def _announce_path_budget(budget: dict) -> None:
    """路径预算 not-ok 时把完整说明打到 stderr,JSON 输出之外也直接可见。"""
    message = str(budget.get("message") or "")
    if message:
        print(f"路径检查：{message}", file=sys.stderr)


def _path_blocked_result(budget: dict, report_dir: Path) -> dict:
    """证据路径越过 Windows 260 上限:开跑前拒绝,不把 WinError 206 甩给用户。"""
    error = str(budget.get("message") or "工作区或证据路径过长")
    payload = {"status": "ENV_ERROR", "mode": "path-guard",
               "report_dir": str(report_dir), "path_budget": budget, "error": error}
    # 留一份机器可读的原因,便于事后解释"为什么一条用例都没跑"。
    summary = {"schema_version": 2, "run_id": report_dir.name,
               "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "mode": "path-guard", "status": "ENV_ERROR",
               "total": 0, "pass": 0, "fail": 0, "needs_input": 0, "skip": 0,
               "cases": [], "results": [], "path_budget": budget, "error": error}
    try:
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return payload


def _check_case_paths(workspace: Path, report_dir: Path, run_ids: list[str],
                      case_ids: list[str]) -> dict:
    """按本条用例的真实 run_id/case_id 估最深证据路径(调用方决定拦/提示)。"""
    return check_path_budget(workspace, report_dir=report_dir,
                             run_ids=run_ids, case_ids=case_ids)


def _strict_stats(report_cases: list[dict]) -> dict:
    """本轮严格/弱断言计数:优先用声明的 oracle 口径,缺失时退回已执行断言。"""
    strict = weak = 0
    for case in report_cases:
        declared_strict, declared_weak = case.get("strict_oracles"), case.get("weak_oracles")
        if declared_strict is None and declared_weak is None:
            rows = [row for row in ((case.get("acceptance") or {}).get("results") or [])
                    if isinstance(row, dict)]
            declared_strict = sum(1 for row in rows if row.get("gating", True))
            declared_weak = sum(1 for row in rows if not row.get("gating", True))
        strict += int(declared_strict or 0)
        weak += int(declared_weak or 0)
    total = strict + weak
    return {"strict": strict, "weak": weak,
            "ratio": round(strict / total, 4) if total else None}


def evaluate_strict_gate(report_cases: list[dict], threshold) -> dict | None:
    """``--min-strict-ratio`` 执行期门禁:严格断言占比不足时整轮判失败。

    阈值作用于本轮声明的断言(编译用例的 oracle / 散文用例已执行的断言)。一条
    可统计的断言都没有时同样不放行:没有严格断言的运行不能被当作通过。
    """
    if threshold is None:
        return None
    threshold = float(threshold)
    if not 0.0 <= threshold <= 1.0:
        raise ValueError("--min-strict-ratio 必须在 0 到 1 之间")
    stats = _strict_stats(report_cases)
    ratio = stats["ratio"]
    passed = ratio is not None and ratio + 1e-9 >= threshold
    if passed:
        message = ""
    elif ratio is None:
        message = "没有任何可统计的断言(严格/弱),无法证明本轮执行了严格断言"
    else:
        message = (f"严格断言占比 {ratio:.0%} 低于阈值 {threshold:.0%}"
                   f"(严格 {stats['strict']} / 弱 {stats['weak']});"
                   "请把 contains/exists 等弱断言改为 equals/matches 等严格算子,或补验收断言")
    return {"name": "min_strict_ratio", "threshold": threshold, "ratio": ratio,
            "strict": stats["strict"], "weak": stats["weak"],
            "status": "PASSED" if passed else "FAILED", "message": message}


def _repeat_count(args) -> int:
    raw = getattr(args, "repeat", 1)
    value = 1 if raw is None else int(raw)
    if value < 1 or value > 20:
        raise ValueError("--repeat 必须在 1 到 20 之间")
    return value


def _stability(rounds: list[dict[int, tuple]], case_ids: list[str]) -> dict:
    """多轮执行结果对账:同一用例跨轮 verdict 不一致即为 flaky。"""
    flaky = []
    for index, case_id in enumerate(case_ids):
        verdicts = []
        for round_outcomes in rounds:
            outcome = round_outcomes.get(index)
            row = outcome[1] if isinstance(outcome, tuple) and len(outcome) > 1 else {}
            verdicts.append(str((row or {}).get("verdict") or ""))
        if len(set(verdicts)) > 1:
            flaky.append({"case_id": case_id, "verdicts": verdicts})
    return {"repeat": len(rounds), "flaky": flaky, "flaky_count": len(flaky)}


def run_profile_matrix(args, workspace: Path, report_dir: Path) -> dict:
    """``--profiles a,b``:同一套用例逐环境执行,产物落 <report>/env-<名>/。

    每个环境用自己 profile 的 base_url/session/workspace;顶层写 matrix.json,
    一眼能看出哪个环境哪条用例过关、哪个环境登录态缺失。环境内仍遵循
    ``--workers`` 的只读并发与写用例串行规则。
    """
    from core.environments import ensure_profile_available, resolve_environments
    from core.workspace import set_workspace

    set_workspace(workspace)   # profile 发现以本次 --workspace 为准
    try:
        envs = resolve_environments(getattr(args, "profiles", ""), workspace=workspace)
    except ValueError as exc:
        return {"status": "NEEDS_INPUT", "report_dir": str(report_dir),
                "missing": [{"field": "profiles", "message": str(exc)}]}
    entries: list[dict] = []
    for env in envs:
        ensure_profile_available(env, main_workspace=workspace)
        local = SimpleNamespace(**vars(args))
        local.profiles = ""
        if env.base_url:
            local.url = env.base_url
        local.session = env.session_file
        local.workspace = str(env.workspace)
        env_dir = report_dir / f"env-{_safe_id(env.name)}"
        result = execute(local, report_dir=env_dir)
        entries.append({
            "name": env.name, "account": env.profile.account,
            "base_url": env.base_url, "workspace": str(env.workspace),
            "session_file": env.session_file,
            "status": result.get("status"), "report_dir": str(env_dir),
            "total": result.get("total", 0), "pass": result.get("pass", 0),
            "fail": result.get("fail", 0),
            "run_quality": (result.get("run_quality") or {}).get("score"),
            "missing": result.get("missing") or [],
        })
    matrix = {"schema_version": 1, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "profiles": [env["name"] for env in entries],
              "environments": entries}
    (report_dir / "matrix.json").write_text(
        json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
    statuses = {str(item["status"]) for item in entries}
    status = "PASSED" if entries and statuses == {"PASSED"} else \
        "FAILED" if statuses & {"FAILED"} else "COMPLETED"
    return {"status": status, "mode": "matrix", "report_dir": str(report_dir),
            "profiles": matrix["profiles"], "environments": entries, "matrix": matrix}


def _compiled_request(plan, args, workspace, run_id, *, session=None,
                      no_session_refresh=None) -> SimpleNamespace:
    return SimpleNamespace(
        url=plan.url or args.url, instruction=plan.source_instruction,
        workspace=str(workspace), role=plan.role or args.role,
        site=getattr(args, "site", "") or "",
        session=args.session if session is None else session,
        risk_policy=args.risk_policy, allow_write=args.allow_write,
        write_scope=args.write_scope or "",
        allow_destructive=bool(getattr(args, "allow_destructive", False)),
        run_id=run_id,
        max_steps=args.max_steps, headed=args.headed, no_persist=args.no_persist,
        no_session_refresh=(getattr(args, "no_session_refresh", False)
                            if no_session_refresh is None else no_session_refresh),
        interactive_login=getattr(args, "interactive_login", False),
        browser=getattr(args, "browser", "chromium"),
        plan=plan,
    )


# 编译诊断里这些码意味着"照此执行得到的结论不可解释":带病执行只会产出
# 一条看似确定、实则落错位置的红/绿。ROUTED_* / NEEDS_CONFIG / WEAK_SCOPE
# 不阻断——前两者是路由与配置提示,弱断言由 oracle 门禁兜底(永不能单独判绿)。
BLOCKING_ISSUE_CODES = {
    "NEEDS_VALUE", "COMPOUND_STEP", "LOST_LITERAL", "NOT_OBSERVABLE",
    "NAVIGATION_UNRESOLVED", "NEEDS_CAPABILITY", "WRITE_CASE",
    "BLOCKING_QUESTION",
}


def _blocking_issues(case: dict, *, allow_write: bool, write_scope: str) -> list[dict]:
    blocking: list[dict] = []
    from core.clarification_lists import blocking_open_questions, executable_block_reason, extract_items

    blocking_questions = blocking_open_questions(extract_items(case))
    if blocking_questions:
        blocking.append({
            "code": "BLOCKING_QUESTION",
            "message": executable_block_reason(blocking_questions),
            "ids": [item["id"] for item in blocking_questions],
        })
    for issue in case.get("issues") or []:
        if not isinstance(issue, dict):
            continue
        code = str(issue.get("code") or "")
        if code not in BLOCKING_ISSUE_CODES:
            continue
        # 写用例本身不是缺陷;只有未显式授权 + 限定范围时才阻断。
        if code == "WRITE_CASE" and allow_write and write_scope:
            continue
        blocking.append(issue)
    return blocking


def _needs_input_result(case_id: str, title: str, run_id: str,
                        blocking: list[dict]) -> dict:
    reason = "；".join(
        f"{item.get('code')}: {item.get('message')}" for item in blocking)
    return {
        "case_id": case_id, "title": title, "status": "NEEDS_INPUT",
        "run_id": run_id, "error": reason,
        "execution": {"status": "NEEDS_INPUT", "actions": [], "assertions": [],
                      "error": reason, "duration_s": 0},
        "issues": blocking,
    }


def _run_case_cleanup(workspace: Path, case: dict, run_id: str, args,
                      *, session_override: str = "") -> dict:
    """写用例执行后的清理 + 残留复核;写授权从本轮 args 透传(未授权 → NEEDS_CONFIG)。"""
    return execute_cleanup(
        workspace, case, run_id,
        base_url=str(getattr(args, "url", "") or ""),
        session_file=str(getattr(args, "session", "") or session_override or ""),
        policy=str(getattr(args, "risk_policy", "read_only") or "read_only"),
        allow_write=bool(getattr(args, "allow_write", False)),
        write_scope=str(getattr(args, "write_scope", "") or ""))


def _execute_compiled(args, workspace: Path, report_dir: Path, *,
                      startup_budget: dict | None = None) -> dict:
    """Run compiled v2 cases straight from their steps/oracles (no prose pass)."""
    cases = load_compiled_cases(args.cases)
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        cases = [case for case in cases
                 if str(case.get("case_id")) in wanted or str(case.get("title")) in wanted]
    risk_config = load_risk_config(getattr(args, "risk_config", None))
    risk_table = risk_config["module_criticality"]
    defect_history = risk_config["defect_history"]
    risk_top = getattr(args, "top", None)
    risk_min = getattr(args, "min_priority", None)
    if risk_top is not None or risk_min:
        scores = [score_v2_case(case, module_criticality=risk_table,
                                defect_history=defect_history) for case in cases]
        kept = select_indices(cases, scores, top=risk_top, min_priority=risk_min)
        cases = [cases[index] for index in kept]
    # 每条用例的 run_id/报告目录都会嵌进证据路径;先用真实编号算一次最深路径。
    # workspace 本身不深、但用例号很长时,同样会在 api-bodies 落盘处越过 260。
    compiled_run_ids = [
        f"{report_dir.name}-{index + 1:03d}-"
        f"{str(case.get('case_id') or f'case-{index + 1}').replace('/', '-')}"
        for index, case in enumerate(cases)]
    compiled_case_ids = [str(case.get("case_id") or f"case-{index + 1}")
                         for index, case in enumerate(cases)]
    deep_budget = _check_case_paths(workspace, report_dir,
                                    compiled_run_ids, compiled_case_ids)
    path_budget = (deep_budget if deep_budget["status"] != "ok"
                   else (startup_budget or deep_budget))
    if path_budget["status"] == "over":
        _announce_path_budget(path_budget)
        return _path_blocked_result(path_budget, report_dir)
    if path_budget["status"] == "tight" and (
            startup_budget is None or startup_budget["status"] == "ok"):
        _announce_path_budget(path_budget)
    # --url 指向另一环境时,把用例里的绝对 URL 换到该 origin(路径不变)。
    if args.url:
        from core.environments import retarget_cases
        cases = retarget_cases(cases, args.url)
    # 前后端代码/方案/库结构是只读证据:编入清单随报告留档,并抽出
    # 接口契约与前端选择器绑定;绑定注入编译步骤,参与真实执行。
    sources = [item for item in (getattr(args, "source", None) or []) if item]
    source_manifest = ingest_sources(
        sources, report_dir / "source_manifest.json") if sources else {}
    payload = _ui_bindings_payload(source_manifest)
    bindings = payload["bindings"]
    binding_gaps = payload["unresolved_labels"]
    if bindings:
        from core.source_bindings import apply_bindings_to_steps
        for case in cases:
            case["steps"] = apply_bindings_to_steps(case.get("steps"), bindings)
    plan_payload = {"schema_version": 2, "cases": []}
    if bindings or binding_gaps:
        plan_payload["ui_bindings"] = {
            "count": len(bindings), "unresolved_count": len(binding_gaps),
            "unresolved_labels": binding_gaps[:20], "source": "frontend_source"}
    if source_manifest:
        plan_payload["source_manifest"] = source_manifest
    plans = []
    for case in cases:
        plan = build_plan_from_case(
            case, url=args.url or "", role=args.role,
            risk_policy=args.risk_policy, allow_write=args.allow_write,
            write_scope=args.write_scope or "")
        plans.append(plan)
        entry = plan.to_dict()
        risk = score_v2_case(case, module_criticality=risk_table,
                             defect_history=defect_history)
        entry["risk_score"] = risk
        entry["risk_priority"] = risk["priority"]
        plan_payload["cases"].append(entry)
    (report_dir / "compiled_plan.json").write_text(
        json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if getattr(args, "plan_only", False):
        coverage = compiled_coverage(cases, [{"status": "PLANNED"}] * len(cases))
        (report_dir / "coverage.json").write_text(
            json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"status": "PLANNED", "report_dir": str(report_dir), "coverage": coverage,
                "plans": plan_payload}
    results: list[dict] = []
    report_cases: list[dict] = []
    confirmations = load_confirmations(getattr(args, "confirmations", None))
    # 并发只作用于只读用例;写用例经 schedule() 独占成批,永远串行。
    workers = int(getattr(args, "workers", 1) or 1)
    batches = schedule(cases, workers)
    concurrent = {index for batch in batches if len(batch) > 1 for index in batch}
    session_override, session_warning = "", ""
    if concurrent:
        session_override, session_warning = _parallel_session(args, workspace)
    outcomes: dict[int, tuple[dict, dict, int]] = {}

    def _run_one(index: int, round_index: int = 1) -> tuple[dict, dict, int]:
        case, plan = cases[index], plans[index]
        case_id = str(case.get("case_id") or f"case-{index + 1}")
        suffix = "" if round_index == 1 else f"-r{round_index}"
        run_id = f"{report_dir.name}-{index + 1:03d}-{case_id.replace('/', '-')}{suffix}"
        evidence_dir = case_id if round_index == 1 else f"{case_id}/round-{round_index}"
        blocking = [] if getattr(args, "allow_unresolved", False) else _blocking_issues(
            case, allow_write=bool(args.allow_write), write_scope=str(args.write_scope or ""))
        if blocking:
            # 编译已判定"这条不能可靠执行":直接给结构化问题,不打开浏览器,
            # 不把落错位置的观察包装成 PASS/FAIL。
            result = _needs_input_result(case_id, plan.title, run_id, blocking)
            evidence = {"screenshots": [], "data": [], "missing": ["未执行，无运行证据"]}
            return result, to_report_case(case, result, evidence=evidence,
                                          confirmations=confirmations), 1
        writing = str(case.get("risk") or "") == "write" and bool(case.get("cleanup"))
        # 写用例先量一次基线(同一 marker 的既有残留),执行后再量一次;
        # 两次都进 registry,报告里能看到"删前的数"和"删后的数"。
        before = check_residue(workspace, case, run_id) if writing else None
        # 并发用例统一用主线程预取的登录态,不允许各自刷新 session 文件。
        request_session = session_override if index in concurrent else None
        request_refresh = True if index in concurrent else None

        def _run_once(session=None):
            try:
                return run_agent_test(_compiled_request(
                    plan, args, workspace, run_id,
                    session=request_session if session is None else session,
                    no_session_refresh=request_refresh))
            except Exception as exc:  # noqa: BLE001 并发下一条崩了不拖垮同批
                return _env_error_result(case_id, plan.title, run_id, exc)

        # 串行遇到 AUTH_REQUIRED:重登一次再跑;并发 worker 不重登(避免并发刷新同一 session)。
        result = _retry_after_auth(
            _run_once(), args, workspace,
            plan.url or str(getattr(args, "url", "") or ""),
            concurrent=index in concurrent, rerun=_run_once)
        result["case_id"] = case_id
        result["title"] = plan.title
        evidence = _stash_evidence(result, report_dir, evidence_dir)
        if writing:
            cleanup = _run_case_cleanup(workspace, case, run_id, args,
                                        session_override=session_override or "")
            cleanup["before_targets"] = (before or {}).get("targets") or []
            result["cleanup"] = cleanup
            cleanup_path = report_dir / "cases" / evidence_dir / "cleanup.json"
            cleanup_path.parent.mkdir(parents=True, exist_ok=True)
            cleanup_path.write_text(
                json.dumps(cleanup, ensure_ascii=False, indent=2), encoding="utf-8")
            evidence["data"].append(f"cases/{evidence_dir}/cleanup.json")
            append_registry(report_dir, cleanup)
            # 清理残留 → FAILED;清理没执行/没核实 → PASSED 降为 INCONCLUSIVE。
            apply_cleanup_verdict(result, cleanup)
        result["trace"] = _trace_rel(evidence)
        return result, to_report_case(case, result, evidence=evidence,
                                      confirmations=confirmations), 0

    repeat = _repeat_count(args)
    rounds = [_run_batches(batches, _run_one)]
    for round_index in range(2, repeat + 1):
        # 第 2 轮起独立 run_id/证据子目录:证据不覆盖,稳定性能对着现场核。
        rounds.append(_run_batches(
            batches, lambda index, r=round_index: _run_one(index, round_index=r)))
    outcomes = rounds[0]
    gated = 0
    for index in range(len(cases)):
        result, row, blocked = outcomes[index]
        gated += blocked
        results.append(result)
        report_cases.append(row)
    coverage = compiled_coverage(cases, results)
    verdicts = [row["verdict"] for row in report_cases]
    statuses = {str(item.get("status") or "") for item in results}
    output_status = "PASSED" if results and all(v == "PASS" for v in verdicts) else \
        "FAILED" if statuses & {"FAILED", "ENV_ERROR", "BLOCKED"} else "COMPLETED"
    # 弱断言执行期门禁:占比不足时整轮不能算通过,结论随 summary 留档。
    strict_gate = evaluate_strict_gate(report_cases,
                                       getattr(args, "min_strict_ratio", None))
    if strict_gate and strict_gate["status"] == "FAILED":
        output_status = "FAILED"
    stability = (_stability(rounds, [row["case_id"] for row in report_cases])
                 if repeat > 1 else None)
    summary = {
        "schema_version": 2,
        "run_id": report_dir.name,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "compiled",
        "status": output_status,
        "total": len(report_cases),
        "pass": verdicts.count("PASS"),
        "fail": verdicts.count("FAIL"),
        "partial_pass": verdicts.count("PARTIAL_PASS"),
        "needs_input": gated,
        "skip": (len(verdicts) - verdicts.count("PASS") - verdicts.count("FAIL")
                 - verdicts.count("PARTIAL_PASS")),
        "cases": report_cases,
        "results": results,
        "coverage": coverage,
    }
    if strict_gate:
        summary["quality_gate"] = strict_gate
    if stability:
        summary["stability"] = stability
    if source_manifest:
        summary["source_manifest"] = source_manifest
    if binding_gaps:
        # 前端文案没解析出来 = 下一轮补 i18n 词典/补 testid 的清单,必须随报告走。
        summary["source_gaps"] = {"kind": "unresolved_labels",
                                  "count": len(binding_gaps),
                                  "items": binding_gaps[:50]}
    parallel = _parallel_note(workers, batches)
    if session_warning:
        parallel["session_warning"] = session_warning
    summary["parallel"] = parallel
    summary["run_quality"] = score_run(summary)
    # B5 统一 FailureReport:只针对失败/证据不足行生成,含故障层、三分类归因与置信度。
    try:
        from core.run_report import build_failure_reports
        failure_reports = build_failure_reports(report_cases, run_id=report_dir.name)
    except Exception as exc:  # noqa: BLE001  失败报告生成失败不推翻执行结果
        failure_reports = []
        summary["failure_reports_error"] = str(exc)
    if failure_reports:
        summary["failure_reports"] = failure_reports
    if path_budget["status"] != "ok":
        # 路径贴近上限但未越过:随报告留档,提醒下次把 workspace 挪短。
        summary["path_budget"] = path_budget
    (report_dir / "coverage.json").write_text(
        json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        write_run_quality(report_dir)
    except Exception as exc:  # noqa: BLE001  评分失败不推翻执行结果
        summary["run_quality_error"] = str(exc)
    report_path = ""
    try:
        from scripts.render_ui_report import render_summary
        report_path = str(render_summary(report_dir))
    except Exception as exc:  # noqa: BLE001  报告渲染失败不推翻执行结果
        summary["report_error"] = str(exc)
        (report_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": output_status, "report_dir": str(report_dir),
            "results": results, "coverage": coverage, "report": report_path,
            "parallel": summary["parallel"],
            "run_quality": summary["run_quality"],
            **({"quality_gate": strict_gate} if strict_gate else {}),
            **({"stability": stability} if stability else {}),
            **({"path_budget": path_budget} if path_budget["status"] != "ok" else {})}


def _ui_bindings_payload(manifest: dict) -> dict:
    """取出 ingest_sources 抽出的前端 UI 绑定与缺口;没有就返回空(不猜测)。"""
    path = str(((manifest or {}).get("analysis") or {}).get("ui_bindings", {}).get("path") or "")
    if not path:
        return {"bindings": [], "unresolved_labels": []}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"bindings": [], "unresolved_labels": []}
    return {"bindings": list(data.get("bindings") or []),
            "unresolved_labels": list(data.get("unresolved_labels") or [])}


def _source_bindings(manifest: dict) -> list[dict]:
    """取出 ingest_sources 抽出的前端 UI 绑定;没有就返回空列表(不猜测)。"""
    return _ui_bindings_payload(manifest)["bindings"]


def _safe_id(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(value))[:80]


def _deferred_row(raw) -> dict:
    """UI-first 下不执行的非 UI 用例:如实标 DEFERRED,不计入 PASS。"""
    return {
        "case_id": raw.case_id, "title": raw.name, "verdict": "DEFERRED", "status": "DEFERRED",
        "reason": "未识别到 UI 场景，UI-first 不执行接口/数据库测试",
        "source_module": raw.module, "source_preconditions": raw.preconditions,
        "source_steps": raw.steps_text, "source_expected": raw.expected_text,
        "execution": {"technical_verdict": "DEFERRED", "actions_replayed": [], "duration_s": 0},
        "acceptance": {"verdict": "DEFERRED", "coverage": 0.0, "results": [],
                       "unresolved": []},
        "evidence": {},
    }


def execute(args, report_dir: Path | None = None) -> dict:
    # 写操作默认放开;--read-only / --no-allow-write 显式关闭。归一化后再进入任何门禁。
    normalize_write_args(args)
    workspace = Path(args.workspace).resolve()
    if report_dir is None:
        report_dir = workspace / "reports" / "case-runs" / (
            args.run_id or f"case_run_{time.strftime('%Y%m%d_%H%M%S')}")
    else:
        report_dir = Path(report_dir).resolve()
    # 开跑前先算路径预算:workspace 本身或报告目录已越过 Windows 260 上限时,
    # 建目录就会失败。提前拦下并给出明确改法,而不是让整批用例都报 WinError 206。
    startup_budget = check_path_budget(workspace, report_dir=report_dir)
    if startup_budget["status"] != "ok":
        _announce_path_budget(startup_budget)
    if startup_budget["status"] == "over":
        return _path_blocked_result(startup_budget, report_dir)
    workspace.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    # 多环境/多账号:同一套用例逐 profile 执行,各自独立报告目录 + matrix.json 汇总。
    if getattr(args, "profiles", ""):
        return run_profile_matrix(args, workspace, report_dir)
    if getattr(args, "compiled", False):
        return _execute_compiled(args, workspace, report_dir,
                                 startup_budget=startup_budget)
    if not args.url:
        return {"status": "NEEDS_INPUT", "report_dir": str(report_dir),
                "missing": [{"field": "url", "message": "未编译用例需要 --url"}]}
    cases = read_cases(args.cases)
    wanted = {item.strip() for item in (getattr(args, "only", None) or "").split(",")
              if item.strip()}
    if wanted:
        cases = [case for case in cases if case.case_id in wanted or case.name in wanted]
    # 风险评分与可选过滤(--top / --min-priority):不传时只多出 risk_score 字段。
    risk_config = load_risk_config(getattr(args, "risk_config", None))
    risk_table = risk_config["module_criticality"]
    defect_history = risk_config["defect_history"]
    risk_top = getattr(args, "top", None)
    risk_min = getattr(args, "min_priority", None)
    if risk_top is not None or risk_min:
        scores = [classify_case(case, module_criticality=risk_table,
                                defect_history=defect_history)["risk_score"]
                  for case in cases]
        kept = select_indices(cases, scores, top=risk_top, min_priority=risk_min)
        cases = [cases[index] for index in kept]
    ui_only = bool(getattr(args, "ui_only", False)) and not bool(
        getattr(args, "include_non_ui", False))
    deferred: list[dict] = []
    if ui_only:
        kept = [case for case in cases if _is_ui_case(case)]
        deferred = [_deferred_row(case) for case in cases if not _is_ui_case(case)]
        cases = kept
    if not cases and not deferred:
        return {"status": "NEEDS_INPUT", "report_dir": str(report_dir),
                "missing_information": [{"field": "only",
                                         "message": "指定范围内没有匹配的用例"}]}
    sources = [item for item in (getattr(args, "source", None) or []) if item]
    source_manifest = ingest_sources(sources, report_dir / "source_manifest.json")
    plans = build_case_plans(cases, args.url, source_manifest,
                             risk_policy=args.risk_policy,
                             allow_write=args.allow_write,
                             write_scope=args.write_scope or "",
                             module_criticality=risk_table,
                             defect_history=defect_history)
    bindings = _source_bindings(source_manifest)
    if bindings:
        from core.source_bindings import apply_bindings_to_actions
        for item in plans:
            doc = getattr(item, "plan", None)
            if isinstance(doc, dict) and doc.get("actions"):
                doc["actions"] = apply_bindings_to_actions(doc["actions"], bindings)
    plan_payload = {"schema_version": 1, "cases": [item.to_dict() for item in plans],
                    "source_manifest": str(report_dir / "source_manifest.json")}
    (report_dir / "case_plan.json").write_text(json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if getattr(args, "plan_only", False):
        coverage = coverage_report(plans, source_manifest=source_manifest)
        (report_dir / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"status": "PLANNED", "report_dir": str(report_dir), "coverage": coverage,
                "source_manifest": source_manifest}
    # 与 --compiled 一致:用真实 case_id 估算证据路径,越过 260 就在开跑前拦下。
    deep_budget = _check_case_paths(
        workspace, report_dir,
        [f"{report_dir.name}-{index + 1:03d}-{_safe_id(item.case_id)}"
         for index, item in enumerate(plans)],
        [f"{index + 1:03d}-{_safe_id(item.case_id)}"
         for index, item in enumerate(plans)])
    path_budget = deep_budget if deep_budget["status"] != "ok" else startup_budget
    if path_budget["status"] == "over":
        _announce_path_budget(path_budget)
        return _path_blocked_result(path_budget, report_dir)
    if path_budget["status"] == "tight" and startup_budget["status"] == "ok":
        _announce_path_budget(path_budget)
    results: list[dict] = []
    report_cases: list[dict] = []
    # 与 --compiled 同一条排程规则:只读并发,写用例(case_schedule 判定)串行。
    workers = int(getattr(args, "workers", 1) or 1)
    batches = schedule(plans, workers)
    concurrent = {index for batch in batches if len(batch) > 1 for index in batch}
    session_override, session_warning = "", ""
    if concurrent:
        session_override, session_warning = _parallel_session(args, workspace)

    def _run_one(index: int, round_index: int = 1) -> dict:
        item = plans[index]
        suffix = "" if round_index == 1 else f"-r{round_index}"
        run_id = f"{report_dir.name}-{index + 1:03d}-{_safe_id(item.case_id)}{suffix}"
        evidence_dir = f"{index + 1:03d}-{_safe_id(item.case_id)}"
        if round_index > 1:
            evidence_dir = f"{evidence_dir}/round-{round_index}"

        def _run_once(session=None):
            try:
                request = SimpleNamespace(
                    url=args.url, instruction=item.instruction, workspace=str(workspace),
                    role=item.role or args.role,
                    session=(session if session is not None else
                             (session_override if index in concurrent else args.session)),
                    risk_policy=args.risk_policy, allow_write=args.allow_write,
                    write_scope=args.write_scope or "",
                    allow_destructive=bool(getattr(args, "allow_destructive", False)),
                    run_id=run_id,
                    max_steps=args.max_steps, headed=args.headed, no_persist=args.no_persist,
                    no_session_refresh=(True if index in concurrent
                                        else getattr(args, "no_session_refresh", False)),
                    interactive_login=getattr(args, "interactive_login", True),
                    browser=getattr(args, "browser", "chromium"),
                    # 已编译的动作/断言直连执行:传 plan 对象就不会再用散文正则二次解析,
                    # 否则"预期结果"会被重新当成操作(TC01 的 check 就是这么来的)。
                    plan=AgentTestPlan.from_dict(item.plan),
                )
                return run_agent_test(request)
            except Exception as exc:  # noqa: BLE001 并发下一条崩了不拖垮同批
                return _env_error_result(item.case_id, item.title, run_id, exc)

        result = _retry_after_auth(
            _run_once(), args, workspace, str(args.url or ""),
            concurrent=index in concurrent, rerun=_run_once)
        result["case_id"] = item.case_id
        result["title"] = item.title
        evidence = _stash_evidence(result, report_dir, evidence_dir)
        result["trace"] = _trace_rel(evidence)
        return result, plan_report_case(item, cases[index], result,
                                        trace_rel=result["trace"], evidence=evidence)

    repeat = _repeat_count(args)
    rounds = [_run_batches(batches, _run_one)]
    for round_index in range(2, repeat + 1):
        rounds.append(_run_batches(
            batches, lambda index, r=round_index: _run_one(index, round_index=r)))
    outcomes = rounds[0]
    for index in range(len(plans)):
        result, row = outcomes[index]
        results.append(result)
        report_cases.append(row)
    report_cases.extend(deferred)
    coverage = coverage_report(plans, results, source_manifest)
    counts: dict[str, int] = {}
    for row in report_cases:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    statuses = {str(item.get("status") or "") for item in results}
    output_status = "PASSED" if results and statuses == {"PASSED"} else \
        "FAILED" if statuses & {"FAILED", "ENV_ERROR", "BLOCKED"} else "COMPLETED"
    # 与 --compiled 同一把门禁:弱断言占比过高/没有严格断言时整轮不能算通过。
    strict_gate = evaluate_strict_gate(report_cases,
                                       getattr(args, "min_strict_ratio", None))
    if strict_gate and strict_gate["status"] == "FAILED":
        output_status = "FAILED"
    stability = (_stability(rounds, [str(row.get("case_id") or "")
                                     for row in report_cases[:len(plans)]])
                 if repeat > 1 else None)
    output = {"status": output_status, "mode": "ui-only" if ui_only else "case",
              "report_dir": str(report_dir), "results": results, "coverage": coverage,
              "counts": counts, "cases": report_cases,
              "total": len(report_cases), "pass": counts.get("PASS", 0),
              "fail": counts.get("FAIL", 0),
              "partial_pass": counts.get("PARTIAL_PASS", 0),
              "skip": (len(report_cases) - counts.get("PASS", 0) - counts.get("FAIL", 0)
                       - counts.get("PARTIAL_PASS", 0)),
              "parallel": _parallel_note(workers, batches),
              "source_manifest": source_manifest}
    if session_warning:
        output["parallel"]["session_warning"] = session_warning
    # 跨层执行状态按实际评估结果如实落盘:api/db/event 有断言并真跑了才写 EXECUTED,
    # 有层需求但无 typed 断言写 REQUESTED_NO_ORACLE,没需求写 NOT_REQUESTED。
    for layer in ("api", "db", "event"):
        entries = [((row.get("layers") or {}).get(layer) or {})
                   for row in output["results"]]
        requested = any(entries)
        evaluated = any(entry.get("results") for entry in entries)             or any(str(entry.get("status") or "") in {"PASSED", "FAILED", "READY"}
                   for entry in entries)
        output[f"{layer}_execution"] = (
            "EXECUTED" if evaluated else "REQUESTED_NO_ORACLE" if requested else "NOT_REQUESTED")
    if path_budget["status"] != "ok":
        # 路径贴近上限但未越过:随 summary 留档,提醒下次把 workspace 挪短。
        output["path_budget"] = path_budget
    if strict_gate:
        output["quality_gate"] = strict_gate
    if stability:
        output["stability"] = stability
    # 与 --compiled 同口径:散文执行链也折算运行质量分并落盘,汇总页才有
    # 质量分/覆盖率/失败归因可读(否则只有 --compiled 的报告才有)。
    output["run_quality"] = score_run(output)
    (report_dir / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "summary.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        write_run_quality(report_dir)
    except Exception as exc:  # noqa: BLE001  评分失败不推翻执行结果
        output["run_quality_error"] = str(exc)
    try:
        from core.reporting import render_summary
        output["report"] = str(render_summary(report_dir))
    except Exception as exc:  # noqa: BLE001  报告渲染失败不推翻执行结果
        output["report_error"] = str(exc)
        (report_dir / "summary.json").write_text(
            json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="用例驱动的自主 UI 测试")
    parser.add_argument("--cases", required=True, help="xlsx/csv/json 用例文件，或 --compiled 时的 v2 目录/文件")
    parser.add_argument("--url", default="", help="被测系统地址；--compiled 时可省略，用用例 page 步骤")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--compiled", action="store_true",
                        help="按编译后的 v2 steps/oracles 直接执行，不再用散文正则二次解析")
    parser.add_argument("--source", action="append", help="代码、技术方案、数据库 schema 或目录，可重复")
    parser.add_argument("--only")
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
    parser.add_argument("--workers", type=int, default=1,
                        help="只读用例并发数(各自独立浏览器 context + 独立 run 目录);"
                             "写用例始终串行。默认 1 = 全串行")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"),
                        default="chromium",
                        help="浏览器内核;默认 Chromium。Firefox/WebKit 需先 "
                             "`playwright install firefox|webkit`,不承诺页面行为等价")
    parser.add_argument("--profiles",
                        help="多环境/多账号:逗号分隔的 profile 名,同一套用例逐环境执行,"
                             "产物分别落 <report>/env-<名>/,并写 matrix.json 汇总")
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--interactive-login", action="store_true", default=True)
    parser.add_argument("--no-persist", action="store_true")
    parser.add_argument("--no-session-refresh", action="store_true")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--min-strict-ratio", type=float, default=None,
                        help="本轮最低严格断言占比(0~1);低于阈值整轮判 FAILED,"
                             "并在 summary.quality_gate 留档")
    parser.add_argument("--repeat", type=int, default=1,
                        help="同一批用例重复执行轮数(默认 1);多轮结果不一致的用例"
                             "标记为 flaky,写入 summary.stability")
    parser.add_argument("--allow-unresolved", action="store_true",
                        help="编译诊断命中阻断项时仍强行执行(默认转 NEEDS_INPUT)")
    parser.add_argument("--confirmations",
                        help="人工确认文件(yaml):case_id + 原文预期 + PASS/FAIL")
    parser.add_argument("--top", type=int, default=None,
                        help="只执行风险分最高的 N 条用例(同分按原顺序稳定截断)")
    parser.add_argument("--min-priority", default=None,
                        help="只保留有效优先级不低于该级的用例(P0/P1/P2/P3;"
                             "人工 level 优先于 risk_score 建议)")
    parser.add_argument("--risk-config", default=None,
                        help="可选风险配置(yaml/json):module_criticality 与 defect_history")
    args = parser.parse_args()
    if args.top is not None and args.top < 1:
        parser.error("--top 必须为正整数")
    if args.min_priority is not None and args.min_priority.strip().upper() not in {
            "P0", "P1", "P2", "P3"}:
        parser.error("--min-priority 必须是 P0/P1/P2/P3")
    if args.min_strict_ratio is not None and not 0.0 <= args.min_strict_ratio <= 1.0:
        parser.error("--min-strict-ratio 必须在 0 到 1 之间")
    if not 1 <= args.repeat <= 20:
        parser.error("--repeat 必须在 1 到 20 之间")
    result = execute(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"PASSED", "PLANNED", "COMPLETED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
