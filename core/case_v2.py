"""Case v2 contract, migration and deterministic validation."""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any


V2_REQUIRED = {"schema_version", "case_id", "title", "traceability", "intent", "preconditions", "action", "oracles"}
ORACLE_PROOFS = {"ui", "api", "db", "event", "manual"}
# 文件内容算子(download_file):导出类用例对下载产物的列头/行数/工作表/单元格做断言。
FILE_OPERATORS = {"columns_equals", "columns_count_equals", "columns_contains",
                  "columns_excludes", "rows_equals", "rows_equals_page_total",
                  "sheet_exists", "cell_equals"}
ORACLE_OPERATORS = {"equals", "not_equals", "contains", "exists", "matches", "gte", "lte", "in"} | FILE_OPERATORS
# Only these operators may turn a run green. Weak checks (contains/exists) stay
# as auxiliary evidence; a case with none of these is INCONCLUSIVE, not PASS.
# sheet_exists 与 exists 同类(只证明"存在"),不作门禁;其余文件算子带明确预期值。
STRICT_OPERATORS = {"equals", "not_equals", "matches", "gte", "lte", "in",
                    "columns_equals", "columns_count_equals",
                    "rows_equals", "rows_equals_page_total", "cell_equals"}
STEP_ACTIONS = {"page", "click", "fill", "select", "search_select", "date", "press",
                "switch_tabs", "go_to_page", "select_first_row", "open_first_record",
                "expand_row", "prepare_filter", "filter", "check", "uncheck", "hover",
                "frame_click", "download", "file_edit", "upload"}
STEP_VALUE_ACTIONS = {"fill", "filter", "select", "search_select", "date", "press"}
STEP_TARGET_ACTIONS = {"click", "fill", "filter", "select", "date", "check", "uncheck", "hover", "frame_click"}
# 下载/回传步骤至少要有触发方式(按钮文案或选择器);文件编辑必须带具体操作。
STEP_FILE_ACTIONS = {"download", "upload"}
FILE_EDIT_OPS = {"set_cell", "append_row", "replace_text"}
# v2 oracle 由 run_batch 的 v2 评估器直接判定,绑定到 oracle_results.<id>;
# db/event 仍需要 connector 给出具体执行目标(proof=db_assertion 等)。
NATIVE_ORACLE_PROOFS = {"ui", "api", "manual"}


def ui_from_steps(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """把 v2 步骤复用既有 steps_to_actions 翻译成可回放的 UI 动作。"""
    from core.case_execution import steps_to_actions

    ui: dict[str, Any] = {}
    for step in steps:
        if str(step.get("action") or "") == "page":
            ui.setdefault("page_url", str(step.get("value") or step.get("target") or ""))
    actions = steps_to_actions(steps)
    # 首个 page 已由 page_url 完成导航,不再重复 goto(多段 page 仍按序保留)。
    if (actions and actions[0].get("action") == "goto"
            and str(actions[0].get("url") or "") == str(ui.get("page_url") or "")):
        actions.pop(0)
    if actions:
        ui["actions"] = actions
    return ui


def migrate_v1(case: dict[str, Any]) -> dict[str, Any]:
    """Convert the existing canonical shape to a conservative v2 draft."""
    if int(case.get("schema_version") or 1) >= 2:
        return copy.deepcopy(case)
    migrated = copy.deepcopy(case)
    migrated["schema_version"] = 2
    migrated.setdefault("traceability", {"requirements": [], "rules": [], "risks": []})
    actions = case.get("actions") or []
    if isinstance(actions, dict):
        flattened = []
        for layer, items in actions.items():
            values = items if isinstance(items, list) else [items]
            for item in values:
                if isinstance(item, dict):
                    flattened.append({"layer": layer, **item})
        actions = flattened
    first_action = actions[0] if actions and isinstance(actions[0], dict) else {}
    migrated.setdefault("intent", {
        "target_object": str(case.get("feature") or "unknown"),
        "target_action": str(first_action.get("name") or first_action.get("action") or "verify"),
        "scenario": str(case.get("scenario_type") or "unspecified"),
        "under_test": str(case.get("feature") or case.get("case_id")),
    })
    migrated.setdefault("preconditions", [])
    action = first_action
    migrated["action"] = migrated.get("action") or {
        "capability": action.get("capability") or action.get("action_ref") or str(case.get("case_id")),
        "inputs": action.get("inputs") or {},
    }
    oracles = []
    for proof, items in (case.get("assertions") or {}).items():
        if proof == "source_text" or not isinstance(items, list):
            continue
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            oracles.append({
                "id": str(item.get("id") or f"{proof}-{index + 1}"),
                "subject": item.get("path") or item.get("field") or item.get("name") or proof,
                "operator": item.get("operator") or "exists",
                "expected": item.get("expected"),
                "proof": "ui" if proof == "ui" else "api" if proof == "api" else "db" if proof == "db" else "manual",
            })
    migrated["oracles"] = migrated.get("oracles") or oracles
    migrated.setdefault("wait", {})
    migrated.setdefault("open_questions", [])
    return migrated


def validate_v2(case: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    missing = sorted(V2_REQUIRED - set(case))
    errors.extend(f"missing key: {key}" for key in missing)
    if case.get("schema_version") != 2:
        errors.append("schema_version must be 2")
    if not isinstance(case.get("traceability"), dict):
        errors.append("traceability must be an object")
    intent = case.get("intent")
    if not isinstance(intent, dict) or not intent.get("under_test"):
        errors.append("intent.under_test is required")
    action = case.get("action")
    if not isinstance(action, dict) or not action.get("capability"):
        errors.append("action.capability is required")
    if not isinstance(case.get("preconditions"), list):
        errors.append("preconditions must be a list")
    seen: set[str] = set()
    for oracle in case.get("oracles") or []:
        if not isinstance(oracle, dict):
            errors.append("oracle must be an object")
            continue
        oid = str(oracle.get("id") or "")
        if not oid or oid in seen:
            errors.append(f"oracle id must be unique: {oid or '<empty>'}")
        seen.add(oid)
        if oracle.get("proof") not in ORACLE_PROOFS:
            errors.append(f"unsupported oracle proof: {oracle.get('proof')}")
        if oracle.get("operator") not in ORACLE_OPERATORS:
            errors.append(f"unsupported oracle operator: {oracle.get('operator')}")
        if not oracle.get("subject"):
            errors.append(f"oracle subject is required: {oid}")
        # api_field 的 path 是 JSON 字段路径;接口范围也写 path 会让执行期把它当
        # 字段路径去取值,必然 INCONCLUSIVE。这里把歧义挡在校验期,并给出正确写法。
        exec_shape = oracle.get("exec")
        if (isinstance(exec_shape, dict)
                and str(exec_shape.get("kind") or "") == "api_field"
                and "path" in exec_shape):
            errors.append(
                f"oracle {oid}: api_field 的 path 是 JSON 字段路径,接口范围请用 "
                f"path_template,字段路径请用 field_path"
                f"(如 path_template: /api/orders, field_path: data.total)")
    wait = case.get("wait") or {}
    if wait and (float(wait.get("timeout_s", 1)) <= 0 or float(wait.get("interval_s", 1)) <= 0):
        errors.append("wait timeout_s and interval_s must be positive")
    if str(case.get("risk") or "") == "write":
        # 写用例没有清理声明就不允许进入执行:残留无法核实等于没写完。
        from core.write_cleanup import cleanup_contract_errors

        errors.extend(cleanup_contract_errors(case))
    if "steps" in case:
        errors.extend(_validate_steps(case.get("steps"), oracle_ids=seen))
    errors.extend(_validate_pass_policy(case))
    if case.get("business_oracles") is not None:
        from core.business_oracle import validate_business_oracles

        errors.extend(validate_business_oracles(case))
    return errors


_PASS_POLICY_KEYS = {"type", "mode", "threshold", "critical", "weights",
                     "min_strict_ratio", "required_evidence", "block_on_cleanup_fail"}


def _validate_pass_policy(case: dict[str, Any]) -> list[str]:
    """校验可选的自定义成功规则 `pass_policy`,把配置错误挡在执行之前。"""
    raw = case.get("pass_policy")
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["pass_policy 必须是对象"]
    errors: list[str] = []
    for key in raw:
        if key not in _PASS_POLICY_KEYS:
            errors.append(f"pass_policy 含未知字段: {key}")
    from core.acceptance_gate import normalize_pass_policy

    try:
        normalize_pass_policy(raw)
    except ValueError as exc:
        errors.append(str(exc))
        return errors
    oracle_ids = {str(item.get("id") or "") for item in case.get("oracles") or []
                  if isinstance(item, dict)}
    # critical / weights 也可引用 business_oracle id(见 B2 模板库)。
    known_ids = set(oracle_ids)
    for item in case.get("business_oracles") or []:
        if isinstance(item, dict) and item.get("id"):
            known_ids.add(str(item["id"]))
    critical = raw.get("critical") or []
    if isinstance(critical, list):
        for cid in critical:
            if str(cid) not in known_ids:
                errors.append(f"pass_policy.critical 引用了不存在的 oracle id: {cid}")
    weights = raw.get("weights") or {}
    if isinstance(weights, dict):
        for wid in weights:
            if str(wid) not in known_ids:
                errors.append(f"pass_policy.weights 引用了不存在的 oracle id: {wid}")
    return errors


def _validate_steps(steps: Any, *, oracle_ids: Any = None) -> list[str]:
    errors: list[str] = []
    if not isinstance(steps, list):
        return ["steps must be a list"]
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            errors.append(f"step {index} must be an object")
            continue
        action = str(step.get("action") or "")
        if action not in STEP_ACTIONS:
            errors.append(f"unsupported step action: {action or '<empty>'}")
            continue
        if action in STEP_TARGET_ACTIONS and not str(step.get("target") or "").strip():
            errors.append(f"step {action} requires target")
        if action in STEP_VALUE_ACTIONS and "value" not in step:
            errors.append(f"step {action} requires value")
        if (action in STEP_FILE_ACTIONS
                and not (str(step.get("target") or "").strip()
                         or str(step.get("selector") or "").strip())):
            errors.append(f"step {action} requires target or selector")
        if action == "file_edit":
            ops = step.get("ops")
            if not isinstance(ops, list) or not ops:
                errors.append("step file_edit requires non-empty ops list")
            else:
                for index, item in enumerate(ops):
                    if not isinstance(item, dict) or item.get("op") not in FILE_EDIT_OPS:
                        errors.append(
                            f"step file_edit ops[{index}] op must be one of "
                            f"{sorted(FILE_EDIT_OPS)}")
        if action == "switch_tabs" and not isinstance(step.get("targets"), list):
            errors.append("step switch_tabs requires targets list")
        if action == "go_to_page" and step.get("value") in (None, ""):
            errors.append("step go_to_page requires value")
        if "checkpoint" in step:
            from core.step_checkpoint import checkpoint_errors

            errors.extend(f"step {index} {message}"
                          for message in checkpoint_errors(step, oracle_ids=oracle_ids))
    return errors


def oracle_evidence(case: dict[str, Any], *, api: Any = None, ui: Any = None,
                    db: Any = None, event: Any = None, manual: Any = None) -> dict[str, Any]:
    """Build the proof namespace used by the v2 oracle evaluator."""
    return {"api": api, "ui": ui, "db": db, "event": event, "manual": manual}


def wait_config(case: dict[str, Any]) -> dict[str, Any]:
    wait = dict(case.get("wait") or {})
    return {"until": str(wait.get("until") or ""),
            "timeout_s": float(wait.get("timeout_s") or 0),
            "interval_s": float(wait.get("interval_s") or 1)}


def content_hash(case: dict[str, Any]) -> str:
    clean = {k: v for k, v in case.items() if k not in {"approval", "compiled"}}
    return hashlib.sha256(json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def content_hash_matches(stored: Any, case: dict[str, Any]) -> bool:
    """审批记录的 content_hash 是否与当前用例内容一致。

    统一口径为 content_hash() 的完整 64 位 sha256;兼容历史 16 位前缀
    (早期 suite_dsl.case_content_hash 的截断值)。
    """
    text = str(stored or "").strip()
    if not text:
        return False
    full = content_hash(case)
    return text == full or text == full[:16]


def to_legacy_execution(case: dict[str, Any]) -> dict[str, Any]:
    """Project v2 into the current deterministic executor shape.

    The projection preserves v2 intent and oracles in ``raw`` while allowing
    existing adapters to execute the action before their native v2 bindings
    are introduced.
    """
    projected = copy.deepcopy(case)
    action = dict(case.get("action") or {})
    oracle_groups: dict[str, list[dict[str, Any]]] = {}
    bindings: dict[str, dict[str, Any]] = {}
    oracles = case.get("oracles") or []
    for oracle in oracles:
        proof = str(oracle.get("proof") or "manual")
        item = {"id": oracle.get("id"), "subject": oracle.get("subject"),
                "operator": oracle.get("operator"), "expected": oracle.get("expected")}
        oracle_groups.setdefault(proof, []).append(item)
        oid = str(oracle["id"])
        if proof in NATIVE_ORACLE_PROOFS:
            bindings[oid] = {"layer": proof, "proof": "v2_oracle",
                             "ref": f"oracle_results.{oid}"}
        else:
            bindings[oid] = {"layer": proof, "proof": proof, "ref": str(oracle.get("subject"))}
    layer_names = {"ui": "ui", "api": "api", "db": "db", "event": "script", "manual": "manual"}
    required = [layer_names.get(str(oracle.get("proof")), "manual") for oracle in case.get("oracles") or []]
    projected["layers"] = {"required": sorted(set(required))}
    projected["assertions"] = {layer_names.get(key, key): value for key, value in oracle_groups.items()}
    projected["actions"] = [{"capability": action.get("capability"), "inputs": action.get("inputs") or {}}]
    execution = dict(case.get("execution") or {})
    steps = case.get("steps") if isinstance(case.get("steps"), list) else None
    execution.setdefault("mode", str(action.get("mode") or ("ui" if steps else "api")))
    if steps:
        native_ui = ui_from_steps(steps)
        if native_ui:
            ui_cfg = execution.setdefault("ui", {})
            for key, value in native_ui.items():
                ui_cfg.setdefault(key, copy.deepcopy(value))
    if any(str(oracle.get("proof")) == "api" for oracle in oracles):
        # 不指定接口时抓页面全部 xhr/fetch,由 oracle subject 在响应里取值。
        execution.setdefault("ui", {}).setdefault("url_pattern", "")
    execution.setdefault("feature", str((case.get("intent") or {}).get("under_test") or ""))
    execution.setdefault("action_ref", str(action.get("capability") or ""))
    execution.setdefault("engine_assertions", projected["assertions"])
    execution.setdefault("assertion_bindings", bindings)
    execution.setdefault("data_prep", list(case.get("preconditions") or []))
    if isinstance(case.get("steps"), list):
        execution["steps"] = copy.deepcopy(case["steps"])
    projected["execution"] = execution
    projected["status"] = "ready" if case.get("status") == "ready" else str(case.get("status") or "draft")
    projected.pop("steps", None)  # v2 步骤只以 execution.steps 形式进入执行器
    projected["raw_v2"] = copy.deepcopy(case)
    return projected
