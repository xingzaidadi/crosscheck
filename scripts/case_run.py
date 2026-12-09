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
from core.case_orchestration import build_case_plans, coverage_report  # noqa: E402
from core.case_source import read_cases  # noqa: E402
from core.case_transaction import (  # noqa: E402
    diff_snapshots,
    parse_phase,
    phase_mutations,
    snapshot,
    transaction_summary,
)
from core.data_fixtures import (  # noqa: E402
    apply_overrides,
    env_overrides,
    load_fixtures,
    materialize_case,
)
from core.manual_confirmations import load_confirmations  # noqa: E402
from core.write_policy import validate_write_cli  # noqa: E402
from scripts.agent_test import run as run_agent_test  # noqa: E402
from scripts.case_phases import (  # noqa: E402
    case_page,
    cleanup_fixtures,
    fixture_ids,
    run_inline_phase,
    run_phase_plans,
)


def _compiled_request(plan, args, workspace, run_id) -> SimpleNamespace:
    return SimpleNamespace(
        url=plan.url or args.url, instruction=plan.source_instruction,
        workspace=str(workspace), role=plan.role or args.role,
        session=args.session, risk_policy=args.risk_policy, allow_write=args.allow_write,
        write_scope=args.write_scope or "", run_id=run_id,
        max_steps=args.max_steps, headed=args.headed, no_persist=args.no_persist,
        no_session_refresh=args.no_session_refresh,
        interactive_login=getattr(args, "interactive_login", False),
        plan=plan,
    )


def _fixture_dir(args) -> Path:
    if getattr(args, "fixtures", None):
        return Path(args.fixtures)
    return ROOT / "cases" / "fixtures"


def _blocked_row(case: dict, status: str, reason: str,
                 missing: list[str], refs: list[str] | None = None) -> dict:
    return {
        "case_id": str(case.get("case_id") or ""),
        "title": str(case.get("title") or ""),
        "verdict": "BLOCKED", "status": status, "reason": reason,
        "risk": str(case.get("risk") or ""),
        "strict_oracles": 0, "weak_oracles": 0,
        "execution": {"technical_verdict": "BLOCKED", "actions_replayed": [],
                      "duration_s": 0, "error": ""},
        "acceptance": {"verdict": "BLOCKED", "gate": {}, "results": [],
                       "unresolved": [], "coverage": 0.0},
        "evidence": {}, "layers": {}, "agent_run_id": "", "report_dir": "",
        "data_missing": missing, "data_refs": refs or [], "failure_class": "data",
    }


def _data_missing_row(case: dict, missing: list[str], refs: list[str]) -> dict:
    return _blocked_row(case, "DATA_MISSING",
                        "缺少数据准备：" + ", ".join(missing), missing, refs)


def _execute_compiled(args, workspace: Path, report_dir: Path) -> dict:
    """Run compiled v2 cases straight from their steps/oracles (no prose pass)."""
    cases = load_compiled_cases(args.cases)
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        cases = [case for case in cases
                 if str(case.get("case_id")) in wanted or str(case.get("title")) in wanted]
    fixtures = apply_overrides(load_fixtures(_fixture_dir(args)), env_overrides())
    plan_payload = {"schema_version": 2, "cases": []}
    plans = []
    prepared: list[tuple[dict, object, list[str], list[str]]] = []
    for case in cases:
        missing: list[str] = []
        refs: list[str] = []
        if fixtures or "${data." in json.dumps(case, ensure_ascii=False):
            # ${data.xxx} 展开；缺数据的用例不跑页面，报告里归为「数据问题」。
            case, resolution = materialize_case(case, fixtures)
            missing, refs = resolution.missing, resolution.refs
        plan = build_plan_from_case(
            case, url=args.url or "", role=args.role,
            risk_policy=args.risk_policy, allow_write=args.allow_write,
            write_scope=args.write_scope or "")
        plans.append(plan)
        prepared.append((case, plan, missing, refs))
        plan_payload["cases"].append(plan.to_dict())
    (report_dir / "compiled_plan.json").write_text(
        json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if getattr(args, "plan_only", False):
        coverage = compiled_coverage([item[0] for item in prepared],
                                     [{"status": "PLANNED"}] * len(prepared))
        (report_dir / "coverage.json").write_text(
            json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"status": "PLANNED", "report_dir": str(report_dir), "coverage": coverage,
                "plans": plan_payload}
    results: list[dict] = []
    report_cases: list[dict] = []
    confirmations = load_confirmations(getattr(args, "confirmations", None))
    phase_settings = {
        "workspace": str(workspace), "session": args.session, "role": args.role,
        "max_steps": args.max_steps, "headed": args.headed,
        "no_session_refresh": args.no_session_refresh,
        "write_scope": args.write_scope or "", "fixtures": fixtures,
        "fixture_dir": str(_fixture_dir(args)),
    }
    for index, (case, plan, missing, refs) in enumerate(prepared, start=1):
        case_id = str(case.get("case_id") or f"case-{index}")
        run_id = f"{report_dir.name}-{index:03d}-{case_id.replace('/', '-')}"
        ids = fixture_ids(case)
        before = snapshot(fixtures, ids)
        transaction: dict = {"setup": [], "teardown": [], "data_changes": []}
        row: dict | None = None
        attempted_here: list[str] = []
        try:
            if missing:
                row = _data_missing_row(case, missing, refs)
                report_cases.append(row)
                results.append({"case_id": case_id, "title": plan.title,
                                "status": "DATA_MISSING", "data_missing": missing,
                                "data_refs": refs})
                continue
            setup_entries = run_phase_plans(case, "setup",
                                            settings=phase_settings, run_id=run_id)
            transaction["setup"].extend(setup_entries)
            attempted_here = [str(item.get("fixture") or "") for item in setup_entries
                              if not item.get("skip")]
            failed = [item for item in setup_entries
                      if not item.get("skip") and not item.get("ok")]
            if failed:
                missing_setup = [ref for item in failed
                                 for ref in (item.get("missing") or [])]
                details = "; ".join(str(item.get("error") or item.get("reason")
                                        or "setup 失败") for item in failed)
                row = (_data_missing_row(case, missing_setup, refs) if missing_setup
                       else _blocked_row(case, "BLOCKED", "setup 失败：" + details, []))
                report_cases.append(row)
                results.append({"case_id": case_id, "title": plan.title,
                                "status": row["status"],
                                "data_missing": missing_setup, "data_refs": refs})
                continue
            if fixtures:
                # setup 可能更新了 fixture 状态，重新展开以读到最新数据。
                case, _ = materialize_case(case, fixtures)
            plan = build_plan_from_case(
                case, url=args.url or "", role=args.role,
                risk_policy=args.risk_policy, allow_write=args.allow_write,
                write_scope=args.write_scope or "")
            result = run_agent_test(_compiled_request(plan, args, workspace, run_id))
            result["case_id"] = case_id
            result["title"] = plan.title
            trace_rel = ""
            agent_dir = Path(str(result.get("report_dir") or ""))
            if agent_dir.is_dir():
                dest = report_dir / "cases" / case_id
                dest.mkdir(parents=True, exist_ok=True)
                for name in ("trace.json", "before.png", "after.png"):
                    src = agent_dir / "evidence" / name
                    if src.is_file():
                        shutil.copy2(src, dest / name)
                if (dest / "trace.json").is_file():
                    trace_rel = f"cases/{case_id}/trace.json"
            result["trace"] = trace_rel
            results.append(result)
            row = to_report_case(case, result, trace_rel=trace_rel,
                                 confirmations=confirmations)
            report_cases.append(row)
        finally:
            try:
                if attempted_here:
                    transaction["teardown"].extend(
                        cleanup_fixtures(attempted_here,
                                         settings=phase_settings, run_id=run_id))
                if any("steps" in spec for spec in parse_phase(case, "teardown")):
                    transaction["teardown"].append(run_inline_phase(
                        case, "teardown", settings=phase_settings,
                        run_id=f"{run_id}-teardown", page=case_page(case)))
            finally:
                transaction["data_changes"] = diff_snapshots(
                    before, snapshot(fixtures, ids))
                transaction["mutations"] = phase_mutations(transaction)
                if row is not None:
                    row["transaction"] = transaction
    coverage = compiled_coverage([item[0] for item in prepared], results)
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
        "skip": len(verdicts) - verdicts.count("PASS") - verdicts.count("FAIL"),
        "data_missing": sum(1 for item in results
                            if str(item.get("status")) == "DATA_MISSING"),
        "transaction": transaction_summary(report_cases),
        "cases": report_cases,
        "results": results,
        "coverage": coverage,
    }
    (report_dir / "coverage.json").write_text(
        json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = ""
    try:
        from scripts.render_ui_report import render_summary
        report_path = str(render_summary(report_dir))
    except Exception as exc:  # noqa: BLE001  报告渲染失败不推翻执行结果
        summary["report_error"] = str(exc)
        (report_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": output_status, "report_dir": str(report_dir),
            "results": results, "coverage": coverage, "report": report_path}


def execute(args) -> dict:
    workspace = Path(args.workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    report_dir = workspace / "reports" / "case-runs" / (args.run_id or f"case_run_{time.strftime('%Y%m%d_%H%M%S')}")
    report_dir.mkdir(parents=True, exist_ok=True)
    if getattr(args, "compiled", False):
        return _execute_compiled(args, workspace, report_dir)
    if not args.url:
        return {"status": "NEEDS_INPUT", "report_dir": str(report_dir),
                "missing": [{"field": "url", "message": "未编译用例需要 --url"}]}
    cases = read_cases(args.cases)
    sources = [item for item in (args.source or []) if item]
    source_manifest = ingest_sources(sources, report_dir / "source_manifest.json")
    plans = build_case_plans(cases, args.url, source_manifest)
    plan_payload = {"schema_version": 1, "cases": [item.to_dict() for item in plans],
                    "source_manifest": str(report_dir / "source_manifest.json")}
    (report_dir / "case_plan.json").write_text(json.dumps(plan_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.plan_only:
        coverage = coverage_report(plans, source_manifest=source_manifest)
        (report_dir / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"status": "PLANNED", "report_dir": str(report_dir), "coverage": coverage,
                "source_manifest": source_manifest}
    results = []
    for index, item in enumerate(plans, start=1):
        request = SimpleNamespace(
            url=args.url, instruction=item.instruction, workspace=str(workspace), role=item.role or args.role,
            session=args.session, risk_policy=args.risk_policy, allow_write=args.allow_write,
            write_scope=args.write_scope or "",
            run_id=f"{report_dir.name}-{index:03d}-{item.case_id.replace('/', '-')}",
            max_steps=args.max_steps, headed=args.headed, no_persist=args.no_persist,
            no_session_refresh=args.no_session_refresh, interactive_login=args.interactive_login,
        )
        result = run_agent_test(request)
        result["case_id"] = item.case_id
        result["title"] = item.title
        results.append(result)
    coverage = coverage_report(plans, results, source_manifest)
    statuses = {str(item.get("status") or "") for item in results}
    output_status = "PASSED" if results and statuses == {"PASSED"} else \
        "FAILED" if statuses & {"FAILED", "ENV_ERROR", "BLOCKED"} else "COMPLETED"
    output = {"status": output_status,
              "report_dir": str(report_dir), "results": results, "coverage": coverage,
              "source_manifest": source_manifest}
    (report_dir / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "summary.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="用例驱动的自主 UI 测试")
    parser.add_argument("--cases", required=True, help="xlsx/csv/json 用例文件，或 --compiled 时的 v2 目录/文件")
    parser.add_argument("--url", default="", help="被测系统地址；--compiled 时可省略，用用例 page 步骤")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--compiled", action="store_true",
                        help="按编译后的 v2 steps/oracles 直接执行，不再用散文正则二次解析")
    parser.add_argument("--fixtures", help="fixture 目录；默认 cases/fixtures")
    parser.add_argument("--source", action="append", help="代码、技术方案、数据库 schema 或目录，可重复")
    parser.add_argument("--only")
    parser.add_argument("--role", default="default")
    parser.add_argument("--session")
    parser.add_argument("--risk-policy", choices=("read_only", "authorized_write"), default="read_only")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--write-scope")
    parser.add_argument("--run-id")
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--interactive-login", action="store_true", default=True)
    parser.add_argument("--no-persist", action="store_true")
    parser.add_argument("--no-session-refresh", action="store_true")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--confirmations",
                        help="人工确认文件(yaml):case_id + 原文预期 + PASS/FAIL")
    args = parser.parse_args()
    write_error = validate_write_cli(args.risk_policy, args.allow_write, args.write_scope)
    if write_error:
        parser.error(write_error)
    result = execute(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"PASSED", "PLANNED", "COMPLETED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
