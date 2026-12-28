"""v2 用例执行绑定:通用生成器 + 校验链。

输入: requirement-intake 产出的 v2 草稿(通常没有 suite_id / execution / cleanup)
      + 目标 suite 布局(<workspace>/suites/<suite_id>/suite.yaml,可选 connector.yaml)。
输出: 绑定后的用例副本 + 校验报告。

生成器只补齐"执行绑定"字段,不改业务字段(oracles / action / intent / steps):
  - suite_id
  - execution.mode(显式 execution.mode → action.mode → connector action.mode → 推断)
  - execution.assertion_bindings(全部 oracle id)
      · ui/api/manual → {layer, proof: v2_oracle, ref: oracle_results.<id>}
      · db → connector 提供的 assertion_bindings,或 engine_assertions.db[i]
      · event → 报错(当前编译器没有 event 执行器)
  - execution.engine_assertions(connector action/oracle 定义里带的断言)
  - execution.action_ref(connector 有同名 action 才引用,否则置空避免 unknown action_ref)
  - cleanup: 只读用例缺省 {"strategy": "none", "targets": []}
  - 内容变更后的审批失效标记(approval.status=needs_reapproval + stale + current_hash)

校验链:
  1. validate_v2
  2. suite_id / suite 一致性
  3. dry-run: 以 status=ready + 临时 approval(human_verified + content_hash + connector_hash)
     调真实 compile_case,校验投影、绑定目标、层覆盖与 connector 绑定
  4. 全部通过 → 把 status 提升为 ready
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

from core.case_v2 import NATIVE_ORACLE_PROOFS, content_hash, content_hash_matches, validate_v2
from core.suite_compiler import compile_case
from core.suite_context import SuiteContext
from core.suite_dsl import EXEC_MODES, load_yaml, source_hash


BINDING_SCHEMA_VERSION = 1
# score_case 在 ready 时要求这些层存在 cleanup 声明。
CLEANUP_LAYERS = {"ui", "api", "db"}
_LAYER_BY_PROOF = {"ui": "ui", "api": "api", "db": "db", "event": "script", "manual": "manual"}
_DB_REF = re.compile(r"^engine_assertions\.db\[(\d+)\]$")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _derive_workspace(suite_dir: Path) -> Path:
    for parent in suite_dir.parents:
        if parent.name == "suites":
            return parent.parent
    raise ValueError(f"suite 目录必须位于 <workspace>/suites/ 下: {suite_dir}")


def load_suite_bundle(suite_path: str | Path, workspace: str | Path | None = None) -> dict[str, Any]:
    """读取 suite 目录(或 suite.yaml 文件)及其 connector;返回绑定/校验所需的上下文包。"""
    target = Path(suite_path)
    if target.is_dir():
        suite_dir = target.resolve()
        suite_file = suite_dir / "suite.yaml"
    elif target.is_file():
        suite_file = target.resolve()
        suite_dir = suite_file.parent
    else:
        raise FileNotFoundError(f"suite 目录或 suite.yaml 不存在: {suite_path}")
    if not suite_file.is_file():
        raise ValueError(f"suite.yaml not found: {suite_file}")
    suite = load_yaml(suite_file)
    if not isinstance(suite, dict):
        raise ValueError(f"suite.yaml 必须是对象: {suite_file}")
    suite_id = _text(suite.get("suite_id"))
    if not suite_id:
        raise ValueError(f"suite.yaml 缺少 suite_id: {suite_file}")
    ws = Path(workspace).resolve() if workspace else _derive_workspace(suite_dir)
    context = SuiteContext.create(suite_dir, ws)
    connector: dict[str, Any] | None = None
    connector_hash = ""
    if suite.get("connector"):
        connector_path = context.resolve(str(suite["connector"]))
        connector = load_yaml(connector_path)
        if not isinstance(connector, dict):
            raise ValueError(f"connector 必须是对象: {connector_path}")
        if _text(connector.get("suite_id")) != suite_id:
            raise ValueError("connector suite_id mismatch")
        connector_hash = source_hash(connector)
    return {
        "suite_id": suite_id,
        "suite": suite,
        "suite_dir": suite_dir,
        "workspace": ws,
        "context": context,
        "connector": connector,
        "connector_hash": connector_hash,
    }


def _infer_mode(execution: dict[str, Any], action: dict[str, Any],
                action_def: dict[str, Any] | None, steps: list[Any],
                oracles: list[dict[str, Any]]) -> str:
    for candidate in (execution.get("mode"), action.get("mode"), (action_def or {}).get("mode")):
        if _text(candidate) in EXEC_MODES:
            return _text(candidate)
    proofs = {_text(item.get("proof") or "manual") for item in oracles}
    if steps or "ui" in proofs:
        return "ui"
    if proofs & {"api", "db"}:
        return "reconcile"
    return "ui"


def _db_slot(ref: Any) -> int | None:
    match = _DB_REF.match(_text(ref))
    return int(match.group(1)) if match else None


def _mark_approval_stale(bound: dict[str, Any]) -> bool:
    """内容变更后把既有审批标记为 needs_reapproval(与 case-merge 同一约定)。"""
    approval = bound.get("approval")
    if not isinstance(approval, dict):
        return False
    status = _text(approval.get("status"))
    if status not in {"human_verified", "needs_reapproval"}:
        return False
    if status == "human_verified" and content_hash_matches(approval.get("content_hash"), bound):
        return False
    new_hash = content_hash(bound)
    if status == "needs_reapproval" and approval.get("current_hash") == new_hash:
        return False
    previous = _text(approval.get("previous_status")) or (
        status if status == "human_verified" else "human_verified")
    bound["approval"] = {
        **approval,
        "status": "needs_reapproval",
        "previous_status": previous,
        "current_hash": new_hash,
        "stale": True,
    }
    return True


def generate_binding(case: dict[str, Any], *, suite: dict[str, Any],
                     connector: dict[str, Any] | None = None) -> dict[str, Any]:
    """纯生成(不编译):返回 {"case": 绑定副本, "errors": [...], "notes": [...]};不修改入参。"""
    if not isinstance(case, dict):
        raise ValueError("case 必须是对象")
    errors: list[str] = []
    notes: list[str] = []
    original = copy.deepcopy(case)
    case_id = _text(case.get("case_id")) or "<case>"
    if int(case.get("schema_version") or 1) < 2:
        errors.append(f"{case_id}: not a v2 case (schema_version must be 2)")
        return {"case": original, "errors": errors, "notes": notes}
    v2_errors = validate_v2(case)
    if v2_errors:
        errors.extend(f"{case_id}: invalid case v2: {error}" for error in v2_errors)
        return {"case": original, "errors": errors, "notes": notes}
    suite_id = _text(suite.get("suite_id"))
    if not suite_id:
        raise ValueError("suite_id is required")
    case_suite = _text(case.get("suite_id"))
    if case_suite and case_suite != suite_id:
        errors.append(f"{case_id}: suite_id mismatch: case={case_suite}, suite={suite_id}")
        return {"case": original, "errors": errors, "notes": notes}

    bound = copy.deepcopy(case)
    if case_suite != suite_id:
        bound["suite_id"] = suite_id
        notes.append(f"{case_id}: suite_id={suite_id}")

    oracles = [item for item in (bound.get("oracles") or []) if isinstance(item, dict)]
    oracle_ids = [_text(item.get("id")) for item in oracles]
    action = bound.get("action") if isinstance(bound.get("action"), dict) else {}
    steps = bound.get("steps") if isinstance(bound.get("steps"), list) else []
    execution = copy.deepcopy(bound.get("execution")) if isinstance(bound.get("execution"), dict) else {}

    capability = _text(action.get("capability"))
    connector_actions = connector.get("actions") if isinstance(connector, dict) else None
    action_def = (connector_actions.get(capability)
                  if isinstance(connector_actions, dict) and capability else None)
    action_def = action_def if isinstance(action_def, dict) else None

    # connector 生效时 action_ref 必须指向存在的 action,否则 resolve_bindings 会抛 unknown action_ref。
    if connector is not None:
        if action_def is not None:
            execution.setdefault("action_ref", capability)
        elif "action_ref" not in execution:
            execution["action_ref"] = ""
            notes.append(f"{case_id}: connector 无 action '{capability}',action_ref 置空")

    mode = _infer_mode(execution, action, action_def, steps, oracles)
    if execution.get("mode") != mode:
        execution["mode"] = mode
        notes.append(f"{case_id}: execution.mode={mode}")

    # ── assertion_bindings / engine_assertions ────────────────────────────
    bindings: dict[str, dict[str, Any]] = {}
    if isinstance(execution.get("assertion_bindings"), dict):
        for key, value in execution["assertion_bindings"].items():
            if isinstance(value, dict):
                bindings[key] = copy.deepcopy(value)
    engine_assertions: dict[str, Any] = {}
    if isinstance(execution.get("engine_assertions"), dict):
        engine_assertions = copy.deepcopy(execution["engine_assertions"])

    definitions: list[tuple[dict[str, Any], bool]] = []
    if action_def is not None:
        definitions.append((action_def, True))
    connector_oracles = connector.get("oracles") if isinstance(connector, dict) else None
    if isinstance(connector_oracles, dict):
        for name in sorted(connector_oracles):
            definition = connector_oracles[name]
            if isinstance(definition, dict):
                definitions.append((definition, False))

    for definition, always_used in definitions:
        contributed = always_used
        def_bindings = definition.get("assertion_bindings")
        if isinstance(def_bindings, dict):
            for oid, binding in def_bindings.items():
                if oid in oracle_ids and oid not in bindings and isinstance(binding, dict):
                    bindings[oid] = copy.deepcopy(binding)
                    contributed = True
                    notes.append(
                        f"{case_id}: {oid} 使用 connector 绑定 "
                        f"{_text(binding.get('proof'))}:{_text(binding.get('ref'))}")
        if not contributed:
            continue
        def_assertions = definition.get("engine_assertions")
        if isinstance(def_assertions, dict):
            for layer, value in def_assertions.items():
                if layer not in engine_assertions:
                    engine_assertions[layer] = copy.deepcopy(value)

    db_slots = engine_assertions.get("db")
    db_slots = db_slots if isinstance(db_slots, list) else []
    used_db = {index for index in (_db_slot(item.get("ref")) for item in bindings.values()) if index is not None}

    def _next_db_slot() -> int | None:
        index = 0
        while index in used_db:
            index += 1
        return index if index < len(db_slots) else None

    unresolved: list[str] = []
    for oracle in oracles:
        oid = _text(oracle.get("id"))
        proof = _text(oracle.get("proof") or "manual")
        if not oid or oid in bindings:
            continue
        if proof in NATIVE_ORACLE_PROOFS:
            bindings[oid] = {"layer": proof, "proof": "v2_oracle", "ref": f"oracle_results.{oid}"}
        elif proof == "db":
            slot = _next_db_slot()
            if slot is None:
                unresolved.append(
                    f"{case_id}: oracle {oid} proof=db 需要 connector 提供 db 断言绑定"
                    f"(engine_assertions.db 或 assertion_bindings)")
            else:
                used_db.add(slot)
                bindings[oid] = {"layer": "db", "proof": "db_assertion",
                                 "ref": f"engine_assertions.db[{slot}]"}
                notes.append(f"{case_id}: {oid} → engine_assertions.db[{slot}]")
        elif proof == "event":
            unresolved.append(f"{case_id}: oracle {oid} proof=event 暂无执行器绑定(编译器不支持 event proof)")
        else:
            unresolved.append(f"{case_id}: oracle {oid} proof={proof} 无法绑定")

    errors.extend(unresolved)
    if bindings:
        execution["assertion_bindings"] = bindings
    if engine_assertions:
        execution["engine_assertions"] = engine_assertions
    bound["execution"] = execution

    # ── 只读用例的 cleanup 缺省声明(仅 ui/api/db 层需要) ──────────────────
    risk = _text(bound.get("risk")).lower()
    required_layers = {_LAYER_BY_PROOF.get(_text(item.get("proof") or "manual"), "manual")
                       for item in oracles}
    if not bound.get("cleanup") and risk != "write" and required_layers & CLEANUP_LAYERS:
        bound["cleanup"] = {"strategy": "none", "targets": []}
        notes.append(f"{case_id}: 只读用例补 cleanup=strategy:none")

    # ── connector 指纹(与 suite_compiler 的 approval.connector_hash 校验对齐) ──
    if isinstance(connector, dict):
        connector_hash = source_hash(connector)
        approval = bound.get("approval") if isinstance(bound.get("approval"), dict) else {}
        if approval.get("connector_hash") != connector_hash:
            bound["approval"] = {**approval, "connector_hash": connector_hash}
            notes.append(f"{case_id}: approval.connector_hash={connector_hash}")

    # ── 内容变更 → 审批失效标记 ──────────────────────────────────────────
    if content_hash(bound) != content_hash(original) and _mark_approval_stale(bound):
        notes.append(f"{case_id}: 内容已变更,approval 标记 needs_reapproval")

    return {"case": bound, "errors": errors, "notes": notes}


def validate_binding(case: dict[str, Any], *, bundle: dict[str, Any]) -> dict[str, Any]:
    """对绑定后的用例跑校验链;用真实 compile_case 做 dry-run(临时 status=ready + 审批哈希)。"""
    suite = bundle["suite"]
    context: SuiteContext = bundle["context"]
    errors: list[str] = []
    suite_id = _text(suite.get("suite_id"))
    required_layers = sorted({
        _LAYER_BY_PROOF.get(_text(item.get("proof") or "manual"), "manual")
        for item in (case.get("oracles") or []) if isinstance(item, dict)
    })
    compile_info: dict[str, Any] = {
        "ok": False, "error": "", "case_id": "", "mode": "", "kind": "",
        "required_layers": required_layers,
    }
    v2_errors = validate_v2(case)
    errors.extend(f"invalid case v2: {error}" for error in v2_errors)
    if _text(case.get("suite_id")) != suite_id:
        errors.append(
            f"suite_id mismatch: case={_text(case.get('suite_id')) or '<missing>'}, suite={suite_id}")
    if not errors:
        dry = copy.deepcopy(case)
        dry["status"] = "ready"
        approval: dict[str, Any] = {"status": "human_verified", "content_hash": content_hash(dry)}
        if bundle.get("connector_hash"):
            approval["connector_hash"] = bundle["connector_hash"]
        dry["approval"] = approval
        try:
            spec = compile_case(dry, suite, context)
        except (ValueError, KeyError, TypeError) as exc:
            compile_info["error"] = str(exc)
            errors.append(f"compile: {exc}")
        else:
            compile_info.update({
                "ok": True, "error": "", "case_id": spec.case_id,
                "mode": spec.mode, "kind": spec.kind,
            })
    return {"ok": not errors, "errors": errors, "compile": compile_info}


def bind_case(case: dict[str, Any], *, bundle: dict[str, Any]) -> dict[str, Any]:
    """生成绑定 → dry-run 校验 → 全部通过后把 status 提升为 ready。"""
    case_id = _text((case or {}).get("case_id")) if isinstance(case, dict) else ""
    case_id = case_id or "<case>"
    generated = generate_binding(case, suite=bundle["suite"], connector=bundle.get("connector"))
    bound = generated["case"]
    errors = list(generated["errors"])
    notes = list(generated["notes"])
    compile_info: dict[str, Any] = {
        "ok": False, "error": "", "case_id": "", "mode": "", "kind": "",
        "required_layers": sorted({
            _LAYER_BY_PROOF.get(_text(item.get("proof") or "manual"), "manual")
            for item in (bound.get("oracles") or []) if isinstance(item, dict)
        }),
    }
    if not errors:
        validation = validate_binding(bound, bundle=bundle)
        errors.extend(validation["errors"])
        compile_info = validation["compile"]
    ready = not errors
    if ready and _text(bound.get("status")) in {"", "draft"}:
        bound["status"] = "ready"
        notes.append(f"{case_id}: status → ready")
    approval = bound.get("approval") if isinstance(bound.get("approval"), dict) else {}
    if ready and _text(approval.get("status")) == "needs_reapproval":
        # status 提升为 ready 后,current_hash 要指向最终绑定内容
        new_hash = content_hash(bound)
        if approval.get("current_hash") != new_hash:
            approval["current_hash"] = new_hash
    approval_status = _text(approval.get("status"))
    execution = bound.get("execution") if isinstance(bound.get("execution"), dict) else {}
    return {
        "schema_version": BINDING_SCHEMA_VERSION,
        "case_id": case_id,
        "ready": ready,
        "status": _text(bound.get("status")),
        "bound_case": bound,
        "execution": {
            "mode": _text(execution.get("mode")),
            "action_ref": _text(execution.get("action_ref")),
            "assertion_bindings": copy.deepcopy(execution.get("assertion_bindings") or {}),
        },
        "approval": {
            "status": approval_status,
            "content_hash_matches": bool(
                approval_status == "human_verified"
                and content_hash_matches(approval.get("content_hash"), bound)),
        },
        "errors": errors,
        "notes": notes,
        "compile": compile_info,
    }
