"""Suite `sequences`: 多条用例按声明顺序串成一条业务流。

suite 级可选段 `sequences`，不写则 validate/plan/execution/acceptance 行为完全不变。
- D1 校验：case_key 必须存在、变量只允许指向前序步骤输出、禁重复 step id / 自引用；
- D2 变量：`${seq.<step_id>.<output>}` 从前序步骤可导出输出取值，取不到 → 该步 BLOCKED（不猜）；
- D3 执行：严格按声明顺序不重排；每步独立证据目录；fail_policy stop/continue；序列级清理；
- D4 判定：任一步 FAIL → FAIL；有 BLOCKED/INCONCLUSIVE/SKIPPED → INCONCLUSIVE；
  清理未 PASSED 或 residue > 0 → FAIL；清理无法核实 → INCONCLUSIVE。
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Callable


FAIL_POLICIES = {"stop", "continue"}
CLEANUP_SCOPES = {"sequence", "case"}
DEFAULT_FAIL_POLICY = "stop"
DEFAULT_CLEANUP_SCOPE = "sequence"
SEQUENCE_KEYS = {"sequence_id", "goal", "steps", "fail_policy", "cleanup_scope", "preconditions"}
STEP_KEYS = {"step_id", "case_key", "inputs"}

_SAFE_SEQUENCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
_SAFE_STEP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
_VAR = re.compile(r"\$\{seq\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_.-]+)\}")
_TOKEN = re.compile(r"\$\{[^}]*\}")

_STEP_FAIL = {"FAIL", "FAILED", "ERROR", "ENV_ERROR", "INVALID_SPEC", "PREREQUISITE_FAILED"}
_STEP_PASS = {"PASS", "PASSED"}
_STEP_SKIPPED = "SKIPPED"
_PLACEHOLDER = "${seq.%s.%s}"


# ── 基础工具 ──────────────────────────────────────────────────────────────────


def sequence_step_id(step: dict[str, Any], index: int = 0) -> str:
    """步骤标识：显式 step_id 优先，否则缺省为 case_key。"""
    explicit = str(step.get("step_id") or "").strip()
    if explicit:
        return explicit
    return str(step.get("case_key") or f"step-{index}").strip()


def _sequence_id(sequence: dict[str, Any]) -> str:
    return str(sequence.get("sequence_id") or "").strip()


def _fail_policy(sequence: dict[str, Any]) -> str:
    return str(sequence.get("fail_policy") or DEFAULT_FAIL_POLICY).strip()


def _cleanup_scope(sequence: dict[str, Any]) -> str:
    return str(sequence.get("cleanup_scope") or DEFAULT_CLEANUP_SCOPE).strip()


def _residue_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _step_references(inputs: Any) -> list[tuple[str, str]]:
    """列出 inputs 里所有合法变量引用 (step_id, output_name) 及格式错误。"""
    refs: list[tuple[str, str]] = []
    if not isinstance(inputs, dict):
        return refs
    for value in inputs.values():
        if not isinstance(value, str):
            continue
        for token in _TOKEN.findall(value):
            match = _VAR.fullmatch(token)
            if match:
                refs.append((match.group(1), match.group(2)))
    return refs


def _variable_errors(value: Any, prior_ids: set[str], sequence_id: str, step_label: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(value, str):
        return errors
    tokens = _TOKEN.findall(value)
    if value.count("${") != len(tokens):
        errors.append(
            f"sequence {sequence_id}: step {step_label}: malformed sequence variable "
            "(expected ${seq.<step_id>.<output>})")
        return errors
    for token in tokens:
        match = _VAR.fullmatch(token)
        if not match:
            errors.append(
                f"sequence {sequence_id}: step {step_label}: malformed sequence variable "
                f"{token} (expected ${{seq.<step_id>.<output>}})")
            continue
        ref = match.group(1)
        if ref not in prior_ids:
            errors.append(
                f"sequence {sequence_id}: step {step_label}: variable {token} "
                "must reference an earlier step output")
    return errors


# ── D1 DSL 校验 ───────────────────────────────────────────────────────────────


def validate_sequences(suite: dict[str, Any], *, case_keys: set[str] | None = None) -> list[str]:
    """校验 suite 的 `sequences` 段；未声明/空列表返回 []（零回归）。"""
    if not isinstance(suite, dict):
        return []
    if "sequences" not in suite or suite.get("sequences") in (None, []):
        return []
    sequences = suite.get("sequences")
    if not isinstance(sequences, list):
        return ["sequences must be a list"]

    errors: list[str] = []
    seen_sequences: set[str] = set()
    for seq_index, sequence in enumerate(sequences):
        if not isinstance(sequence, dict):
            errors.append(f"sequence[{seq_index}]: must be a dict")
            continue
        sid = _sequence_id(sequence)
        if not _SAFE_SEQUENCE_ID.fullmatch(sid):
            errors.append(f"sequence[{seq_index}]: sequence_id is missing or unsafe")
            sid = sid or f"#{seq_index}"
        elif sid in seen_sequences:
            errors.append(f"duplicate sequence_id: {sid}")
        seen_sequences.add(sid)
        for key in sorted(set(sequence) - SEQUENCE_KEYS):
            errors.append(f"sequence {sid}: unknown key: {key}")
        if "goal" in sequence and not isinstance(sequence.get("goal"), str):
            errors.append(f"sequence {sid}: goal must be a string")
        policy = _fail_policy(sequence)
        if policy not in FAIL_POLICIES:
            errors.append(f"sequence {sid}: fail_policy must be one of {sorted(FAIL_POLICIES)}")
        scope = _cleanup_scope(sequence)
        if scope not in CLEANUP_SCOPES:
            errors.append(f"sequence {sid}: cleanup_scope must be one of {sorted(CLEANUP_SCOPES)}")
        preconditions = sequence.get("preconditions")
        if preconditions is not None and (
            not isinstance(preconditions, list)
            or any(not isinstance(item, str) for item in preconditions)
        ):
            errors.append(f"sequence {sid}: preconditions must be a list of strings")
        steps = sequence.get("steps")
        if not isinstance(steps, list) or not steps:
            errors.append(f"sequence {sid}: steps must be a non-empty list")
            continue

        prior_ids: set[str] = set()
        seen_step_ids: set[str] = set()
        for index, step in enumerate(steps):
            label = f"#{index}"
            if not isinstance(step, dict):
                errors.append(f"sequence {sid}: step {label}: must be a dict")
                continue
            for key in sorted(set(step) - STEP_KEYS):
                errors.append(f"sequence {sid}: step {label}: unknown key: {key}")
            case_key = str(step.get("case_key") or "").strip()
            if not case_key:
                errors.append(f"sequence {sid}: step {label}: case_key is required")
            elif case_keys is not None and case_key not in case_keys:
                errors.append(f"sequence {sid}: step {label}: unknown case_key: {case_key}")
            explicit_id = step.get("step_id")
            if explicit_id is not None and explicit_id != "":
                if not isinstance(explicit_id, str) or not _SAFE_STEP_ID.fullmatch(explicit_id):
                    errors.append(f"sequence {sid}: step {label}: step_id is missing or unsafe")
            step_id = sequence_step_id(step, index)
            if step_id in seen_step_ids:
                errors.append(f"sequence {sid}: duplicate step id: {step_id}")
            inputs = step.get("inputs")
            if inputs is not None and not isinstance(inputs, dict):
                errors.append(f"sequence {sid}: step {label}: inputs must be a dict")
            elif isinstance(inputs, dict):
                if any(not isinstance(key, str) or not key.strip() for key in inputs):
                    errors.append(f"sequence {sid}: step {label}: input keys must be non-empty strings")
                for value in inputs.values():
                    errors.extend(_variable_errors(value, prior_ids, sid, step_id))
            seen_step_ids.add(step_id)
            prior_ids.add(step_id)
    return errors


# ── D1 规划 ───────────────────────────────────────────────────────────────────


def _as_case_keys(case_keys: Any) -> set[str] | None:
    if case_keys is None:
        return None
    return {str(key) for key in case_keys if str(key or "").strip()}


def _find_spec(specs: list[Any], case_key: str) -> Any | None:
    for spec in specs or []:
        raw = getattr(spec, "raw", {}) if not isinstance(spec, dict) else spec
        if not isinstance(raw, dict):
            raw = {}
        canonical_key = str(raw.get("canonical_case_key") or "")
        case_id = str(getattr(spec, "case_id", "") if not isinstance(spec, dict) else spec.get("case_id", ""))
        canonical_id = str(raw.get("canonical_case_id") or "")
        if case_key in {canonical_key, case_id, canonical_id}:
            return spec
        if canonical_key and canonical_key.split("/")[-1] == case_key:
            return spec
    return None


def _plan_step(index: int, sequence_id: str, step: dict[str, Any], specs: list[Any],
               available: set[str] | None) -> dict[str, Any]:
    step_id = sequence_step_id(step, index)
    case_key = str(step.get("case_key") or "").strip()
    inputs = step.get("inputs") if isinstance(step.get("inputs"), dict) else {}
    depends_on: list[str] = []
    for ref, _ in _step_references(inputs):
        if ref not in depends_on:
            depends_on.append(ref)
    spec = _find_spec(specs, case_key)
    if spec is not None:
        state = "EXECUTION_READY"
        case_id = str(getattr(spec, "case_id", "") if not isinstance(spec, dict) else spec.get("case_id", ""))
        raw = spec.get("raw", {}) if isinstance(spec, dict) else getattr(spec, "raw", {})
        reason = str((raw or {}).get("execution_source") or "approved_canonical") if isinstance(raw, dict) else "approved_canonical"
    elif available is not None and case_key not in available:
        state = "INVALID"
        case_id = ""
        reason = f"unknown case_key: {case_key}"
    else:
        state = "BLOCKED"
        case_id = ""
        reason = "case has no executable compiled spec (not execution ready)"
    return {
        "index": index,
        "step_id": step_id,
        "case_key": case_key,
        "case_id": case_id,
        "inputs": dict(inputs),
        "depends_on": depends_on,
        "evidence_dir": f"sequences/{sequence_id}/steps/{index:02d}-{step_id}",
        "state": state,
        "reason": reason,
    }


def build_sequence_plan(suite: dict[str, Any], *, specs: list[Any] | None = None,
                        case_keys: Any = None) -> dict[str, Any]:
    """为 suite 里的每条序列产出一份可执行的步骤计划（不动执行顺序）。"""
    available = _as_case_keys(case_keys)
    errors = validate_sequences(suite, case_keys=available)
    sequences = suite.get("sequences") if isinstance(suite, dict) else None
    plans: list[dict[str, Any]] = []
    if isinstance(sequences, list):
        for sequence in sequences:
            if not isinstance(sequence, dict):
                continue
            sid = _sequence_id(sequence)
            steps = sequence.get("steps") if isinstance(sequence.get("steps"), list) else []
            rows = [
                _plan_step(index, sid, step, list(specs or []), available)
                for index, step in enumerate(steps) if isinstance(step, dict)
            ]
            plans.append({
                "sequence_id": sid,
                "goal": str(sequence.get("goal") or ""),
                "fail_policy": _fail_policy(sequence),
                "cleanup_scope": _cleanup_scope(sequence),
                "preconditions": list(sequence.get("preconditions") or [])
                if isinstance(sequence.get("preconditions"), list) else [],
                "steps": rows,
            })
    return {
        "suite_id": str((suite or {}).get("suite_id") or ""),
        "sequences": plans,
        "errors": errors,
    }


def _sequence_table_lines(sequence: dict[str, Any]) -> list[str]:
    lines = [
        f"## {sequence.get('sequence_id', '')}", "",
        f"- 目标: {sequence.get('goal', '')}",
        f"- fail_policy: `{sequence.get('fail_policy', '')}`",
        f"- cleanup_scope: `{sequence.get('cleanup_scope', '')}`",
        f"- verdict: `{sequence.get('verdict', '')}`",
        "",
        "|#|step_id|case_key|状态|证据目录|",
        "|---|---|---|---|---|",
    ]
    for row in sequence.get("steps") or []:
        if not isinstance(row, dict):
            continue
        status = row.get("verdict") or row.get("state") or ""
        lines.append(
            f"|{row.get('index', '')}|{row.get('step_id', '')}|{row.get('case_key', '')}|"
            f"{status}|{row.get('evidence_dir', '')}|"
        )
    if sequence.get("cleanup"):
        cleanup = sequence["cleanup"]
        lines.append("")
        lines.append(
            f"- 清理: status=`{cleanup.get('status', '')}` residue=`{cleanup.get('residue')}`"
        )
    for reason in sequence.get("reasons") or []:
        lines.append(f"- 原因: {reason}")
    lines.append("")
    return lines


def write_sequence_plan(plan: dict[str, Any], output: str | Path) -> Path:
    """写出 sequence_plan.json + 同名/同目录 .md。output 可为目录或 .json 文件路径。"""
    target = Path(output)
    if target.suffix.lower() == ".json":
        json_path = target
        md_path = target.with_suffix(".md")
    else:
        json_path = target / "sequence_plan.json"
        md_path = target / "sequence_plan.md"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    sequences = plan.get("sequences") if isinstance(plan.get("sequences"), list) else [plan]
    lines = ["# 序列执行计划", "", f"- 套件: `{plan.get('suite_id', '')}`", ""]
    for sequence in sequences:
        if isinstance(sequence, dict):
            lines.extend(_sequence_table_lines(sequence))
    for error in plan.get("errors") or plan.get("sequence_errors") or []:
        lines.append(f"- 校验错误: {error}")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path


# ── D2 变量传递 ───────────────────────────────────────────────────────────────


def resolve_inputs(inputs: dict[str, Any] | None,
                   outputs_by_step: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """把 `${seq.<step_id>.<output>}` 替换为前序步骤输出；取不到则保持原样并列入 missing。"""
    resolved: dict[str, Any] = {}
    missing: list[str] = []
    for key, value in (inputs or {}).items():
        if not isinstance(value, str) or "${" not in value:
            resolved[key] = value
            continue
        current = value

        def _replace(match: re.Match) -> str:
            ref, output = match.group(1), match.group(2)
            outputs = outputs_by_step.get(ref)
            if isinstance(outputs, dict) and output in outputs:
                candidate = outputs[output]
                if candidate is not None and candidate != "":
                    return str(candidate)
            missing.append(
                f"input {key}: 变量 ${{seq.{ref}.{output}}} 取不到：前序步骤 {ref} 未提供输出 {output}")
            return match.group(0)

        current = _VAR.sub(_replace, current)
        resolved[key] = current
    return resolved, missing


# ── D4 判定 ───────────────────────────────────────────────────────────────────


def _normalize_verdict(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text in _STEP_PASS:
        return "PASS"
    if text in _STEP_FAIL:
        return text if text in _STEP_FAIL - {"FAIL"} else "FAIL"
    if text in {"BLOCKED", "INCONCLUSIVE", "SKIPPED", "NOT_RUN"}:
        return text
    return "INCONCLUSIVE" if text else "INCONCLUSIVE"


def _cleanup_dirty(cleanup: dict[str, Any]) -> bool:
    status = str(cleanup.get("status") or "").strip().upper()
    residue = _residue_number(cleanup.get("residue"))
    return status in {"FAILED", "ERROR"} or (residue is not None and residue > 0)


def _aggregate_step_cleanups(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """没有 sequence_cleanup 回调时，把步骤级 cleanup 汇总成序列级结论。"""
    entries = [
        (str(row.get("step_id") or ""), row.get("cleanup"))
        for row in steps if isinstance(row.get("cleanup"), dict)
    ]
    if not entries:
        return {"scope": "sequence", "status": "NOT_REQUIRED", "residue": 0,
                "message": "未声明清理"}
    dirty: list[str] = []
    unverified: list[str] = []
    residues: list[float] = []
    total = 0.0
    for step_id, cleanup in entries:
        status = str(cleanup.get("status") or "").strip().upper()
        residue = _residue_number(cleanup.get("residue"))
        if _cleanup_dirty(cleanup):
            dirty.append(f"{step_id}(残留 {cleanup.get('residue')})")
        elif status == "PASSED" and residue == 0.0:
            total += 0.0
        else:
            unverified.append(step_id)
        if residue is not None:
            residues.append(residue)
    if dirty:
        return {"scope": "sequence", "status": "FAILED", "residue": sum(residues) if residues else None,
                "message": "步骤清理存在残留: " + "、".join(dirty)}
    if unverified:
        return {"scope": "sequence", "status": "NEEDS_CONFIG", "residue": None,
                "message": "步骤清理无法核实: " + "、".join(unverified)}
    return {"scope": "sequence", "status": "PASSED", "residue": total, "message": "步骤清理均 PASSED 且残留 0"}


def evaluate_sequence_verdict(steps: list[dict[str, Any]] | None,
                              cleanup: dict[str, Any] | None = None, *,
                              cleanup_scope: str | None = None) -> dict[str, Any]:
    """汇总序列判定：任一步 FAIL → FAIL；有 BLOCKED/INCONCLUSIVE/SKIPPED → INCONCLUSIVE；
    清理 FAILED 或残留 > 0 → FAIL；清理未 PASSED/无法核实 → INCONCLUSIVE。"""
    rows = [row for row in (steps or []) if isinstance(row, dict)]
    if not rows:
        return {"verdict": "INCONCLUSIVE", "reasons": ["序列没有任何步骤"],
                "metrics": {"steps": 0}}
    scope = cleanup_scope
    if not scope and isinstance(cleanup, dict):
        scope = cleanup.get("scope")
    scope = str(scope or DEFAULT_CLEANUP_SCOPE)
    fail_reasons: list[str] = []
    inconclusive_reasons: list[str] = []
    verdicts: dict[str, int] = {}

    for row in rows:
        label = str(row.get("step_id") or row.get("case_key") or "")
        raw = str(row.get("verdict") or "")
        normalized = _normalize_verdict(raw)
        verdicts[normalized] = verdicts.get(normalized, 0) + 1
        reason = str(row.get("reason") or "")
        if raw.strip().upper() in {"PASS", "PASSED"}:
            # 规范化后若不是 PASS（例如未来新增状态），按非 PASS 处理
            pass
        if normalized == "PASS":
            continue
        if normalized in _STEP_FAIL:
            detail = f" ({reason})" if reason else ""
            fail_reasons.append(f"步骤 {label} 失败{detail}")
        elif normalized == "SKIPPED":
            detail = f": {reason}" if reason else ""
            inconclusive_reasons.append(f"步骤 {label} 被跳过(SKIPPED){detail}")
        else:
            detail = f" ({reason})" if reason else ""
            inconclusive_reasons.append(f"步骤 {label} 未通过或未执行({normalized}){detail}")

    if scope == "case":
        for row in rows:
            label = str(row.get("step_id") or row.get("case_key") or "")
            entry = row.get("cleanup")
            if not isinstance(entry, dict):
                continue
            status = str(entry.get("status") or "").strip().upper()
            residue = entry.get("residue")
            if _cleanup_dirty(entry):
                fail_reasons.append(f"步骤 {label} 清理后仍有残留: {residue}")
            elif status == "PASSED" and _residue_number(residue) == 0.0:
                continue
            elif status == "NOT_REQUIRED":
                continue
            else:
                inconclusive_reasons.append(
                    f"步骤 {label} 缺少可核实的清理证据(需清理 PASSED 且残留=0): {status or 'missing'}")
        cleanup_dict = cleanup if isinstance(cleanup, dict) else {}
    else:
        cleanup_dict = cleanup if isinstance(cleanup, dict) else {}
        if not cleanup_dict:
            cleanup_dict = _aggregate_step_cleanups(rows)
        status = str(cleanup_dict.get("status") or "").strip().upper()
        residue = cleanup_dict.get("residue")
        residue_num = _residue_number(residue)
        if status == "FAILED" or status == "ERROR" or (residue_num is not None and residue_num > 0):
            message = str(cleanup_dict.get("message") or "")
            detail = f"（{message}）" if message else ""
            fail_reasons.append(f"序列清理未通过或仍有残留(residue={residue}){detail}")
        elif status == "PASSED" and residue_num == 0.0:
            pass
        elif status == "NOT_REQUIRED" and (residue_num in (0.0, None)):
            pass
        else:
            message = str(cleanup_dict.get("message") or "")
            detail = f"（{message}）" if message else ""
            inconclusive_reasons.append(
                f"序列清理缺少可核实证据(需清理 PASSED 且残留=0): {status or 'missing'}{detail}")

    metrics = {
        "steps": len(rows),
        "verdicts": verdicts,
        "cleanup_status": str(
            (cleanup if isinstance(cleanup, dict) else cleanup_dict).get("status") or ""),
        "residue": (cleanup if isinstance(cleanup, dict) else cleanup_dict).get("residue"),
        "cleanup_scope": scope,
    }
    if fail_reasons:
        return {"verdict": "FAIL", "reasons": fail_reasons + inconclusive_reasons, "metrics": metrics}
    if inconclusive_reasons:
        return {"verdict": "INCONCLUSIVE", "reasons": inconclusive_reasons, "metrics": metrics}
    return {"verdict": "PASS", "reasons": [], "metrics": metrics}


# ── D3 执行 ───────────────────────────────────────────────────────────────────


def _normalize_cleanup(raw: Any, scope: str) -> dict[str, Any]:
    if isinstance(raw, dict):
        result = dict(raw)
        result.setdefault("scope", scope)
        result["status"] = str(result.get("status") or "").strip().upper()
        if "residue" in result and result["residue"] is None:
            result["residue"] = None
        return result
    if raw is None:
        return {"scope": scope, "status": "NOT_REQUIRED", "residue": 0}
    return {"scope": scope, "status": "FAILED", "residue": None,
            "message": f"unsupported cleanup result: {type(raw).__name__}"}


def _step_files(step_dir: Path) -> list[str]:
    if not step_dir.is_dir():
        return []
    files = sorted(path.name for path in step_dir.rglob("*") if path.is_file())
    return files


def execute_sequence(sequence: dict[str, Any], *, step_executor: Callable[..., dict[str, Any]],
                     evidence_root: str | Path, sequence_cleanup: Callable[..., dict[str, Any]] | None = None,
                     outputs_seed: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """按声明顺序执行一条序列；不重排、不跳过证据目录，失败按 fail_policy 处理。"""
    root = Path(evidence_root)
    sid = _sequence_id(sequence)
    policy = _fail_policy(sequence) if _fail_policy(sequence) in FAIL_POLICIES else DEFAULT_FAIL_POLICY
    scope = _cleanup_scope(sequence) if _cleanup_scope(sequence) in CLEANUP_SCOPES else DEFAULT_CLEANUP_SCOPE
    steps_cfg = [step for step in (sequence.get("steps") or []) if isinstance(step, dict)]
    seq_root = root / "sequences" / sid
    seq_root.mkdir(parents=True, exist_ok=True)

    outputs_by_step: dict[str, dict[str, Any]] = {
        str(key): dict(value) for key, value in (outputs_seed or {}).items() if isinstance(value, dict)
    }
    rows: list[dict[str, Any]] = []
    stopped = False
    stop_reason = ""

    for index, step in enumerate(steps_cfg):
        step_id = sequence_step_id(step, index)
        case_key = str(step.get("case_key") or "").strip()
        rel_dir = f"sequences/{sid}/steps/{index:02d}-{step_id}"
        step_dir = root / rel_dir
        step_dir.mkdir(parents=True, exist_ok=True)
        raw_inputs = step.get("inputs") if isinstance(step.get("inputs"), dict) else {}
        resolved, missing = resolve_inputs(raw_inputs, outputs_by_step)
        depends_on = []
        for ref, _ in _step_references(raw_inputs):
            if ref not in depends_on:
                depends_on.append(ref)
        row: dict[str, Any] = {
            "index": index,
            "step_id": step_id,
            "case_key": case_key,
            "inputs": resolved,
            "depends_on": depends_on,
            "verdict": "",
            "reason": "",
            "outputs": {},
            "cleanup": None,
            "evidence_dir": rel_dir,
            "evidence": [],
        }

        if stopped:
            row["verdict"] = _STEP_SKIPPED
            row["reason"] = f"SKIPPED: 前序步骤失败后按 fail_policy={policy} 跳过（{stop_reason}）"
        elif missing:
            row["verdict"] = "BLOCKED"
            row["reason"] = "变量取不到: " + "; ".join(missing)
        else:
            try:
                result = step_executor(step, dict(resolved), step_dir, outputs_by_step)
            except Exception as exc:  # noqa: BLE001
                result = {"verdict": "FAIL", "reason": f"executor exception: {exc}"}
            if not isinstance(result, dict):
                result = {"verdict": "FAIL", "reason": "executor returned non-dict result"}
            verdict = _normalize_verdict(result.get("verdict") or result.get("status"))
            row["verdict"] = verdict
            row["reason"] = str(result.get("reason") or result.get("error") or "")
            if isinstance(result.get("outputs"), dict):
                row["outputs"] = dict(result["outputs"])
            elif isinstance(result.get("context"), dict):
                row["outputs"] = dict(result["context"])
            if isinstance(result.get("cleanup"), dict):
                row["cleanup"] = dict(result["cleanup"])
            if verdict == "PASS":
                outputs_by_step[step_id] = dict(row["outputs"])

        if policy == "stop" and not stopped and row["verdict"] != "PASS":
            stopped = True
            stop_reason = f"步骤 {step_id} {row['verdict']}"
        elif (policy == "stop" and not stopped and scope == "case"
              and isinstance(row.get("cleanup"), dict) and _cleanup_dirty(row["cleanup"])):
            stopped = True
            stop_reason = f"步骤 {step_id} 清理残留"

        step_payload = {
            "sequence_id": sid, "index": index, "step_id": step_id, "case_key": case_key,
            "inputs": resolved, "depends_on": depends_on, "verdict": row["verdict"],
            "reason": row["reason"], "outputs": row["outputs"], "cleanup": row["cleanup"],
            "evidence_dir": rel_dir,
        }
        (step_dir / "step.json").write_text(
            json.dumps(step_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        row["evidence"] = _step_files(step_dir)
        rows.append(row)

    resume_reason = ""
    if sequence_cleanup is not None and scope == "sequence":
        try:
            raw_cleanup = sequence_cleanup(sequence, rows, seq_root)
        except Exception as exc:  # noqa: BLE001
            raw_cleanup = {"scope": "sequence", "status": "FAILED", "residue": None,
                           "message": f"序列清理异常: {exc}"}
        cleanup = _normalize_cleanup(raw_cleanup, "sequence")
    elif scope == "case":
        cleanup = _aggregate_case_scope_cleanup(rows)
    else:
        cleanup = _aggregate_step_cleanups(rows)

    evaluated = evaluate_sequence_verdict(rows, cleanup, cleanup_scope=scope)
    result = {
        "sequence_id": sid,
        "goal": str(sequence.get("goal") or ""),
        "fail_policy": policy,
        "cleanup_scope": scope,
        "steps": rows,
        "cleanup": cleanup,
        "verdict": evaluated["verdict"],
        "reasons": evaluated["reasons"],
        "metrics": evaluated["metrics"],
    }
    write_sequence_plan(result, seq_root / "sequence_plan.json")
    (seq_root / "sequence_report.md").write_text(render_sequence_report(result), encoding="utf-8")
    return result


def _aggregate_case_scope_cleanup(rows: list[dict[str, Any]]) -> dict[str, Any]:
    entries = [row for row in rows if isinstance(row.get("cleanup"), dict)]
    if not entries:
        return {"scope": "case", "status": "NOT_REQUIRED", "residue": 0, "steps": []}
    dirty = [row for row in entries if _cleanup_dirty(row["cleanup"])]
    verified = [
        row for row in entries
        if str(row["cleanup"].get("status") or "").strip().upper() == "PASSED"
        and _residue_number(row["cleanup"].get("residue")) == 0.0
    ]
    not_required = [
        row for row in entries
        if str(row["cleanup"].get("status") or "").strip().upper() == "NOT_REQUIRED"
    ]
    detail = [{"step_id": row.get("step_id"), "status": row["cleanup"].get("status"),
               "residue": row["cleanup"].get("residue")} for row in entries]
    if dirty:
        return {"scope": "case", "status": "FAILED",
                "residue": sum(_residue_number(row["cleanup"].get("residue")) or 0.0 for row in dirty),
                "steps": detail,
                "message": "存在步骤清理残留: " + "、".join(
                    f"{row.get('step_id')}(残留 {row['cleanup'].get('residue')})" for row in dirty)}
    if len(verified) + len(not_required) == len(entries):
        return {"scope": "case", "status": "PASSED", "residue": 0, "steps": detail}
    return {"scope": "case", "status": "NEEDS_CONFIG", "residue": None, "steps": detail,
            "message": "存在无法核实的步骤清理"}


def render_sequence_report(result: dict[str, Any]) -> str:
    """输出汇总表：步 → verdict → 证据目录。"""
    lines = [
        f"# 序列执行报告: {result.get('sequence_id', '')}", "",
        f"- 目标: {result.get('goal', '')}",
        f"- 最终判定: **{result.get('verdict', '')}**",
        f"- fail_policy: `{result.get('fail_policy', '')}`",
        f"- cleanup_scope: `{result.get('cleanup_scope', '')}`", "",
        "|#|步(step_id)|case_key|verdict|证据目录|",
        "|---|---|---|---|---|",
    ]
    for row in result.get("steps") or []:
        lines.append(
            f"|{row.get('index', '')}|{row.get('step_id', '')}|{row.get('case_key', '')}|"
            f"{row.get('verdict', '')}|{row.get('evidence_dir', '')}|"
        )
    cleanup = result.get("cleanup") if isinstance(result.get("cleanup"), dict) else {}
    lines.append("")
    lines.append(
        f"- 清理: status=`{cleanup.get('status', '')}` residue=`{cleanup.get('residue')}`"
        + (f" ({cleanup.get('message')})" if cleanup.get("message") else "")
    )
    for reason in result.get("reasons") or []:
        lines.append(f"- 原因: {reason}")
    lines.append("")
    return "\n".join(lines)


# ── 执行器适配：复用 local_case_runner ─────────────────────────────────────────


def make_case_step_executor(cases_by_key: dict[str, dict[str, Any]], capability_pack: Any) -> Callable[..., dict[str, Any]]:
    """把序列步骤适配成 v2 用例执行：把已解析的 inputs 合并进 action.inputs 后跑 run_case。"""
    from core import local_case_runner

    def _execute(step: dict[str, Any], inputs: dict[str, Any], evidence_dir: str | Path,
                 prior_outputs: dict[str, dict[str, Any]]) -> dict[str, Any]:
        case_key = str(step.get("case_key") or "").strip()
        case = cases_by_key.get(case_key)
        target_dir = Path(evidence_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        if not isinstance(case, dict):
            payload = {"case_key": case_key, "verdict": "BLOCKED",
                       "reason": f"unknown case_key: {case_key}"}
            (target_dir / "case_result.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"verdict": "BLOCKED", "reason": payload["reason"], "outputs": {}}

        prepared = copy.deepcopy(case)
        action = prepared.get("action") if isinstance(prepared.get("action"), dict) else {}
        existing_inputs = action.get("inputs") if isinstance(action.get("inputs"), dict) else {}
        action["inputs"] = {**existing_inputs, **(inputs or {})}
        prepared["action"] = action
        flat_context: dict[str, Any] = {}
        for outputs in (prior_outputs or {}).values():
            if isinstance(outputs, dict):
                flat_context.update(outputs)
        result = local_case_runner.run_case(prepared, capability_pack, context=flat_context)
        serializable = json.loads(json.dumps(result, ensure_ascii=False, default=str))
        (target_dir / "case_result.json").write_text(
            json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")
        verdict = str(result.get("verdict") or "")
        outputs = result.get("context") if isinstance(result.get("context"), dict) else {}
        reason = ""
        if verdict != "PASS":
            oracle_results = (result.get("oracle_results")
                              if isinstance(result.get("oracle_results"), dict) else {})
            failed_ids = [str(item) for item in (oracle_results.get("failed") or [])]
            errors = [str(item) for item in (result.get("errors") or [])]
            parts = []
            if failed_ids:
                parts.append("oracle failed: " + ", ".join(failed_ids))
            parts.extend(errors)
            reason = "; ".join(parts) or verdict
        response = {"verdict": verdict, "outputs": dict(outputs), "reason": reason}
        if isinstance(result.get("cleanup"), dict):
            response["cleanup"] = result["cleanup"]
        return response

    return _execute
