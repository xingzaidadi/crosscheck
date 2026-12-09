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
from concurrent.futures import ThreadPoolExecutor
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
from core.observability import observe_swallowed  # noqa: E402
from core.reporting.failure_buckets import annotate_failure_classes  # noqa: E402
from core.workspace import set_workspace  # noqa: E402
from core.data_fixtures import (  # noqa: E402
    apply_overrides,
    env_overrides,
    load_fixtures,
    materialize_case,
)
from scripts.agent_test import run as run_agent_test  # noqa: E402
from core.config import site_credentials  # noqa: E402
from core.login import LoginError, ensure_session  # noqa: E402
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


def case_role(entry: SuiteCase, settings: dict) -> str:
    """用例级 role 优先，其次 CLI/default；空值归 default。"""
    value = str(entry.case.get("role") or settings.get("role") or "").strip()
    return value or "default"


def session_for_role(role: str, settings: dict) -> tuple[str, str]:
    """按角色解析登录态，返回 (路径, 来源)。

    优先级: 工作区 ``.auth/<role>.json`` 角色池 → 全局 ``--session`` → 自动发现。
    角色池优先保证多账号用例各用各的身份；没有角色文件时回退原有显式登录态，
    完全不猜路径（找不到就交给 agent_test 如实报 AUTH_REQUIRED）。
    """
    workspace = str(settings.get("workspace") or "")
    role_file = Path(workspace) / ".auth" / f"{role}.json" if workspace else None
    if role_file is not None and role_file.is_file():
        return str(role_file), "role_pool"
    explicit = str(settings.get("session") or "")
    if explicit and Path(explicit).is_file():
        return explicit, "explicit"
    return explicit, ("explicit_missing" if explicit else "auto")


def _profile_for_settings(settings: dict):
    from scripts.ui_run import _profile_for_url
    return _profile_for_url(Path(str(settings.get("workspace") or ".")),
                            str(settings.get("url") or ""))


def preflight_sessions(entries: list[SuiteCase], settings: dict) -> None:
    """套件级登录预检：每个用到的登录态只判活/刷新一次。

    用例内再各自 ensure_session 会在并发下重复判活（每条都起一次浏览器）并
    可能并发重写同一份 storage_state。这里先按去重后的文件各刷新一次，然后
    让用例直接用结果（``no_session_refresh=True``）。找不到任何现成登录态时
    不强行登录，交给各用例按原逻辑报 AUTH_REQUIRED。
    """
    if settings.get("no_session_refresh"):
        return
    sessions: dict[str, str] = {}
    for entry in entries:
        role = case_role(entry, settings)
        path, _ = session_for_role(role, settings)
        if not path or not Path(path).is_file():
            continue
        sessions.setdefault(path, role)
    if not sessions:
        return
    # 站点档案按当前工作区解析;套件入口此前没有 set_workspace,预检会误判"无档案"
    # 而退化回每条用例各自判活。
    set_workspace(Path(str(settings.get("workspace") or ".")))
    profile = _profile_for_settings(settings)
    if profile is None:
        return
    creds = site_credentials(profile.credential_site)
    checked = []
    for path in sessions:
        try:
            ensure_session(profile, creds, session_file=path)
            checked.append({"session": path, "ok": True})
        except (LoginError, OSError, ValueError) as exc:
            checked.append({"session": path, "ok": False, "error": str(exc)[:200]})
    settings["no_session_refresh"] = True
    settings["session_preflight"] = checked


def _retryable(entry: SuiteCase) -> bool:
    """只读、无 fixture/阶段动作的用例才允许重跑；写操作重跑可能重复写数据。"""
    return (not entry.write and not _write_risk(entry.case)
            and not fixture_ids(entry.case)
            and not any(parse_phase(entry.case, phase)
                        for phase in ("setup", "teardown")))


def run_case_with_retry(entry: SuiteCase, settings: dict, suite_run_id: str) -> dict:
    """执行一条用例；只读用例 FAILED 时重跑一次，通过则标 flaky。"""
    outcome = run_case(entry, settings, suite_run_id)
    row = outcome.get("row") or {}
    if str(row.get("status")) != "FAILED" or not _retryable(entry):
        return outcome
    retry = run_case(entry, settings, f"{suite_run_id}-retry")
    retry_row = retry.get("row")
    if retry_row is None:
        return outcome
    retry_row["attempt"] = 2
    retry_row["first_attempt"] = {
        "status": "FAILED",
        "error": str((row.get("execution") or {}).get("error") or "")[:300],
        "reason": str(row.get("reason") or "")[:300],
    }
    if str(retry_row.get("status")) == "PASSED":
        retry_row["flaky"] = True
    return retry


def run_entries(entries: list[SuiteCase], settings: dict, suite_run_id: str,
                *, workers: int = 4) -> list[dict]:
    """按声明顺序执行；连续只读用例并发（上限 workers），写用例串行且不与只读重叠。"""
    workers = max(1, min(int(workers or 1), 8))
    outcomes: list[dict | None] = [None] * len(entries)
    index = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while index < len(entries):
            entry = entries[index]
            if _retryable(entry) and workers > 1:
                batch: list[tuple[int, SuiteCase]] = []
                while index < len(entries) and _retryable(entries[index]):
                    batch.append((index, entries[index]))
                    index += 1
                futures = {pool.submit(run_case_with_retry, item, settings,
                                       suite_run_id): position
                           for position, item in batch}
                for future, position in futures.items():
                    outcomes[position] = future.result()
            else:
                outcomes[index] = run_case_with_retry(entry, settings,
                                                      suite_run_id)
                index += 1
    return [outcome for outcome in outcomes if outcome is not None]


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
        # 只有确认为缺数据时才预置分类；其余受阻交由 aggregate 统一归类。
        "failure_class": "data" if (missing or status == "DATA_MISSING") else "",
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
    role = case_role(entry, settings)
    session, session_source = session_for_role(role, settings)
    case_settings = dict(settings)
    case_settings.update({"role": role, "session": session})
    ids = fixture_ids(case)
    before = snapshot(case_settings.get("fixtures") or {}, ids)
    transaction: dict = {"setup": [], "teardown": [], "data_changes": []}
    row: dict | None = None
    attempted_here: list[str] = []
    try:
        prepared = case
        if case_settings.get("fixtures") or "${data." in json.dumps(case, ensure_ascii=False):
            # ${data.xxx} 展开；缺数据的用例不跑页面，直接记 DATA_MISSING，
            # 报告里归为「数据问题」而不是产品失败。
            prepared, resolution = materialize_case(case, case_settings["fixtures"])
            if not resolution.ok:
                row = _blocked_row(
                    entry, case, "DATA_MISSING",
                    "缺少数据准备：" + ", ".join(resolution.missing),
                    resolution.missing, resolution.refs)
                row["role"], row["session_source"] = role, session_source
                return {"entry": entry, "result": {"status": "DATA_MISSING"},
                        "row": row, "run_id": run_id}
        setup_entries = run_phase_plans(case, "setup", settings=case_settings, run_id=run_id)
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
            row["role"], row["session_source"] = role, session_source
            return {"entry": entry, "result": {"status": row["status"]},
                    "row": row, "run_id": run_id}
        if case_settings.get("fixtures"):
            # setup 可能更新了 fixture 状态，重新展开以读到最新数据。
            prepared, _ = materialize_case(case, case_settings["fixtures"])
        plan = build_plan_from_case(
            prepared, url=case_settings["url"], role=role,
            risk_policy=case_settings["risk_policy"],
            allow_write=case_settings["allow_write"],
            write_scope=case_settings["write_scope"])
        started = time.time()
        result = run_agent_test(_request(plan, case_settings, run_id))
        duration = round(time.time() - started, 3)
        result.setdefault("case_id", entry.case_id)
        result.setdefault("title", str(prepared.get("title") or ""))
        case_dir = Path(case_settings["report_dir"]) / "cases" / safe_id
        trace_rel = _copy_evidence(result, case_dir)
        row = to_report_case(prepared, result, trace_rel=trace_rel)
        row["suite_group"] = entry.group
        row["suite_duration_s"] = duration
        row["case_path"] = entry.path
        row["attempt"] = 1
        row["role"] = role
        row["session_source"] = session_source
        return {"entry": entry, "result": result, "row": row, "run_id": run_id}
    finally:
        try:
            if attempted_here:
                transaction["teardown"].extend(
                    cleanup_fixtures(attempted_here, settings=case_settings, run_id=run_id))
            if any("steps" in spec for spec in parse_phase(case, "teardown")):
                transaction["teardown"].append(run_inline_phase(
                    case, "teardown", settings=case_settings,
                    run_id=f"{run_id}-teardown", page=case_page(case)))
        finally:
            transaction["data_changes"] = diff_snapshots(
                before, snapshot(case_settings.get("fixtures") or {}, ids))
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
    failure_classes = annotate_failure_classes(rows)
    coverage = compiled_coverage(cases, results)
    passed = sum(1 for row in rows if str(row.get("status")) == "PASSED")
    failed = sum(1 for row in rows if str(row.get("status")) in
                 {"FAILED", "ENV_ERROR", "BLOCKED", "AUTH_REQUIRED"})
    data_missing = sum(1 for row in rows if str(row.get("status")) == "DATA_MISSING")
    flaky = sum(1 for row in rows if row.get("flaky"))
    skipped = len(rows) - passed - failed
    groups: dict[str, dict] = {}
    for row in rows:
        group = str(row.get("suite_group") or "default")
        bucket = groups.setdefault(group, {"total": 0, "pass": 0, "fail": 0, "skip": 0,
                                           "flaky": 0, "duration_s": 0.0})
        bucket["total"] += 1
        bucket["duration_s"] = round(bucket["duration_s"] + float(row.get("suite_duration_s") or 0), 3)
        if row.get("flaky"):
            bucket["flaky"] += 1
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
        "flaky": flaky,
        "duration_s": round(float(suite_meta.get("duration_s") or 0), 3),
        "failure_classes": failure_classes,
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
    if settings["allow_write"] and settings["risk_policy"] != "authorized_write":
        return {"status": "INVALID", "issues": [{
            "field": "risk_policy",
            "message": "--allow-write 需要 --risk-policy authorized_write，否则写操作仍会被拦截"}]}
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
    executed: list[dict] = []
    orphan_cleanup: list[dict] = []
    started = time.time()
    try:
        preflight_sessions(entries, settings)
        suite_meta["session_preflight"] = settings.get("session_preflight") or []
        workers = max(1, min(int(getattr(args, "workers", 4) or 1), 8))
        suite_meta["workers"] = workers
        executed = run_entries(entries, settings, suite_run_id, workers=workers)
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
    # P7 历史索引/趋势：history.json + 套件专属 history + 总览 index.html；
    # 顺带按保留窗口清理旧运行目录；失败不影响执行结论。
    try:
        from core.reporting.suite_history import publish_history
        keep = getattr(args, "history_keep", None)
        keep = 50 if keep is None else int(keep)
        published = publish_history(report_dir, keep=keep)
        summary["history_file"] = published.get("history") or ""
        summary["suite_history_file"] = published.get("suite_history") or ""
        summary["history_index"] = published.get("index") or ""
        summary["history_pruned"] = (published.get("pruned") or {}).get("removed") or []
    except Exception as exc:  # noqa: BLE001  历史索引失败不推翻执行结果
        observe_swallowed("case_suite.publish_history", exc)
        summary["history_error"] = str(exc)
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
    parser.add_argument("--workers", type=int, default=4,
                        help="只读用例并发数（写用例始终串行），默认 4")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--no-session-refresh", action="store_true")
    parser.add_argument("--fixtures", help="fixture 目录；默认 <suite 目录>/fixtures")
    parser.add_argument("--history-keep", type=int, default=50,
                        help="保留最近 N 次运行目录并清理更旧的，<=0 关闭清理（默认 50）")
    parser.add_argument("--dry-run", action="store_true", help="只解析与生成计划，不启动浏览器")
    args = parser.parse_args()
    result = execute(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"PASSED", "COMPLETED", "PLANNED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
