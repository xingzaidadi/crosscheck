"""Compile approved canonical cases into deterministic ExecSpec objects."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from core.spec import ExecSpec
from core.knowledge import KnowledgeBase
from core.suite_context import SuiteContext
from core.suite_dsl import assertion_ids, case_content_hash, execution_id, score_case, source_hash
from core.case_v2 import content_hash_matches, migrate_v1, to_legacy_execution, validate_v2
from core.suite_bindings import resolve_bindings
from core.approved_asset_execution import inject_approved_assets
from core.clarification_lists import blocking_open_questions, executable_block_reason, extract_items


def compile_case(case: dict[str, Any], suite: dict[str, Any], context: SuiteContext) -> ExecSpec:
    original = case
    blocking = blocking_open_questions(extract_items(original))
    if blocking:
        raise ValueError("case has blocking open questions: " + executable_block_reason(blocking))
    if int(case.get("schema_version") or 1) >= 2:
        v2_errors = validate_v2(case)
        if v2_errors:
            raise ValueError(f"invalid case v2: {v2_errors}")
        case = to_legacy_execution(case)
    else:
        case = migrate_v1(case)
    knowledge_dependencies = _resolve_knowledge_dependencies(original, context)
    case = resolve_bindings(case, suite, context)
    case, approved_asset_metadata = inject_approved_assets(case, context.suite_dir)
    for assertion_id, binding in (case.get("execution") or {}).get("assertion_bindings", {}).items():
        if isinstance(binding, dict) and binding.get("proof") in {"db", "event"}:
            raise ValueError(f"{assertion_id}: v2 oracle proof '{binding['proof']}' requires a connector binding")
    connector_hash = ""
    if suite.get("connector"):
        from core.suite_dsl import load_yaml
        connector_hash = source_hash(load_yaml(context.resolve(suite["connector"])))
        if (original.get("approval") or {}).get("connector_hash") != connector_hash:
            raise ValueError("connector changed or approval.connector_hash is missing")
    if case is not original:
        case["approval"] = original.get("approval") or {}
        case_for_score = dict(case)
        case_for_score["approval"] = {"status": "human_verified", "content_hash": case_content_hash(case_for_score)}
    else:
        case_for_score = case
    original_approval = original.get("approval") or {}
    if original_approval.get("status") != "human_verified" or not content_hash_matches(original_approval.get("content_hash"), original):
        raise ValueError("approval must match original canonical case content_hash")
    result = score_case(case_for_score, str(suite["suite_id"]))
    if int(original.get("schema_version") or 1) >= 2:
        result["errors"] = [error for error in result["errors"] if not error.startswith("schema_version must be")]
        result["warnings"] = [warning for warning in result["warnings"] if not warning.startswith("missing ")]
        result["execution_ready"] = not result["errors"] and original.get("status") == "ready"
    if not result["execution_ready"]:
        raise ValueError(f"case is not executable: {case.get('case_id')}: {result['errors'] + result['warnings']}")
    execution = case["execution"]
    mode = execution["mode"]
    engine_assertions = execution.get("engine_assertions") or {}
    required_ids = assertion_ids(case)
    bindings = execution.get("assertion_bindings") or {}
    for assertion_id in required_ids:
        binding = bindings.get(assertion_id)
        if not isinstance(binding, dict) or not binding.get("layer") or not binding.get("proof") or not binding.get("ref"):
            raise ValueError(f"invalid assertion binding: {assertion_id}")
        _validate_binding_target(assertion_id, binding, execution)

    spec = ExecSpec(
        case_id=execution_id(case),
        title=str(case["title"]),
        level=str(case.get("priority") or ""),
        category=str(case.get("scenario_type") or ""),
        kind=str(execution.get("kind") or ("query" if mode in {"reconcile", "ui"} else "write")),
        mode=mode,
        act_via=str(execution.get("act_via") or "auto"),
        verify_status="human_verified",
        feature=str(execution.get("feature") or ""),
        db=str(execution.get("db") or (suite.get("database") or {}).get("readonly") or ""),
        base_url=str(execution.get("base_url") or suite.get("base_url") or ""),
        session=str(execution.get("session") or ""),
        request=dict(execution.get("request") or {}),
        ui=dict(execution.get("ui") or {}),
        assertions=dict(engine_assertions),
        data_prep=list(execution.get("data_prep") or []),
        steps=list(execution.get("steps") or []),
        cleanup=list(execution.get("cleanup") or (case.get("cleanup") or {}).get("targets") or []),
        allowed_tables=list(execution.get("allowed_tables") or []),
        mapping=_resolve_optional(context, execution.get("mapping")),
        sample=_resolve_optional(context, execution.get("sample")),
        marker_field=str(execution.get("marker_field") or ""),
        code_path=str(execution.get("code_path") or ""),
        approve=dict(execution.get("approve") or {}),
        verify_poll=dict(execution.get("verify_poll") or {}),
        prepare_state=str(execution.get("prepare_state") or ""),
        blocked="",
        needs_review=[],
        raw={
            "canonical_case_id": case["case_id"],
            "canonical_case_key": str((original.get("source") or {}).get("case_key") or ""),
            "execution_source": "approved_canonical",
            "suite_id": suite["suite_id"],
            "suite_hash": source_hash(suite),
            "case_hash": case_content_hash(original),
            "connector_hash": connector_hash,
            "knowledge_dependencies": knowledge_dependencies,
            "assertion_ids": required_ids,
            "assertion_bindings": bindings,
            "approved_assets": approved_asset_metadata,
            "raw_v2": original if int(original.get("schema_version") or 1) >= 2 else {},
        },
    )
    _validate_compiled(spec, case)
    return spec


def _resolve_knowledge_dependencies(case: dict[str, Any], context: SuiteContext) -> list[dict[str, Any]]:
    references = case.get("knowledge_refs") or []
    if not isinstance(references, list):
        raise ValueError("knowledge_refs must be a list")
    if not references:
        return []
    knowledge = KnowledgeBase(context.workspace).load()
    dependencies = knowledge.dependencies(str(item) for item in references)
    expected = (case.get("approval") or {}).get("knowledge_hashes") or {}
    actual = {item["knowledge_id"]: item["content_hash"] for item in dependencies}
    if expected != actual:
        raise ValueError("knowledge changed or approval.knowledge_hashes is missing")
    return dependencies


def compile_suite(suite: dict[str, Any], cases: list[dict[str, Any]], context: SuiteContext, *,
                  requirement_model: dict[str, Any] | None = None,
                  min_coverage: float = 1.0,
                  allow_partial: bool = False) -> tuple[list[ExecSpec], list[dict]]:
    specs: list[ExecSpec] = []
    invalid: list[dict] = []
    for case in cases:
        if case.get("status") != "ready":
            continue
        try:
            specs.append(compile_case(case, suite, context))
        except Exception as exc:  # noqa: BLE001
            invalid.append({"case_id": case.get("case_id", ""), "error": str(exc)})
    if requirement_model is not None:
        from core.requirement_model import coverage_gate, coverage_traceability
        ready_cases = [case for case in cases if case.get("status") == "ready"]
        report = coverage_traceability(requirement_model, ready_cases)
        gate = coverage_gate(report, min_coverage=min_coverage, allow_partial=allow_partial)
        if not gate["passed"]:
            detail = "; ".join(gate.get("reasons") or [])
            invalid.append({
                "case_id": "__coverage__",
                "error": (f"requirement coverage gate failed: coverage={gate['coverage']} "
                          f"< {gate['min_coverage']}; gaps={len(gate['gaps'])}"
                          + (f"; {detail}" if detail else "")),
            })
    return specs, invalid


def plan_hash(specs: list[ExecSpec]) -> str:
    payload = [asdict(spec) for spec in specs]
    return source_hash({"specs": payload})


def write_plan(specs: list[ExecSpec], output: str | Path) -> Path:
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"plan_hash": plan_hash(specs), "specs": [asdict(spec) for spec in specs]}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _resolve_optional(context: SuiteContext, value: Any) -> str:
    if not value:
        return ""
    return str(context.resolve(str(value)))


def _validate_compiled(spec: ExecSpec, case: dict[str, Any]) -> None:
    required_layers = set((case.get("layers") or {}).get("required") or [])
    if "ui" in required_layers and spec.mode != "ui":
        raise ValueError("UI is required but execution.mode is not ui")
    if "api" in required_layers and not (spec.request or "url_pattern" in (spec.ui or {})
                                         or spec.mode == "reconcile"):
        raise ValueError("API is required but no request/url_pattern is bound")
    if "db" in required_layers and not ((spec.assertions or {}).get("db") or spec.mapping):
        raise ValueError("DB is required but no DB assertion/mapping is bound")
    if spec.mode in {"api", "write"} and (not spec.cleanup or not spec.allowed_tables):
        raise ValueError("write execution requires cleanup and allowed_tables")


def _validate_binding_target(assertion_id: str, binding: dict, execution: dict) -> None:
    proof, ref = binding["proof"], str(binding["ref"])
    if proof == "v2_oracle":
        if ref != f"oracle_results.{assertion_id}":
            raise ValueError(f"{assertion_id}: v2_oracle must bind its own oracle_results.<id>")
        return
    if proof in {"db", "event"}:
        raise ValueError(f"{assertion_id}: v2 oracle proof '{proof}' requires a connector binding")
    if proof == "api_response" and ref != "engine_assertions.response":
        raise ValueError(f"{assertion_id}: api_response must bind engine_assertions.response")
    if proof == "api_response" and not (execution.get("engine_assertions") or {}).get("response"):
        raise ValueError(f"{assertion_id}: response assertion does not exist")
    if proof == "db_assertion":
        if not ref.startswith("engine_assertions.db["):
            raise ValueError(f"{assertion_id}: db_assertion must bind engine_assertions.db[index]")
        try:
            index = int(ref.removeprefix("engine_assertions.db[").removesuffix("]"))
            (execution.get("engine_assertions") or {}).get("db", [])[index]
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"{assertion_id}: DB assertion ref does not exist: {ref}") from exc
    if proof == "ui_check" and ref not in {"ui.extract", "ui.value_asserts", "ui.visibility_asserts", "ui.field_asserts"}:
        raise ValueError(f"{assertion_id}: unsupported UI proof ref: {ref}")
    if proof == "ui_check" and not (execution.get("ui") or {}).get(ref.split(".")[1]):
        raise ValueError(f"{assertion_id}: UI oracle does not exist: {ref}")
    if proof == "reconcile" and ref != "mapping":
        raise ValueError(f"{assertion_id}: reconcile must bind mapping")
    if proof == "reconcile" and not execution.get("mapping"):
        raise ValueError(f"{assertion_id}: suite-local mapping is required")
    if proof in {"event", "script"}:
        raise ValueError(f"{assertion_id}: canonical proof executor is not implemented: {proof}")
