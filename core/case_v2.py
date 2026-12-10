"""Case v2 contract, migration and deterministic validation."""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any


V2_REQUIRED = {"schema_version", "case_id", "title", "traceability", "intent", "preconditions", "action", "oracles"}
ORACLE_PROOFS = {"ui", "api", "db", "event", "manual"}
ORACLE_OPERATORS = {"equals", "not_equals", "contains", "exists", "matches", "gte", "lte", "in"}
# Only these operators may turn a run green. Weak checks (contains/exists) stay
# as auxiliary evidence; a case with none of these is INCONCLUSIVE, not PASS.
STRICT_OPERATORS = {"equals", "not_equals", "matches", "gte", "lte", "in"}
STEP_ACTIONS = {"page", "click", "fill", "select", "date", "press", "switch_tabs",
                "go_to_page", "select_first_row", "open_first_record",
                "prepare_filter", "check", "uncheck", "hover", "frame_click",
                # 列表/表格与导航类确定性动作:不需要语义定位,按结构直接执行。
                "check_row", "row_menu", "row_button", "reload", "back",
                # 写链路:单选、搜索选择、行内按钮、弹框确认、导出、上传、等待提示。
                "radio", "search_select", "row_click", "dialog_click", "download", "upload", "wait_for",
                # 复杂控件:级联(路径点选/复选)、可编辑网格单元格。
                "cascader", "check_cascader", "grid_cell"}
STEP_VALUE_ACTIONS = {"fill", "select", "date", "press", "radio", "search_select", "upload",
                      "grid_cell"}
STEP_TARGET_ACTIONS = {"click", "fill", "select", "date", "check", "uncheck", "hover", "frame_click",
                       "row_menu", "row_button", "radio", "search_select", "row_click", "dialog_click",
                       "download", "wait_for", "cascader", "check_cascader", "grid_cell"}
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
    if isinstance(migrated["preconditions"], str):
        migrated["preconditions"] = [line.strip() for line in migrated["preconditions"].splitlines()
                                     if line.strip()]
    if not migrated["preconditions"]:
        # v1 把前置放在 data.preconditions(import_casegen/import_suite 的写法);
        # 统一提升到用例顶层,报告与执行投影都能看到。
        data = case.get("data") if isinstance(case.get("data"), dict) else {}
        inherited = data.get("preconditions") or data.get("preconditions_text")
        if isinstance(inherited, str):
            inherited = [line.strip() for line in inherited.splitlines() if line.strip()]
        if inherited:
            migrated["preconditions"] = [str(item) for item in inherited]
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
    wait = case.get("wait") or {}
    if wait and (float(wait.get("timeout_s", 1)) <= 0 or float(wait.get("interval_s", 1)) <= 0):
        errors.append("wait timeout_s and interval_s must be positive")
    if "steps" in case:
        errors.extend(_validate_steps(case.get("steps")))
    for key in ("setup", "teardown", "data_setup", "data_teardown"):
        if key in case:
            errors.extend(_validate_phase(case.get(key), key))
    return errors


def _validate_phase(value: Any, key: str) -> list[str]:
    """setup/teardown：fixture 引用（字符串 / {fixture}）或内联步骤列表。"""
    if value in (None, "", [], {}):
        return []
    if isinstance(value, str):
        return [] if value.strip() else [f"{key} fixture id must not be blank"]
    if isinstance(value, dict):
        if value.get("fixture") is not None:
            if not str(value.get("fixture") or "").strip():
                return [f"{key} fixture id must not be blank"]
            if "force" in value and not isinstance(value["force"], bool):
                return [f"{key} force must be a boolean"]
            return []
        if isinstance(value.get("steps"), list):
            return _validate_steps(value["steps"])
        return [f"{key} must reference a fixture or provide steps"]
    if isinstance(value, list):
        return _validate_steps(value)
    return [f"{key} must be a fixture id, object or step list"]


def _validate_steps(steps: Any) -> list[str]:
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
        if action == "switch_tabs" and not isinstance(step.get("targets"), list):
            errors.append("step switch_tabs requires targets list")
        if action == "go_to_page" and step.get("value") in (None, ""):
            errors.append("step go_to_page requires value")
        if action in {"check_row", "row_menu", "select_first_row"}:
            row_no = step.get("row", 0)
            if not isinstance(row_no, int) or isinstance(row_no, bool) or row_no < 0:
                errors.append(f"step {action} requires non-negative integer row")
        if action == "row_click" and not str(step.get("row_text") or "").strip():
            errors.append("step row_click requires row_text")
        if action in {"cascader", "check_cascader"}:
            path = step.get("path")
            if not isinstance(path, list) or not path:
                errors.append(f"step {action} requires non-empty path list")
        if action == "grid_cell":
            row_no = step.get("row", 0)
            if not isinstance(row_no, int) or isinstance(row_no, bool) or row_no < 0:
                errors.append("step grid_cell requires non-negative integer row")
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


# 一个 dict 前置项要成为可执行 data_prep,必须携带造数语义的键;
# 只有 object/state 之类描述的是业务状态(如「订单处于待审批」),不是请求步骤。
PREP_STEP_KEYS = {"url", "method", "db_wait", "db_capture", "db_exec", "login_as",
                  "capture", "capture_poll", "session", "base_url", "body", "headers"}


def _manual_text(item: Any) -> str:
    """前置项 → 报告里可读的一行文字。"""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        text = str(item.get("text") or item.get("note") or item.get("desc")
                   or item.get("description") or "").strip()
        if text:
            return text
        parts = [str(value).strip() for value in item.values()
                 if isinstance(value, (str, int, float)) and str(value).strip()]
        if parts:
            return " / ".join(parts)
    return str(item or "").strip()


def _split_preconditions(items: list[Any], *, dicts_need_keys: bool = True) -> tuple[list[dict], list[str]]:
    """把前置条件拆成 (可执行造数步骤, 需人工准备的散文说明)。

    preconditions 的契约是字符串清单(散文);散文不是请求步骤,不能进 data_prep,
    否则执行侧会对字符串调 .get() 直接崩溃。dict 项仅在带造数键时视为步骤。
    """
    steps: list[dict] = []
    manual: list[str] = []
    for item in items or []:
        if isinstance(item, dict) and (not dicts_need_keys or PREP_STEP_KEYS & set(item)):
            steps.append(item)
            continue
        text = _manual_text(item)
        if text:
            manual.append(text)
    return steps, list(dict.fromkeys(manual))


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
    # 前置分流:dict 造数步骤进 data_prep;散文说明只进 manual_preconditions(报告可见),
    # 绝不把字符串当步骤执行(否则 engine 对 str 调 .get() 崩溃,误判为 ENV_ERROR)。
    authored_steps, authored_manual = _split_preconditions(
        list(execution.get("data_prep") or []), dicts_need_keys=False)
    prep_steps, manual = _split_preconditions(list(case.get("preconditions") or []))
    execution["data_prep"] = authored_steps + prep_steps
    manual = list(dict.fromkeys([*authored_manual, *manual]))
    if manual:
        execution["manual_preconditions"] = manual
    if isinstance(case.get("steps"), list):
        execution["steps"] = copy.deepcopy(case["steps"])
    projected["execution"] = execution
    projected["status"] = "ready" if case.get("status") == "ready" else str(case.get("status") or "draft")
    projected.pop("steps", None)  # v2 步骤只以 execution.steps 形式进入执行器
    projected["raw_v2"] = copy.deepcopy(case)
    return projected
