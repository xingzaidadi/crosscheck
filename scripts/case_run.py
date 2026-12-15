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
from core.run_quality import score_run, write_run_quality  # noqa: E402
from core.session_keepalive import (  # noqa: E402
    classify_login_wall,
    keepalive,
    remediation_for,
    should_retry_auth,
)
from core.suite_plan import classify_case  # noqa: E402
from core.write_cleanup import append_registry, check_residue  # noqa: E402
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
        return ensure_session(profile, creds, session_file=session) or session, ""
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
}


def _blocking_issues(case: dict, *, allow_write: bool, write_scope: str) -> list[dict]:
    blocking: list[dict] = []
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


def _execute_compiled(args, workspace: Path, report_dir: Path) -> dict:
    """Run compiled v2 cases straight from their steps/oracles (no prose pass)."""
    cases = load_compiled_cases(args.cases)
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        cases = [case for case in cases
                 if str(case.get("case_id")) in wanted or str(case.get("title")) in wanted]
    # --url 指向另一环境时,把用例里的绝对 URL 换到该 origin(路径不变)。
    if args.url:
        from core.environments import retarget_cases
        cases = retarget_cases(cases, args.url)
    # 前后端代码/方案/库结构是只读证据:编入清单随报告留档,并抽出
    # 接口契约与前端选择器绑定;绑定注入编译步骤,参与真实执行。
    sources = [item for item in (getattr(args, "source", None) or []) if item]
    source_manifest = ingest_sources(
        sources, report_dir / "source_manifest.json") if sources else {}
    bindings = _source_bindings(source_manifest)
    if bindings:
        from core.source_bindings import apply_bindings_to_steps
        for case in cases:
            case["steps"] = apply_bindings_to_steps(case.get("steps"), bindings)
    plan_payload = {"schema_version": 2, "cases": []}
    if bindings:
        plan_payload["ui_bindings"] = {"count": len(bindings), "source": "frontend_source"}
    if source_manifest:
        plan_payload["source_manifest"] = source_manifest
    plans = []
    for case in cases:
        plan = build_plan_from_case(
            case, url=args.url or "", role=args.role,
            risk_policy=args.risk_policy, allow_write=args.allow_write,
            write_scope=args.write_scope or "")
        plans.append(plan)
        plan_payload["cases"].append(plan.to_dict())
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

    def _run_one(index: int) -> tuple[dict, dict, int]:
        case, plan = cases[index], plans[index]
        case_id = str(case.get("case_id") or f"case-{index + 1}")
        run_id = f"{report_dir.name}-{index + 1:03d}-{case_id.replace('/', '-')}"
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
        evidence = _stash_evidence(result, report_dir, case_id)
        if writing:
            cleanup = check_residue(workspace, case, run_id)
            cleanup["before_targets"] = (before or {}).get("targets") or []
            result["cleanup"] = cleanup
            cleanup_path = report_dir / "cases" / case_id / "cleanup.json"
            cleanup_path.parent.mkdir(parents=True, exist_ok=True)
            cleanup_path.write_text(
                json.dumps(cleanup, ensure_ascii=False, indent=2), encoding="utf-8")
            evidence["data"].append(f"cases/{case_id}/cleanup.json")
            append_registry(report_dir, cleanup)
            if cleanup["status"] == "FAILED":
                # 残留 > 0:写用例的结果不可交付,技术状态直接改 FAIL。
                result["status"] = "FAILED"
                result["error"] = cleanup["message"]
        result["trace"] = _trace_rel(evidence)
        return result, to_report_case(case, result, evidence=evidence,
                                      confirmations=confirmations), 0

    outcomes = _run_batches(batches, _run_one)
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
    summary = {
        "schema_version": 2,
        "run_id": report_dir.name,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "compiled",
        "status": output_status,
        "total": len(report_cases),
        "pass": verdicts.count("PASS"),
        "fail": verdicts.count("FAIL"),
        "needs_input": gated,
        "skip": len(verdicts) - verdicts.count("PASS") - verdicts.count("FAIL"),
        "cases": report_cases,
        "results": results,
        "coverage": coverage,
    }
    if source_manifest:
        summary["source_manifest"] = source_manifest
    parallel = _parallel_note(workers, batches)
    if session_warning:
        parallel["session_warning"] = session_warning
    summary["parallel"] = parallel
    summary["run_quality"] = score_run(summary)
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
            "run_quality": summary["run_quality"]}


def _source_bindings(manifest: dict) -> list[dict]:
    """取出 ingest_sources 抽出的前端 UI 绑定;没有就返回空列表(不猜测)。"""
    path = str(((manifest or {}).get("analysis") or {}).get("ui_bindings", {}).get("path") or "")
    if not path:
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(data.get("bindings") or [])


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
    workspace.mkdir(parents=True, exist_ok=True)
    if report_dir is None:
        report_dir = workspace / "reports" / "case-runs" / (
            args.run_id or f"case_run_{time.strftime('%Y%m%d_%H%M%S')}")
    else:
        report_dir = Path(report_dir).resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    # 多环境/多账号:同一套用例逐 profile 执行,各自独立报告目录 + matrix.json 汇总。
    if getattr(args, "profiles", ""):
        return run_profile_matrix(args, workspace, report_dir)
    if getattr(args, "compiled", False):
        return _execute_compiled(args, workspace, report_dir)
    if not args.url:
        return {"status": "NEEDS_INPUT", "report_dir": str(report_dir),
                "missing": [{"field": "url", "message": "未编译用例需要 --url"}]}
    cases = read_cases(args.cases)
    wanted = {item.strip() for item in (getattr(args, "only", None) or "").split(",")
              if item.strip()}
    if wanted:
        cases = [case for case in cases if case.case_id in wanted or case.name in wanted]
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
                             write_scope=args.write_scope or "")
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
    results: list[dict] = []
    report_cases: list[dict] = []
    # 与 --compiled 同一条排程规则:只读并发,写用例(case_schedule 判定)串行。
    workers = int(getattr(args, "workers", 1) or 1)
    batches = schedule(plans, workers)
    concurrent = {index for batch in batches if len(batch) > 1 for index in batch}
    session_override, session_warning = "", ""
    if concurrent:
        session_override, session_warning = _parallel_session(args, workspace)

    def _run_one(index: int) -> dict:
        item = plans[index]
        run_id = f"{report_dir.name}-{index + 1:03d}-{_safe_id(item.case_id)}"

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
        evidence = _stash_evidence(result, report_dir, f"{index + 1:03d}-{_safe_id(item.case_id)}")
        result["trace"] = _trace_rel(evidence)
        return result, plan_report_case(item, cases[index], result, evidence=evidence)

    outcomes = _run_batches(batches, _run_one)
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
    output = {"status": output_status, "mode": "ui-only" if ui_only else "case",
              "report_dir": str(report_dir), "results": results, "coverage": coverage,
              "counts": counts, "cases": report_cases,
              "total": len(report_cases), "pass": counts.get("PASS", 0),
              "fail": counts.get("FAIL", 0),
              "skip": len(report_cases) - counts.get("PASS", 0) - counts.get("FAIL", 0),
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
    (report_dir / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "summary.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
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
    parser.add_argument("--allow-unresolved", action="store_true",
                        help="编译诊断命中阻断项时仍强行执行(默认转 NEEDS_INPUT)")
    parser.add_argument("--confirmations",
                        help="人工确认文件(yaml):case_id + 原文预期 + PASS/FAIL")
    args = parser.parse_args()
    result = execute(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"PASSED", "PLANNED", "COMPLETED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
