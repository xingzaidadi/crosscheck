"""Unified URL + case-file UI runner with workspace skill discovery."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.business_skill import match_skill, write_context  # noqa: E402
from core.case_orchestration import build_case_plans  # noqa: E402
from core.case_source import read_cases  # noqa: E402
from core.profile import list_profiles, load_profile  # noqa: E402
from core.config import site_credentials  # noqa: E402
from core.login import ensure_session, LoginError  # noqa: E402
from core.workspace import set_workspace  # noqa: E402
from scripts.render_ui_report import render_summary  # noqa: E402


def _profile_for_url(workspace: Path, url: str):
    from urllib.parse import urlparse
    host = urlparse(url).netloc.lower()
    candidates = []
    for name in list_profiles():
        try:
            profile = load_profile(name)
        except (OSError, ValueError):
            continue
        if profile.base_url and urlparse(profile.base_url).netloc.lower() == host:
            score = 1
            path = urlparse(url).path or "/"
            probe_url = str((profile.defaults or {}).get("probe_url") or "")
            if probe_url and urlparse(probe_url).path and path.startswith(urlparse(probe_url).path):
                score += 10 + len(urlparse(probe_url).path)
            # 同一 host 下多系统(ebuy/migou/...)靠路径前缀区分;最长前缀得分最高,
            # 不再用 list_profiles 顺序打破平局。
            for prefix in (profile.defaults or {}).get("url_paths") or []:
                prefix = str(prefix or "")
                if prefix and path.startswith(prefix):
                    score += 10 + len(prefix)
            candidates.append((score, profile))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _profile_for(workspace: Path, url: str, site: str = ""):
    """选站点 profile:显式 --site 优先;没指定才按 URL 猜。

    同一 host 下常有多个系统(gou/ebuy/risk/...),路径前缀猜错会拿错登录态
    和凭据,整批用例全报 AUTH_REQUIRED。有 --site 就不再猜。
    """
    if site:
        return load_profile(str(site))
    return _profile_for_url(workspace, url)


def _prepare_auto_binding_candidates(cases_file: Path, url: str, workspace: Path) -> dict:
    """Persist conservative semantic action/oracle candidates for each source case.

    候选直接取新编译器的 plan(与真正执行同一份),避免评审界面和执行结果对不上;
    仍然只是 candidate,不自动执行、不自动批准。
    """
    from core.asset_store import AssetStore
    from core.asset_pipeline import create_candidate

    store = AssetStore(workspace / "knowledge_base" / "asset_candidates")
    raws = read_cases(cases_file)
    plans = build_case_plans(raws, url)
    rows = []
    for raw, plan in zip(raws, plans):
        actions = list(plan.plan.get("actions") or [])
        oracles = list(plan.plan.get("oracles") or [])
        unresolved = list(plan.plan.get("unresolved_expectations") or [])
        action_candidate = create_candidate({
            "case_id": plan.case_id, "title": raw.name,
            "page_url": plan.plan.get("url") or url,
            "actions": actions, "write_risk": bool(plan.plan.get("write_risk")),
            "source_steps": raw.steps_text,
            "required_review": ["page_entry", "action_semantics", "replay"],
        }, asset_type="ui_binding_candidate")
        store.save(action_candidate)
        oracle_candidate = create_candidate({
            "case_id": plan.case_id, "title": raw.name, "oracles": oracles,
            "unresolved_expectations": unresolved,
            "required_review": ["oracle_semantics", "proof", "coverage"],
        }, asset_type="ui_oracle_candidate")
        store.save(oracle_candidate)
        rows.append({"case_id": plan.case_id, "actions": len(actions), "oracles": len(oracles),
                     "unresolved": unresolved,
                     "action_candidate": action_candidate["asset_id"],
                     "oracle_candidate": oracle_candidate["asset_id"],
                     "auto_executable_read_only": bool(actions or oracles)
                     and not plan.plan.get("write_risk") and not unresolved})
    return {"cases": rows, "candidate_count": len(rows) * 2}


def _case_driven_namespace(args, workspace: Path, run_dir: Path,
                           session: str) -> argparse.Namespace:
    """把 ui-run 参数翻译成 case-run 的入参(散文用例 → 新编译器 → agent 执行)。"""
    return argparse.Namespace(
        cases=str(Path(args.cases).resolve()), url=args.url, workspace=str(workspace),
        compiled=False, source=None, only=args.only,
        role="default", session=session or None,
        risk_policy="authorized_write" if args.allow_write else "read_only",
        allow_write=args.allow_write,
        read_only=bool(getattr(args, "read_only", False)),
        allow_destructive=bool(getattr(args, "allow_destructive", False)),
        write_scope=args.write_scope or "", run_id=run_dir.name,
        max_steps=30, headed=args.headed, no_persist=True,
        # 登录态已由 ui-run 统一准备/续期;逐条用例不再重复检活。
        no_session_refresh=True, interactive_login=True,
        plan_only=False, confirmations=None,
        # 默认 UI-first 只跑识别为 UI 的用例;--include-non-ui 才把纯接口/DB 用例
        # 也交给执行器(如实记录其可执行性,不静默 DEFERRED)。
        ui_only=not bool(getattr(args, "include_non_ui", False)),
        include_non_ui=bool(getattr(args, "include_non_ui", False)),
    )


def _run_case_driven(args, workspace: Path, run_dir: Path, session: str) -> dict:
    """ui-run 的执行链:用例文件 → build_case_plans → run_agent_test → 同一份 HTML 报告。"""
    from scripts.case_run import execute as execute_cases
    result = execute_cases(_case_driven_namespace(args, workspace, run_dir, session),
                           report_dir=run_dir)
    result.setdefault("run_id", run_dir.name)
    result.setdefault("report", str(run_dir / "report.html"))
    result.setdefault("counts", {})
    result["mode"] = "ui-only"
    result["phase"] = "ui"
    # case_run 已按实际评估结果写入 api/db/event_execution;这里只补默认值,
    # 避免两层各算一遍后口径不一致。
    for layer in ("api", "db", "event"):
        result.setdefault(f"{layer}_execution", "NOT_REQUESTED")
    result["url"] = args.url
    result["source"] = str(Path(args.cases).resolve())
    return result


def _run_canonical_pilot(cases_file: Path, workspace: Path, suite_id: str, profile: str,
                         run_id: str) -> dict | None:
    """Import source cases to an isolated suite and invoke the canonical UI pilot."""
    suite_path = workspace / "suites" / suite_id
    command = [sys.executable, str(ROOT / "scripts" / "import_suite.py"), str(cases_file),
               "--workspace", str(workspace), "--suite-id", suite_id]
    if profile:
        command.extend(["--profile", profile])
    imported = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    if imported.returncode:
        return {"status": "IMPORT_FAILED", "stderr": imported.stderr, "stdout": imported.stdout}
    from scripts.ui_pilot import run as run_pilot
    pilot_args = argparse.Namespace(workspace=str(workspace), suite=str(suite_path), cases=str(cases_file),
                                    only=None, pilot_size=3, run_id=run_id, plan_only=False,
                                    no_session_refresh=False, no_resume=False)
    return run_pilot(pilot_args)


def main() -> int:
    parser = argparse.ArgumentParser(description="URL + 用例文件的一键 UI-first 测试入口")
    parser.add_argument("--cases", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--session")
    parser.add_argument("--skill")
    parser.add_argument("--run-id")
    parser.add_argument("--only")
    parser.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                        help="写操作默认放开;--no-allow-write 显式关闭")
    parser.add_argument("--read-only", action="store_true",
                        help="显式关闭写操作(等价 --no-allow-write)")
    parser.add_argument("--include-non-ui", action="store_true",
                        help="同时执行未识别为 UI 的接口/数据库用例(如实记录结果)")
    parser.add_argument("--allow-destructive", action="store_true",
                        help="在 --allow-write 之上再放行删除/作废类不可逆动作(仅限测试环境)")
    parser.add_argument("--write-scope", help="写操作安全声明；必须明确测试数据、允许动作和清理策略")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--ensure-login", action="store_true",
                        help="兼容参数；匹配到 profile 时默认检活并续期登录态")
    parser.add_argument("--no-session-refresh", action="store_true",
                        help="仅复用现有登录态，不做检活或续期")
    parser.add_argument("--visual-baselines")
    parser.add_argument("--visual-threshold", type=float, default=0.0)
    args = parser.parse_args()

    workspace = Path(args.workspace).resolve()
    set_workspace(workspace)
    cases_path = Path(args.cases).resolve()
    if not cases_path.is_file():
        result = {"status": "NEEDS_INPUT", "missing_information": [
            {"field": "cases", "message": f"用例文件不存在：{cases_path}"}],
                  "run_id": args.run_id or f"ui_run_{time.strftime('%Y%m%d_%H%M%S')}",
                  "report": ""}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1
    skill = match_skill(workspace, args.url, skill_id=args.skill or "")
    profile = _profile_for_url(workspace, args.url)
    session = args.session or (profile.session_file if profile else "")
    session_action = "not_configured"
    if profile and not args.no_session_refresh:
        try:
            session = ensure_session(profile, site_credentials(profile.site), session_file=session)
            session_action = "reused_or_refreshed"
        except (LoginError, OSError, ValueError) as exc:
            session_action = f"blocked: {exc}"
    elif session and Path(session).is_file():
        session_action = "reused_existing_unchecked"
    elif session:
        session_action = "missing"
    context = {
        "url": args.url,
        "cases": str(Path(args.cases).resolve()),
        "workspace": str(workspace),
        "profile": profile.site if profile else "",
        "session": session,
        "business_skill": skill.context(args.url) if skill else None,
        "available_profiles": list_profiles(),
        "session_policy": "validate_then_reuse_or_refresh" if profile and not args.no_session_refresh
        else "reuse_existing_without_refresh",
        "session_action": session_action,
    }
    run_id = args.run_id or f"ui_run_{time.strftime('%Y%m%d_%H%M%S')}"
    binding_candidates = _prepare_auto_binding_candidates(cases_path, args.url, workspace)
    run_dir = workspace / "reports" / "ui-tests" / run_id
    from core.observability import configure as _configure_log
    _configure_log(run_dir=run_dir)
    context_path = write_context(run_dir / "context.json", context)
    if session_action.startswith("blocked:") or session_action == "missing":
        from core.case_source import read_cases
        raw_cases = read_cases(Path(args.cases)) if Path(args.cases).is_file() else []
        wanted = {item.strip() for item in (args.only or "").split(",") if item.strip()}
        if wanted:
            raw_cases = [case for case in raw_cases if case.case_id in wanted or case.name in wanted]
        cases = [{"case_id": case.case_id, "title": case.name, "verdict": "BLOCKED",
                  "reason": f"登录准备失败：{session_action}",
                  "source_steps": case.steps_text, "source_expected": case.expected_text,
                  "source_preconditions": case.preconditions, "source_module": case.module,
                  "execution": {}, "acceptance": {"coverage": 0.0, "verdict": "NOT_RUN"},
                  "evidence": {}} for case in raw_cases]
        result = {"status": "BLOCKED", "mode": "ui-only", "phase": "ui",
                  "api_execution": "NOT_EXECUTED", "db_execution": "NOT_EXECUTED",
                  "run_id": run_id, "reason": session_action,
                  "counts": {"BLOCKED": len(cases)}, "cases": cases,
                  "report": str(run_dir / "report.html")}
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
        render_summary(run_dir)
    else:
        result = _run_case_driven(args, workspace, run_dir, session or "")
        result["binding_candidates"] = binding_candidates
        result["canonical_pilot"] = {
            "status": "CANDIDATES_CREATED",
            "reason": "候选 binding/oracle 已生成；正式套件仍需回放证据和 human_verified 审批",
            "candidate_count": binding_candidates["candidate_count"],
        }
        result["formal_readiness"] = "PILOT_ONLY_REVIEW_REQUIRED_FOR_FORMAL_PASS"
        if skill:
            cases = result.get("cases") or []
            status = "HEALTHY" if cases and all(item.get("verdict") == "PASS" for item in cases) \
                else "DEGRADED" if cases else "UNVERIFIED"
            evidence = [str(Path(result["report"]).relative_to(workspace))] if result.get("report") else []
            skill.record_health(status=status, evidence=evidence, run_id=run_id)
    result["intake_context"] = str(context_path)
    result["business_skill"] = skill.context(args.url) if skill else None
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 1 if result.get("status") == "NEEDS_INPUT" else (
        1 if any(key in (result.get("counts") or {}) for key in ("FAIL", "ENV_ERROR")) else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
