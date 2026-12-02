"""System discovery and deterministic full-suite onboarding entry point."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.framework import (build_capability_graph, canonicalize, fingerprint, validate_document,
                            load_document, load_suite_assets, plan_onboarding, schemas)  # noqa: E402
from core.onboard import scan_all  # noqa: E402
from core.workspace import set_workspace  # noqa: E402
from core.gap_resolutions import (apply_resolutions, load_resolutions, validate_resolutions,
                                 write_template)  # noqa: E402


def _core_fingerprint() -> str:
    """core/ 下全部 .py 的内容指纹:证明两次 onboard 用的是同一份 core。"""
    import hashlib
    digest = hashlib.sha256()
    for path in sorted((ROOT / "core").rglob("*.py")):
        digest.update(path.relative_to(ROOT).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def cmd_onboard(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    set_workspace(workspace)
    cases_path = Path(args.cases).resolve()
    profile = load_document(args.profile) if args.profile else {}
    if not isinstance(profile, dict):
        raise SystemExit("profile must be a mapping")
    requirements = load_document(args.requirements) if args.requirements else None
    suite_assets = load_suite_assets(args.suite_assets)
    evidence = load_document(args.evidence) if args.evidence else None
    if evidence is not None and not isinstance(evidence, dict):
        raise SystemExit("evidence must be a mapping with a 'reachable' list")
    from core.readiness import recipe_states as _recipe_states
    _states = sorted(_recipe_states(workspace / "knowledge_base" / "state_recipes"))
    if _states:
        evidence = {**(evidence or {}), "recipe_states": _states}
    from core.readiness import schema_tables as _schema_tables
    _tables = _schema_tables(workspace / "knowledge_base" / "schema_map")
    if _tables:
        evidence = {**(evidence or {}), "schema_tables": _tables}
    from core.readiness import sitemap_page_models as _page_models
    _models = _page_models(workspace / "knowledge_base" / "sitemap")
    if _models:
        evidence = {**(evidence or {}), "page_models": _models}
    if args.contracts or args.specs:
        from core.readiness import (contract_endpoints as _contract_eps, spec_endpoints as _spec_eps,
                                    spec_fixture_cases as _spec_fixtures, spec_oracle_layers as _spec_oracles,
                                    spec_ui_entries as _spec_ui)
        evidence = dict(evidence or {})
        if args.contracts:
            evidence["contract_endpoints"] = sorted(_contract_eps(load_document(args.contracts)))
        if args.specs:
            spec_dirs = [Path(d) for d in args.specs.split(",") if d]
            evidence["spec_endpoints"] = {cid: sorted(eps) for cid, eps in _spec_eps(spec_dirs).items()}
            evidence["spec_oracles"] = _spec_oracles(spec_dirs)
            evidence["spec_ui_entries"] = _spec_ui(spec_dirs)
            evidence["spec_fixtures"] = _spec_fixtures(spec_dirs, workspace / "knowledge_base" / "state_recipes")
    resolution_data = load_resolutions(args.resolutions) if args.resolutions else None
    input_value = {"cases": load_document(cases_path), "requirements": requirements, "profile": profile,
                   "resolutions": resolution_data, "suite_asset_fingerprint": suite_assets.get("fingerprint", "")}
    if evidence:
        input_value["evidence"] = evidence
    from core.fixture_draft import draft_state_recipes, load_observations
    recipe_drafts = draft_state_recipes(load_observations(workspace / "runs"))
    if recipe_drafts:
        input_value["recipe_drafts"] = fingerprint(recipe_drafts)
    input_fingerprint = fingerprint(input_value)
    onboarding_id = f"onboarding-{input_fingerprint[:16]}"
    output = workspace / "onboarding" / onboarding_id
    output.mkdir(parents=True, exist_ok=True)

    cases = canonicalize(cases_path, str(profile.get("suite_id") or cases_path.stem))
    canonical_dir = output / "canonical_suite"
    canonical_dir.mkdir(exist_ok=True)
    for index, case in enumerate(cases, 1):
        filename = f"case-{index:05d}.json"
        _write_json(canonical_dir / filename, case.to_dict())

    graph = build_capability_graph(profile, workspace)
    plan = plan_onboarding(cases, graph, profile, suite_assets, evidence)
    resolution_audit = {"schema_version": 1, "status": "NOT_PROVIDED", "submitted": 0, "approved": 0}
    if args.resolutions:
        plan, resolution_audit = apply_resolutions(plan, resolution_data)
    _write_json(output / "intake.json", {"schema_version": 1, "cases": str(cases_path),
                                          "requirements": args.requirements or "", "profile": args.profile or "",
                                          "suite_assets": args.suite_assets or "",
                                          "resolutions": args.resolutions or "",
                                          "case_count": len(cases), "fingerprint": input_fingerprint})
    _write_json(output / "capability_graph.json", graph.to_dict())
    schema_dir = output / "schemas"
    for name, schema in schemas().items():
        _write_json(schema_dir / f"{name}.schema.json", schema)
    _write_json(output / "intent_matrix.json", [case.to_dict() for case in cases])
    for name in ("coverage_matrix", "fixture_requirements", "oracle_plan", "readiness", "gap_report"):
        _write_json(output / f"{name}.json", plan[name])
    _write_json(output / "binding_candidates" / "all.json", plan["binding_candidates"])
    _write_json(output / "resolution_audit.json", resolution_audit)
    _write_json(output / "resolved_configuration.json", resolution_audit.get("resolved_assets", {}))
    from core.ui_oracle_draft import draft_ui_oracles
    expected_by_case = {case.case_id: case.expected for case in cases}
    oracle_drafts = {gap["gap_id"]: drafted for gap in plan["gap_report"]["gaps"]
                     if gap["type"] == "ORACLE_REVIEW_REQUIRED" and gap["layer"] == "ui"
                     for drafted in [draft_ui_oracles(expected_by_case.get(gap["case_id"], ""))] if drafted}
    from core.fixture_draft import condition_states
    condition_by_case = {case.case_id: case.preconditions for case in cases}
    fixture_drafts = {gap["gap_id"]: [{"key": f"state_recipe_draft:{state}", "state": state, **recipe_drafts[state]}
                                      for state in states]
                      for gap in plan["gap_report"]["gaps"] if gap["type"] == "FIXTURE_MISSING"
                      for states in [condition_states(condition_by_case.get(gap["case_id"], ""), recipe_drafts)] if states}
    write_template(plan["gap_report"], output / "gap_resolutions.template.yaml", resolution_data,
                   {**oracle_drafts, **fixture_drafts})
    _write_json(output / "fixture_recipe_drafts.json", {"schema_version": 1, "status": "DRAFT_REQUIRES_REVIEW",
                                                        "recipes": recipe_drafts, "gaps": len(fixture_drafts),
                                                        "drafts": {gap_id: [d["state"] for d in items]
                                                                   for gap_id, items in fixture_drafts.items()}})
    _write_json(output / "ui_oracle_drafts.json", {"schema_version": 1, "status": "DRAFT_REQUIRES_REVIEW",
                                                   "gaps": len(oracle_drafts), "drafts": oracle_drafts})
    ready_ids = [item["case_id"] for item in plan["readiness"] if item["status"] == "READY"]
    _write_json(output / "execution_plan.json", {"schema_version": 1, "mode": "ready_only",
                                                  "case_ids": ready_ids})
    serialized_cases = [case.to_dict() for case in cases]
    schema_errors = []
    for case in serialized_cases:
        schema_errors.extend(validate_document(case, schemas()["canonical_case"]))
    output_fingerprint = fingerprint({"graph": graph.to_dict(), "plan": plan,
                                      "canonical_cases": serialized_cases})
    repeated_plan = plan_onboarding(cases, graph, profile, suite_assets, evidence)
    repeated_fingerprint = fingerprint({"graph": graph.to_dict(), "plan": repeated_plan,
                                        "canonical_cases": serialized_cases})
    resolution_deterministic = True
    if resolution_data:
        repeated_plan, _ = apply_resolutions(repeated_plan, resolution_data)
        resolved_fingerprint = fingerprint({"graph": graph.to_dict(), "plan": plan,
                                            "canonical_cases": serialized_cases})
        repeated_resolved_fingerprint = fingerprint({"graph": graph.to_dict(), "plan": repeated_plan,
                                                     "canonical_cases": serialized_cases})
        resolution_deterministic = resolved_fingerprint == repeated_resolved_fingerprint
        repeated_fingerprint = repeated_resolved_fingerprint
    deterministic = (output_fingerprint == repeated_fingerprint if not resolution_data
                     else resolution_deterministic)
    audit = {"schema_version": 1, "onboarding_id": onboarding_id, "input_fingerprint": input_fingerprint,
             "case_count": len(cases), "readiness_count": len(plan["readiness"]),
             "gap_count": plan["gap_report"]["total"], "deterministic": deterministic,
             "schema_valid": not schema_errors, "schema_errors": schema_errors,
             "output_fingerprint": output_fingerprint, "repeated_fingerprint": repeated_fingerprint,
             "resolution_fingerprint": fingerprint(resolution_data) if resolution_data else "",
             "core_fingerprint": _core_fingerprint()}
    _write_json(output / "audit.json", audit)
    _write_json(output / "framework_audit.json", audit)
    resolution_errors = validate_resolutions(resolution_data) if resolution_data else []
    _write_json(output / "schema_validation.json", {"schema_version": 1,
                                                      "passed": not schema_errors and not resolution_errors,
                                                      "validated_cases": len(serialized_cases),
                                                      "errors": schema_errors + resolution_errors,
                                                      "schemas": sorted(schemas())})
    _write_json(output / "determinism_report.json", {"schema_version": 1, "passed": deterministic,
                                                      "input_fingerprint": input_fingerprint,
                                                      "output_fingerprint": output_fingerprint,
                                                      "repeated_fingerprint": repeated_fingerprint})
    boundary_path = workspace / "framework_boundary_audit.json"
    leakage = json.loads(boundary_path.read_text(encoding="utf-8")) if boundary_path.exists() else {
        "schema_version": 1, "passed": False, "status": "BOUNDARY_AUDIT_NOT_RUN"}
    _write_json(output / "business_leakage_report.json", leakage)
    _write_json(output / "cross_system_report.json", {"schema_version": 1, "status": "PENDING_COMPARE",
                                                        "passed": False,
                                                        "reason": "run scripts/cross_system_onboarding.py with two onboarding dirs to measure migration"})
    _write_json(output / "test_results.json", {"schema_version": 1, "status": "ONBOARD_SELF_CHECKS",
                                                "passed": not schema_errors and deterministic,
                                                "schema_validation": not schema_errors,
                                                "determinism": deterministic})
    execution = None
    if args.execute_ready:
        if not args.suite_assets:
            raise SystemExit("--execute-ready requires --suite-assets pointing to an approved canonical suite")
        from scripts.execute_onboarding import execute
        execution = execute(output, args.suite_assets, workspace,
                            ensure_login=args.ensure_login, pilot_size=args.pilot_size)
    print(json.dumps({"onboarding_id": onboarding_id, "output": str(output), "case_count": len(cases),
                      "ready_count": len(ready_ids), "gap_count": plan["gap_report"]["total"],
                      "execution": execution},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    report = scan_all(args.url, site=args.site, code_path=args.code_path, db_name=args.db,
                      context=args.context or "", session_file=args.session, write=not args.no_write)
    probe = (report.get("known") or {}).get("probe") or {}
    site = (report.get("known") or {}).get("site") or args.site or "site"
    if probe.get("reachable"):
        ev_out = Path(args.evidence_out) if args.evidence_out else Path(args.workspace or "workspace") / f"evidence-{site}.json"
        _write_json(ev_out, {"schema_version": 1, "reachable": sorted(probe["reachable"]),
                             "probe_host": probe.get("host", "")})
        report["evidence_path"] = str(ev_out)
    if args.cases and probe.get("rows"):
        from core.reachability import case_endpoints_from_cases, write_probe_readiness
        cases = canonicalize(Path(args.cases).resolve(), site)
        out = Path(args.readiness_out) if args.readiness_out else Path(args.workspace or "workspace") / f"readiness-{site}.yaml"
        merged = write_probe_readiness(out, case_endpoints_from_cases(cases), probe["rows"], host=probe.get("host", ""))
        report["readiness_path"] = str(out)
        report["readiness_ready"] = sum(1 for v in merged.values() if v.get("ready"))
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_draft_fixtures(args) -> int:
    """从已录制的接口流量起草造数配方(只出草稿,不写入 state_recipes)。"""
    from core.fixture_draft import draft_state_recipes, load_observations
    workspace = Path(args.workspace)
    drafts = draft_state_recipes(load_observations(workspace / "runs"))
    if args.state:
        drafts = {k: v for k, v in drafts.items() if k in set(args.state.split(","))}
    payload = {"schema_version": 1, "status": "DRAFT_REQUIRES_REVIEW", "recipes": drafts}
    if args.output:
        _write_json(Path(args.output), payload)
    print(json.dumps({"states": sorted(drafts), "output": args.output or ""}, ensure_ascii=False)
          if args.output else json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Discover a system or run deterministic full-suite onboarding")
    sub = parser.add_subparsers(dest="cmd", required=True)

    onboard = sub.add_parser("onboard", help="import, model, plan, and report all gaps in one pass")
    onboard.add_argument("--requirements", default=None, help="requirements file or directory")
    onboard.add_argument("--cases", required=True, help="case file")
    onboard.add_argument("--profile", default=None, help="system profile")
    onboard.add_argument("--suite-assets", default=None, help="existing suite assets for candidate reuse")
    onboard.add_argument("--resolutions", default=None, help="reviewed gap resolution YAML or JSON")
    onboard.add_argument("--evidence", default=None, help="probe evidence file ({reachable: [endpoint,...]}) used to close binding gaps")
    onboard.add_argument("--contracts", default=None, help="contract json/dir; declared endpoints close binding gaps as CONTRACT evidence")
    onboard.add_argument("--specs", default=None, help="comma-separated runnable-spec dirs; per-case endpoints close binding gaps, verified assertions close oracle gaps, verified data_prep/prepare_state close fixture gaps")
    onboard.add_argument("--execute-ready", action="store_true", help="execute the intersection of onboarding READY and approved suite cases")
    onboard.add_argument("--ensure-login", action="store_true", help="ensure required sessions before execution")
    onboard.add_argument("--pilot-size", type=int, default=3, help="safe pilot size before batch expansion")
    onboard.add_argument("--workspace", default="workspace", help="workspace root")
    onboard.set_defaults(func=cmd_onboard)

    scan = sub.add_parser("scan", help="discover site, database, and source capabilities")
    scan.add_argument("--url", required=True)
    scan.add_argument("--site", default=None)
    scan.add_argument("--code-path", default=None)
    scan.add_argument("--db", default=None)
    scan.add_argument("--context", default="")
    scan.add_argument("--session", default=None)
    scan.add_argument("--workspace", default=None)
    scan.add_argument("--no-write", action="store_true")
    scan.add_argument("--cases", default=None, help="case file; with probe evidence, writes readiness rows")
    scan.add_argument("--readiness-out", default=None, help="readiness yaml path (default workspace/readiness-<site>.yaml)")
    scan.add_argument("--evidence-out", default=None, help="probe evidence json path (default workspace/evidence-<site>.json), feeds onboard --evidence")
    scan.set_defaults(func=cmd_scan)

    draft = sub.add_parser("draft-fixtures", help="draft state recipes from recorded api traffic (review-only)")
    draft.add_argument("--workspace", default="workspace", help="workspace root (reads <workspace>/runs)")
    draft.add_argument("--state", default=None, help="comma-separated states to keep")
    draft.add_argument("--output", default=None, help="write drafts json here instead of stdout")
    draft.set_defaults(func=cmd_draft_fixtures)

    args = parser.parse_args()
    if args.workspace:
        set_workspace(args.workspace)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
