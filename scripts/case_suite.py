"""Regression suite runner: one command replays the frozen v2 case set.

Unlike the root ``run_suite.py`` (a separate suite-DSL engine), this entrypoint
executes *compiled v2 cases* through the same agent runtime as
``scripts/case_run.py --compiled``, and adds suite-level concerns:

* a manifest (``cases/regression/suite.yaml``) that groups cases and declares
  whether a group contains write operations;
* write groups require an explicit ``--allow-write`` plus a non-empty scope
  before anything is replayed;
* per-case evidence is copied into ``cases/<case_id>/`` and a unified
  ``summary.json`` / ``coverage.json`` / HTML report is written.

The manifest format is intentionally flat so a new regression case only needs
a YAML file dropped into the matched directory.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_execution import (  # noqa: E402
    build_plan_from_case,
    compiled_coverage,
    load_compiled_cases,
    to_report_case,
)
from core.case_transaction import (  # noqa: E402
    diff_snapshots,
    parse_phase,
    phase_mutations,
    plan_phases,
    snapshot,
    transaction_summary,
)
from core.case_v2 import validate_v2  # noqa: E402
from core.data_fixtures import (  # noqa: E402
    apply_overrides,
    env_overrides,
    load_fixtures,
    materialize_case,
)
from scripts.agent_test import run as run_agent_test  # noqa: E402
from scripts.case_phases import (  # noqa: E402
    case_page,
    cleanup_fixtures,
    fixture_ids,
    run_fixture_phase,
    run_inline_phase,
    run_phase_plans,
)


@dataclass
class SuiteCase:
    case: dict
    group: str
    path: str
    order: int = 0
    write: bool = False
    tags: list[str] = field(default_factory=list)

    @property
    def case_id(self) -> str:
        return str(self.case.get("case_id") or "")


def _load_yaml(path: Path):
    import yaml
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_manifest(suite_path: str | Path) -> tuple[Path, dict]:
    """Load the suite manifest; a directory path means ``<dir>/suite.yaml``."""
    path = Path(suite_path)
    if path.is_dir():
        path = path / "suite.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"suite manifest not found: {path}")
    manifest = _load_yaml(path) or {}
    if not isinstance(manifest, dict):
        raise ValueError("suite manifest must be a mapping")
    if not isinstance(manifest.get("groups"), dict) or not manifest["groups"]:
        raise ValueError("suite manifest requires a non-empty groups mapping")
    return path, manifest


def discover_cases(suite_path: str | Path, manifest: dict | None = None) -> list[SuiteCase]:
    """Expand each group's glob patterns into compiled v2 cases.

    Raises on duplicate case ids so a half-copied file cannot silently shadow a
    real regression case.
    """
    path, manifest = (Path(suite_path), manifest) if manifest else \
        load_manifest(suite_path)
    base = path.parent
    seen: dict[str, str] = {}
    entries: list[SuiteCase] = []
    for group_name, group in manifest["groups"].items():
        group = group or {}
        patterns = group.get("match") or []
        if isinstance(patterns, str):
            patterns = [patterns]
        order_base = int(group.get("order") or 0)
        files: list[Path] = []
        for pattern in patterns:
            files.extend(sorted(base.glob(str(pattern))))
        for file in files:
            if not file.is_file() or file.suffix.lower() not in {".yaml", ".yml", ".json"}:
                continue
            for case in load_compiled_cases(file):
                case_id = str(case.get("case_id") or "")
                if not case_id:
                    raise ValueError(f"case without case_id in {file}")
                if case_id in seen:
                    raise ValueError(
                        f"duplicate case_id {case_id!r}: {seen[case_id]} and {file}")
                seen[case_id] = str(file)
                entries.append(SuiteCase(
                    case=case, group=str(group_name), path=str(file),
                    order=order_base + len(entries),
                    write=bool(group.get("write")),
                    tags=[str(tag) for tag in group.get("tags") or []],
                ))
    entries.sort(key=lambda item: (item.order, item.case_id))
    return entries


def select_cases(entries: list[SuiteCase], groups: str | None = None,
                 only: str | None = None) -> list[SuiteCase]:
    selected = entries
    if groups:
        wanted = {item.strip() for item in groups.split(",") if item.strip()}
        unknown = wanted - {entry.group for entry in entries}
        if unknown:
            raise ValueError(f"unknown suite group(s): {', '.join(sorted(unknown))}")
        selected = [entry for entry in selected if entry.group in wanted]
    if only:
        wanted_ids = {item.strip() for item in only.split(",") if item.strip()}
        selected = [entry for entry in selected
                    if entry.case_id in wanted_ids
                    or str(entry.case.get("title") or "") in wanted_ids]
    return selected


def validate_entries(entries: list[SuiteCase]) -> list[dict]:
    """Static v2 validation for every discovered case; never silently skip."""
    issues = []
    for entry in entries:
        errors = validate_v2(entry.case)
        if errors:
            issues.append({"case_id": entry.case_id, "path": entry.path,
                           "errors": errors})
    return issues


def _write_risk(case: dict) -> bool:
    value = case.get("write_risk")
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"write", "delete", "true", "1", "yes"}


def _request(plan, settings: dict, run_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        url=plan.url or settings["url"],
        instruction=plan.source_instruction,
        workspace=settings["workspace"],
        role=plan.role or settings["role"],
        session=settings["session"],
        risk_policy=settings["risk_policy"],
        allow_write=settings["allow_write"],
        write_scope=settings["write_scope"],
        run_id=run_id,
        max_steps=settings["max_steps"],
        headed=settings["headed"],
        no_persist=True,
        no_session_refresh=settings["no_session_refresh"],
        interactive_login=False,
        plan=plan,
    )


def _copy_evidence(result: dict, case_dir: Path) -> str:
    source = Path(str(result.get("report_dir") or "")) / "evidence"
    case_dir.mkdir(parents=True, exist_ok=True)
    copied = False
    if source.is_dir():
        for name in ("trace.json", "before.png", "after.png"):
            item = source / name
            if item.is_file():
                shutil.copy2(item, case_dir / name)
                copied = True
    trace = case_dir / "trace.json"
    return f"{case_dir.parent.name}/{case_dir.name}/trace.json" if trace.is_file() else ""


def _blocked_row(entry: SuiteCase, case: dict, status: str, reason: str,
                 missing: list[str], refs: list[str] | None = None) -> dict:
    return {
        "case_id": entry.case_id, "title": str(case.get("title") or ""),
        "verdict": "BLOCKED", "status": status, "reason": reason,
        "risk": str(case.get("risk") or ""),
        "strict_oracles": 0, "weak_oracles": 0,
        "execution": {"technical_verdict": "BLOCKED", "actions_replayed": [],
                      "duration_s": 0, "error": ""},
        "acceptance": {"verdict": "BLOCKED", "gate": {}, "results": [],
                       "unresolved": [], "coverage": 0.0},
        "evidence": {}, "layers": {}, "agent_run_id": "",
        "report_dir": "",
        "suite_group": entry.group, "suite_duration_s": 0.0,
        "case_path": entry.path, "attempt": 1,
        "data_missing": missing,
        "data_refs": refs or [],
        "failure_class": "data",
    }


def run_case(entry: SuiteCase, settings: dict, suite_run_id: str) -> dict:
    """Execute one case and normalise it to the suite report row shape.

    事务语义：setup 失败则不跑主步骤；teardown 在 ``finally`` 执行，
    只记 ``cleanup_pending``，不翻转主用例结论。fixture 的 setup 被幂等跳过时，
    本用例不负责清理（数据由真正创建它的用例/套件收尾负责）。
    """
    case = entry.case
    safe_id = entry.case_id.replace("/", "-").replace("\\", "-")
    run_id = f"{suite_run_id}-{safe_id}"
    ids = fixture_ids(case)
    before = snapshot(settings.get("fixtures") or {}, ids)
    transaction: dict = {"setup": [], "teardown": [], "data_changes": []}
    row: dict | None = None
    attempted_here: list[str] = []
    try:
        prepared = case
        if settings.get("fixtures") or "${data." in json.dumps(case, ensure_ascii=False):
            # ${data.xxx} 展开；缺数据的用例不跑页面，直接记 DATA_MISSING，
            # 报告里归为「数据问题」而不是产品失败。
            prepared, resolution = materialize_case(case, settings["fixtures"])
            if not resolution.ok:
                row = _blocked_row(
                    entry, case, "DATA_MISSING",
                    "缺少数据准备：" + ", ".join(resolution.missing),
                    resolution.missing, resolution.refs)
                return {"entry": entry, "result": {"status": "DATA_MISSING"},
                        "row": row, "run_id": run_id}
        setup_entries = run_phase_plans(case, "setup", settings=settings, run_id=run_id)
        transaction["setup"].extend(setup_entries)
        attempted_here = [str(item.get("fixture") or "") for item in setup_entries
                          if not item.get("skip")]
        failed = [item for item in setup_entries
                  if not item.get("skip") and not item.get("ok")]
        if failed:
            missing = [ref for item in failed for ref in (item.get("missing") or [])]
            details = "; ".join(str(item.get("error") or item.get("reason") or "setup 失败")
                                for item in failed)
            row = _blocked_row(
                entry, case, "DATA_MISSING" if missing else "BLOCKED",
                ("缺少数据准备：" + ", ".join(missing)) if missing
                else "setup 失败：" + details, missing)
            return {"entry": entry, "result": {"status": row["status"]},
                    "row": row, "run_id": run_id}
        if settings.get("fixtures"):
            # setup 可能更新了 fixture 状态，重新展开以读到最新数据。
            prepared, _ = materialize_case(case, settings["fixtures"])
        plan = build_plan_from_case(
            prepared, url=settings["url"], role=settings["role"],
            risk_policy=settings["risk_policy"], allow_write=settings["allow_write"],
            write_scope=settings["write_scope"])
        started = time.time()
        result = run_agent_test(_request(plan, settings, run_id))
        duration = round(time.time() - started, 3)
        result.setdefault("case_id", entry.case_id)
        result.setdefault("title", str(prepared.get("title") or ""))
        case_dir = Path(settings["report_dir"]) / "cases" / safe_id
        trace_rel = _copy_evidence(result, case_dir)
        row = to_report_case(prepared, result, trace_rel=trace_rel)
        row["suite_group"] = entry.group
        row["suite_duration_s"] = duration
        row["case_path"] = entry.path
        row["attempt"] = 1
        return {"entry": entry, "result": result, "row": row, "run_id": run_id}
    finally:
        try:
            if attempted_here:
                transaction["teardown"].extend(
                    cleanup_fixtures(attempted_here, settings=settings, run_id=run_id))
            if any("steps" in spec for spec in parse_phase(case, "teardown")):
                transaction["teardown"].append(run_inline_phase(
                    case, "teardown", settings=settings,
                    run_id=f"{run_id}-teardown", page=case_page(case)))
        finally:
            transaction["data_changes"] = diff_snapshots(
                before, snapshot(settings.get("fixtures") or {}, ids))
            transaction["mutations"] = phase_mutations(transaction)
            if row is not None:
                row["transaction"] = transaction


def _status_of(rows: list[dict]) -> str:
    statuses = {str(row.get("status") or "") for row in rows}
    if rows and statuses == {"PASSED"}:
        return "PASSED"
    if statuses & {"FAILED", "ENV_ERROR", "BLOCKED", "AUTH_REQUIRED"}:
        return "FAILED"
    return "COMPLETED"


def aggregate(executed: list[dict], *, suite_meta: dict) -> dict:
    rows = [item["row"] for item in executed]
    cases = [item["entry"].case for item in executed]
    results = [item["result"] for item in executed]
    coverage = compiled_coverage(cases, results)
    passed = sum(1 for row in rows if str(row.get("status")) == "PASSED")
    failed = sum(1 for row in rows if str(row.get("status")) in
                 {"FAILED", "ENV_ERROR", "BLOCKED", "AUTH_REQUIRED"})
    data_missing = sum(1 for row in rows if str(row.get("status")) == "DATA_MISSING")
    skipped = len(rows) - passed - failed
    groups: dict[str, dict] = {}
    for row in rows:
        group = str(row.get("suite_group") or "default")
        bucket = groups.setdefault(group, {"total": 0, "pass": 0, "fail": 0, "skip": 0,
                                           "duration_s": 0.0})
        bucket["total"] += 1
        bucket["duration_s"] = round(bucket["duration_s"] + float(row.get("suite_duration_s") or 0), 3)
        status = str(row.get("status") or "")
        bucket["pass" if status == "PASSED" else
               "fail" if status in {"FAILED", "ENV_ERROR", "BLOCKED", "AUTH_REQUIRED"} else
               "skip"] += 1
    summary = {
        "schema_version": 2,
        "mode": "suite",
        "suite": suite_meta,
        "run_id": suite_meta["run_id"],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "status": _status_of(rows),
        "total": len(rows), "pass": passed, "fail": failed, "skip": skipped,
        "data_missing": data_missing,
        "groups": groups,
        "transaction": transaction_summary(rows),
        "cases": rows,
        "results": results,
        "coverage": coverage,
    }
    return summary


def _dry_run(entries: list[SuiteCase], settings: dict, suite_meta: dict) -> dict:
    planned = []
    for entry in entries:
        case = entry.case
        missing: list[str] = []
        if settings.get("fixtures"):
            case, resolution = materialize_case(case, settings["fixtures"])
            missing = resolution.missing
        plan = build_plan_from_case(
            case, url=settings["url"], role=settings["role"],
            risk_policy=settings["risk_policy"], allow_write=settings["allow_write"],
            write_scope=settings["write_scope"])
        planned.append({
            "case_id": entry.case_id,
            "title": str(entry.case.get("title") or ""),
            "group": entry.group,
            "path": entry.path,
            "write_risk": _write_risk(entry.case),
            "url": plan.url,
            "actions": plan.actions,
            "oracles": plan.oracles,
            "data_missing": missing,
            "transaction": {
                phase: [item.to_dict() for item in
                        plan_phases(entry.case, phase, settings.get("fixtures") or {})]
                for phase in ("setup", "teardown")},
        })
    return {"status": "PLANNED", "mode": "dry-run", "suite": suite_meta,
            "total": len(planned), "cases": planned}


def execute(args) -> dict:
    suite_path, manifest = load_manifest(args.suite)
    entries = discover_cases(suite_path, manifest)
    invalid = validate_entries(entries)
    if invalid:
        return {"status": "INVALID", "issues": invalid, "total": len(entries)}
    entries = select_cases(entries, args.groups, args.only)
    if not entries:
        return {"status": "NEEDS_INPUT", "message": "suite 选择后没有可执行用例"}
    needs_write = any(entry.write or _write_risk(entry.case)
                      or fixture_ids(entry.case) or any(
                          parse_phase(entry.case, phase)
                          for phase in ("setup", "teardown"))
                      for entry in entries)
    defaults = manifest.get("defaults") or {}
    write_scope = (args.write_scope or defaults.get("write_scope") or "").strip()
    if needs_write and not args.allow_write:
        return {"status": "NEEDS_INPUT",
                "message": "选中组包含写操作用例，必须显式传 --allow-write 并声明 --write-scope"}
    if needs_write and not write_scope:
        return {"status": "NEEDS_INPUT",
                "message": "写操作组必须提供非空 write_scope"}
    workspace = Path(args.workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    suite_run_id = args.run_id or (
        f"suite_{manifest.get('suite_id') or 'regression'}_{time.strftime('%Y%m%d_%H%M%S')}")
    report_dir = workspace / "reports" / "case-suites" / suite_run_id
    fixture_dir = Path(args.fixtures) if getattr(args, "fixtures", None) else \
        Path(suite_path).parent / "fixtures"
    if not getattr(args, "fixtures", None) and not fixture_dir.is_dir():
        # casebook 编译产物在 cases/regression/，数据契约统一放在 cases/fixtures/
        fixture_dir = ROOT / "cases" / "fixtures"
    fixtures = apply_overrides(load_fixtures(fixture_dir), env_overrides())
    settings = {
        "workspace": str(workspace),
        "url": args.url or str(manifest.get("base_url") or ""),
        "role": args.role,
        "session": args.session,
        "risk_policy": args.risk_policy or str(defaults.get("risk_policy") or "authorized_write"),
        "allow_write": bool(args.allow_write),
        "write_scope": write_scope,
        "max_steps": args.max_steps,
        "headed": args.headed,
        "no_session_refresh": args.no_session_refresh,
        "report_dir": str(report_dir),
        "fixtures": fixtures,
        "fixture_dir": str(fixture_dir),
    }
    suite_meta = {
        "suite_id": str(manifest.get("suite_id") or ""),
        "title": str(manifest.get("title") or ""),
        "manifest": str(suite_path),
        "run_id": suite_run_id,
        "groups": sorted({entry.group for entry in entries}),
        "selected": len(entries),
        "write_cases": sum(1 for entry in entries
                           if entry.write or _write_risk(entry.case)),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "base_url": settings["url"],
        "allow_write": settings["allow_write"],
        "write_scope": settings["write_scope"],
    }
    if args.dry_run:
        return _dry_run(entries, settings, suite_meta)
    report_dir.mkdir(parents=True, exist_ok=True)
    executed = []
    orphan_cleanup: list[dict] = []
    started = time.time()
    try:
        for index, entry in enumerate(entries, start=1):
            executed.append(run_case(entry, settings, suite_run_id))
    finally:
        # 套件收尾：owner 用例中断时，仍处于 provisioned 的 fixture 兜底清理。
        declared = sorted({fixture_id for entry in entries
                           for fixture_id in fixture_ids(entry.case)})
        for fixture_id in declared:
            fixture = fixtures.get(fixture_id) or {}
            if str(fixture.get("status") or "") != "provisioned":
                continue
            if not fixture.get("cleanup"):
                orphan_cleanup.append({
                    "fixture": fixture_id, "ok": False, "status": "NO_CLEANUP",
                    "reason": "fixture 未定义 cleanup 步骤，需人工清理"})
                continue
            orphan_cleanup.append(run_fixture_phase(
                fixture_dir, fixtures, fixture_id, "teardown",
                settings=settings, run_id=f"{suite_run_id}-suite-teardown"))
    suite_meta["duration_s"] = round(time.time() - started, 3)
    summary = aggregate(executed, suite_meta=suite_meta)
    summary["transaction"]["orphan_cleanup"] = orphan_cleanup
    (report_dir / "suite.json").write_text(
        json.dumps(summary["suite"], ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "coverage.json").write_text(
        json.dumps(summary["coverage"], ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = ""
    try:
        from core.reporting.ui_report import render_summary
        report_path = str(render_summary(report_dir))
    except Exception as exc:  # noqa: BLE001  报告渲染失败不推翻执行结果
        summary["report_error"] = str(exc)
        (report_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": summary["status"], "report_dir": str(report_dir),
            "total": summary["total"], "pass": summary["pass"],
            "fail": summary["fail"], "skip": summary["skip"],
            "groups": summary["groups"], "report": report_path,
            "suite": summary["suite"]}


def main() -> int:
    parser = argparse.ArgumentParser(description="编译 v2 回归套件执行器")
    parser.add_argument("--suite", required=True,
                        help="suite.yaml 或其所在目录（默认含 read/write 两组）")
    parser.add_argument("--groups", help="逗号分隔的组名，默认全部")
    parser.add_argument("--only", help="逗号分隔的 case_id 或标题")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--url", help="覆盖 manifest base_url")
    parser.add_argument("--role", default="default")
    parser.add_argument("--session", help="登录态 JSON 路径")
    parser.add_argument("--risk-policy", choices=("read_only", "authorized_write"),
                        default="authorized_write")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--write-scope")
    parser.add_argument("--run-id")
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--no-session-refresh", action="store_true")
    parser.add_argument("--fixtures", help="fixture 目录；默认 <suite 目录>/fixtures")
    parser.add_argument("--dry-run", action="store_true", help="只解析与生成计划，不启动浏览器")
    args = parser.parse_args()
    result = execute(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"PASSED", "COMPLETED", "PLANNED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
