"""Release-gate MVP: aggregate existing building blocks into one release verdict.

Deliberately *reuses* the existing primitives instead of inventing a second hashing
or verification-stamp system:

- ``core.quality_gate.build_quality_gate`` — invoked with explicit ``mode="observe"``
  and thresholds projected from ``release-policy.yaml`` (``scope="release"``).
- ``core.manifest.freeze_manifest / verify_manifest / canonical_hash`` — for the
  release-evidence manifest (hash + required cases).
- ``core.review_gate.build_review_gate`` — diff-triggered checklist from the base branch.
- ``scripts.external_acceptance.assess`` — external-system acceptance evidence, with
  the policy injected from ``release-policy.yaml`` (the manifest cannot weaken it).
- ``core.quality_gate._verification_stamp`` — the same stamp shape used by the gate.

The policy is read from the **base branch** (``git show <base-ref>:release-policy.yaml``)
so the branch under test cannot edit the rules that judge it. When the base branch
has no policy, the tool-repository default is used as an untrusted fallback: it is
flagged (``evidence_integrity`` blocker ``policy_untrusted``), so in ``observe`` it
only records ``would_block`` and in ``enforce`` it blocks. Policy that is missing,
unreadable or invalid always fails closed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from core.external_acceptance import assess as assess_external
from core.manifest import canonical_hash, freeze_manifest, verify_manifest
from core.observability import observe_swallowed
from core.quality_gate import _verification_stamp, build_quality_gate
from core.release_policy import (
    MATURITY_LEVELS,
    POLICY_FILENAME,
    default_policy_path,
    external_policy,
    hard_block_dimensions,
    load_release_policy,
    partial_pass_allowed,
    quality_gate_thresholds,
    validate_release_policy,
)
from core.release_waiver import WAIVER_FILENAME, evaluate_waivers
from core.review_gate import build_review_gate
from core.review_rules import read_base_review

MANIFEST_FILENAME = "release-evidence.yaml"
EXTERNAL_FILENAME = "external-acceptance.yaml"

EXIT_OK = 0
EXIT_BLOCKED = 2

# 规划 §3：6 硬维度硬拦截 / 另 6 个 conditional 维度先有条件通过。
HARD_DIMENSIONS = ("traceability", "functional", "cross_layer", "stability", "external",
                   "evidence_integrity")
CONDITIONAL_DIMENSIONS = ("business_oracle_signoff", "non_functional", "release_engineering",
                          "defect_acceptance", "compatibility_resilience_migration", "uat")

# quality_gate blocker type -> release-gate 硬维度
QUALITY_GATE_DIMENSION = {
    "maturity_score": "functional",
    "maturity_level": "functional",
    "preparation_coverage": "functional",
    "oracle_coverage": "functional",
    "partial_pass_not_allowed": "functional",
    "capability_pack_invalid": "cross_layer",
    "capability_coverage": "cross_layer",
    "degraded_assets": "cross_layer",
    "unhealthy_assets": "cross_layer",
    "inconclusive_rate": "stability",
    "run_evidence_missing": "stability",
    "open_handoffs": "stability",
}

CONDITIONAL_PASS_STATUSES = {"pass", "passed", "signed", "approved"}


# ── policy 解析（基线分支权威，被测分支改不到） ────────────────────


def resolve_release_policy(repo: str | Path = ".", base_ref: str = "main",
                           policy_path: str | Path | None = None) -> dict[str, Any]:
    """Locate and validate the release policy.

    Priority: explicit ``policy_path`` -> base branch ``<base_ref>:release-policy.yaml``
    -> tool-repository default (``trusted=False``). Returns
    ``{"policy", "source", "trusted", "errors", "warnings"}``.
    """
    if policy_path is not None:
        target = Path(policy_path)
        return _load_policy_file(target, source=f"file:{target}", trusted=True)
    base = read_base_review(repo, base_ref=base_ref, path=POLICY_FILENAME)
    if base["source"] == "bad_ref":
        return {
            "policy": None,
            "source": f"bad_ref:{base_ref}",
            "trusted": False,
            "errors": [f"基线 ref '{base_ref}' 不存在，无法读取 {POLICY_FILENAME}"],
            "warnings": [],
        }
    if base["source"] == "base":
        return _parse_policy_text(base["text"], source=f"base:{base_ref}", trusted=True)
    fallback = default_policy_path()
    warning = (f"基线分支 {base_ref} 没有 {POLICY_FILENAME}（git source={base['source']}），"
               f"回退到工具仓库默认策略 {fallback}（不可信，不能作为 enforce 放行依据）")
    result = _load_policy_file(fallback, source=f"worktree:{fallback}", trusted=False)
    result["warnings"] = [warning] + result["warnings"]
    return result


def _load_policy_file(target: Path, *, source: str, trusted: bool) -> dict[str, Any]:
    try:
        data = load_release_policy(target)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return {"policy": None, "source": source, "trusted": False,
                "errors": [f"{target} 不可读或非法: {exc}"], "warnings": []}
    return _validate_policy_data(data, source=source, trusted=trusted)


def _parse_policy_text(text: str, *, source: str, trusted: bool) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        return {"policy": None, "source": source, "trusted": False,
                "errors": [f"{source} 不可解析: {exc}"], "warnings": []}
    if not isinstance(data, dict):
        return {"policy": None, "source": source, "trusted": False,
                "errors": [f"{source} 必须是 mapping"], "warnings": []}
    return _validate_policy_data(data, source=source, trusted=trusted)


def _validate_policy_data(data: dict[str, Any], *, source: str, trusted: bool) -> dict[str, Any]:
    errors = list(validate_release_policy(data))
    thresholds = data.get("thresholds") if isinstance(data.get("thresholds"), dict) else {}
    maturity = str(thresholds.get("min_maturity", "M3"))
    if maturity not in MATURITY_LEVELS:
        errors.append(f"thresholds.min_maturity must be one of {list(MATURITY_LEVELS)}")
    return {"policy": data, "source": source, "trusted": bool(trusted and not errors),
            "errors": errors, "warnings": []}


# ── 组件适配 ────────────────────────────────────────────────────


def _suite_id_from_disk(suite_path: Path) -> str:
    try:
        data = yaml.safe_load((suite_path / "suite.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    return str(data.get("suite_id") or "") if isinstance(data, dict) else ""


def _inspect_manifest(path: Path) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Verify (or freeze in memory) the release-evidence manifest.

    Returns ``(component, raw_mapping_when_valid)``. The file on disk is never rewritten:
    an unfrozen manifest gets its ``manifest_hash`` computed in memory only.
    """
    component: dict[str, Any] = {
        "path": str(path), "present": path.is_file(), "frozen": False,
        "manifest_hash": None, "file_hash": None, "errors": [],
        "feature_id": "", "required_cases": 0,
    }
    if not component["present"]:
        component["errors"].append("release-evidence manifest 不存在")
        return component, None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        component["errors"].append(f"release-evidence manifest 不可读: {exc}")
        return component, None
    if not isinstance(raw, dict):
        component["errors"].append("release-evidence manifest 必须是 mapping")
        return component, None
    component["file_hash"] = canonical_hash(raw)
    candidate = raw
    if "manifest_hash" not in raw:
        candidate = freeze_manifest(raw)
        component["frozen"] = True
    errors = verify_manifest(candidate)
    component["errors"] = list(errors)
    if errors:
        return component, None
    component["manifest_hash"] = candidate["manifest_hash"]
    component["feature_id"] = str(candidate.get("feature_id") or "")
    component["required_cases"] = len(candidate.get("required_cases") or [])
    return component, raw


def _assess_external(path: Path, policy: dict[str, Any]) -> dict[str, Any]:
    """Run external acceptance with the release policy injected (manifest cannot weaken it)."""
    component: dict[str, Any] = {
        "path": str(path), "present": path.is_file(), "passed": False,
        "verification_level": "external_ready", "errors": [], "systems": 0,
        "report_levels": [], "policy": None, "manifest_hash": None,
    }
    if not component["present"]:
        component["errors"] = ["external-acceptance manifest 不存在"]
        return component
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        component["errors"] = [f"external-acceptance manifest 不可读: {exc}"]
        return component
    if not isinstance(payload, dict):
        component["errors"] = ["external-acceptance manifest 必须是 mapping"]
        return component
    component["manifest_hash"] = canonical_hash(payload)
    injected = dict(payload)
    injected["policy"] = external_policy(policy)
    temp = path.with_name(f".{path.stem}.release-gate.tmp{path.suffix or '.yaml'}")
    try:
        temp.write_text(yaml.safe_dump(injected, allow_unicode=True), encoding="utf-8")
        try:
            result = assess_external(temp)
        finally:
            temp.unlink(missing_ok=True)
    except (OSError, yaml.YAMLError) as exc:
        component["errors"] = [f"external acceptance 校验失败: {exc}"]
        return component
    component.update({
        "passed": bool(result.get("passed")),
        "verification_level": result.get("verification_level"),
        "errors": list(result.get("errors") or []),
        "systems": int(result.get("systems") or 0),
        "report_levels": list(result.get("report_levels") or []),
        "policy": result.get("policy"),
    })
    return component


def _partial_pass_count(suite_path: Path, run_report: str | Path | None) -> int:
    paths: list[Path] = []
    explicit = Path(run_report).resolve() if run_report else None
    if explicit is not None:
        paths.append(explicit)
    for candidate in sorted((suite_path / "reports" / "runs").glob("*/summary.json")):
        if explicit is not None and candidate.resolve() == explicit:
            continue
        paths.append(candidate)
    total = 0
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            observe_swallowed("release_gate.partial_pass_count", exc, detail=str(path))
            continue
        if not isinstance(data, dict):
            continue
        count = data.get("partial")
        if isinstance(count, int) and count > 0:
            total += count
            continue
        cases = data.get("cases") or []
        if isinstance(cases, list):
            total += sum(1 for case in cases if isinstance(case, dict)
                         and str(case.get("verdict") or "").upper() == "PARTIAL")
    return total


def _conditional_declaration(raw: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    dimensions = raw.get("dimensions")
    if not isinstance(dimensions, dict):
        return None
    value = dimensions.get(name)
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    return {"status": value, "evidence": "declared"}


def _conditional_passed(declaration: dict[str, Any] | None) -> bool:
    if not isinstance(declaration, dict):
        return False
    status = str(declaration.get("status") or "").strip().lower()
    if status not in CONDITIONAL_PASS_STATUSES:
        return False
    return bool(declaration.get("evidence"))


# ── 组装 ────────────────────────────────────────────────────────


def build_release_gate(suite_dir: str | Path, workspace: str | Path, *,
                       repo: str | Path = ".", base_ref: str = "main",
                       policy_path: str | Path | None = None,
                       manifest_path: str | Path | None = None,
                       external_manifest: str | Path | None = None,
                       run_report: str | Path | None = None,
                       asset_report: str | Path | None = None,
                       reviewed_by: str = "",
                       waivers_path: str | Path | None = None,
                       current_version: str = "") -> dict[str, Any]:
    suite_path = Path(suite_dir)
    workspace_path = Path(workspace)
    resolved = resolve_release_policy(repo=repo, base_ref=base_ref, policy_path=policy_path)
    policy = resolved["policy"]
    if policy is None or resolved["errors"]:
        return _policy_failure_report(resolved, reviewed_by=reviewed_by, suite_path=suite_path)

    warnings = list(resolved["warnings"])
    trusted = bool(resolved["trusted"])
    gate_section = policy.get("gate") if isinstance(policy.get("gate"), dict) else {}
    mode = str(gate_section.get("mode") or "observe")
    hard_names = list(hard_block_dimensions(policy)) or list(HARD_DIMENSIONS)
    conditional_names = [str(name) for name in (gate_section.get("conditional_dimensions") or [])]

    # 1) quality_gate —— 显式 observe（规划 §5.1），阈值取 release 作用域
    gate_policy = quality_gate_thresholds(policy, scope="release")
    gate_component: dict[str, Any] | None = None
    gate_error = ""
    try:
        gate_component = build_quality_gate(
            suite_path, workspace_path,
            run_report=run_report, asset_report=asset_report,
            mode="observe", verified_via=["release-gate"], reviewed_by=reviewed_by,
            **gate_policy)
    except Exception as exc:  # noqa: BLE001 - 组件异常按 blocker 处理，不吞成通过
        gate_error = f"{type(exc).__name__}: {exc}"
        warnings.append(f"quality_gate 组件不可用: {gate_error}")
    suite_id = str((gate_component or {}).get("suite_id") or _suite_id_from_disk(suite_path))

    # 2) release-evidence manifest（traceability）
    manifest_file = Path(manifest_path) if manifest_path else suite_path / MANIFEST_FILENAME
    manifest_component, manifest_raw = _inspect_manifest(manifest_file)

    # 3) diff 触发审查清单（复用 review_gate 积木）
    review_component = build_review_gate(repo, base_ref=base_ref)
    for warning in review_component.get("warnings") or []:
        if warning not in warnings:
            warnings.append(warning)

    # 4) 外部验收证据（external）
    external_file = (Path(external_manifest) if external_manifest
                     else suite_path / EXTERNAL_FILENAME)
    external_component = _assess_external(external_file, policy)

    # 5) partial pass 计数（functional）
    partial_count = 0 if partial_pass_allowed(policy) else _partial_pass_count(
        suite_path, run_report)

    blockers_by_dim: dict[str, list[dict[str, Any]]] = {name: [] for name in hard_names}

    def add(name: str, blocker: dict[str, Any]) -> None:
        blockers_by_dim.setdefault(name, []).append(blocker)

    # quality_gate blockers -> 维度映射
    if gate_component is None:
        for name in ("functional", "cross_layer", "stability"):
            add(name, {"type": "quality_gate_unavailable", "detail": gate_error,
                       "action": "修复 suite/workspace 后重跑 release-gate"})
    else:
        for blocker in gate_component.get("blockers") or []:
            blocker_type = str(blocker.get("type"))
            dimension = QUALITY_GATE_DIMENSION.get(blocker_type, "functional")
            add(dimension, {"type": blocker_type,
                            "actual": blocker.get("actual"),
                            "required": blocker.get("required"),
                            "action": blocker.get("action") or ""})
    if partial_count and not partial_pass_allowed(policy):
        add("functional", {
            "type": "partial_pass_not_allowed", "actual": partial_count, "required": 0,
            "action": "发布默认不认 PARTIAL_PASS（partial_pass_allowed: false）；补齐证据改判通过/失败",
        })

    # manifest -> traceability
    if manifest_component["errors"]:
        blocker_type = "manifest_missing" if not manifest_component["present"] else "manifest_invalid"
        for error in manifest_component["errors"]:
            add("traceability", {
                "type": blocker_type, "detail": error,
                "action": "在 suite 目录提供 release-evidence.yaml（含 feature_id、required_cases、manifest_hash）",
            })

    # external -> external
    if not external_component["present"]:
        add("external", {
            "type": "external_manifest_missing", "detail": "external-acceptance manifest 不存在",
            "action": "提供 external-acceptance manifest（三个真实外部系统的验收证据）",
        })
    elif not external_component["passed"]:
        for error in external_component["errors"]:
            add("external", {
                "type": "external_acceptance", "detail": error,
                "action": "修复外部验收证据并通过 scripts/external_acceptance.py 校验",
            })

    # evidence_integrity：验证戳与哈希必须来自既有体系
    gate_stamp = (gate_component or {}).get("verification_stamp") or {}
    if not str(gate_stamp.get("content_hash") or "").startswith("sha256:"):
        add("evidence_integrity", {
            "type": "quality_gate_stamp_missing", "detail": gate_error or "quality_gate 无验证戳",
            "action": "确认 quality_gate 组件版本（需带 verification_stamp.content_hash）",
        })
    if not str(review_component.get("content_hash") or "").startswith("sha256:"):
        add("evidence_integrity", {
            "type": "review_gate_hash_missing", "detail": "review_gate 无 content_hash",
            "action": "确认 review_gate 组件版本",
        })
    if not trusted:
        add("evidence_integrity", {
            "type": "policy_untrusted", "detail": resolved["source"],
            "action": (f"把 {POLICY_FILENAME} 合入基线分支 {base_ref}（或显式 --policy）后再切 enforce；"
                       "回退策略不可作为放行依据"),
        })

    # 维度结果
    dimensions: dict[str, dict[str, Any]] = {}
    for name in hard_names:
        blockers = blockers_by_dim.get(name, [])
        if name not in HARD_DIMENSIONS:
            blockers = blockers + [{
                "type": "dimension_not_supported", "detail": name,
                "action": "策略声明了 release-gate 尚未支持的硬维度",
            }]
        dimensions[name] = {"kind": "hard", "status": "fail" if blockers else "pass",
                            "blockers": blockers}
    valid_manifest = manifest_raw if not manifest_component["errors"] else None
    for name in conditional_names:
        declaration = _conditional_declaration(valid_manifest, name)
        satisfied = _conditional_passed(declaration)
        dimensions[name] = {
            "kind": "conditional",
            "status": "pass" if satisfied else "pending",
            "blockers": [],
            "evidence": (declaration or {}).get("evidence"),
            "declaration": declaration,
        }

    hard_failed = [name for name in hard_names if dimensions[name]["status"] == "fail"]
    conditional_pending_before_waiver = [name for name in conditional_names
                                         if dimensions[name]["status"] != "pass"]

    # 6) waiver 自动生效（仅 conditional；不改写原始 status，只追加 waived 注解）
    waiver_file = Path(waivers_path) if waivers_path else suite_path / WAIVER_FILENAME
    waiver_eval = evaluate_waivers(
        policy, path=waiver_file, current_version=current_version,
        dimension_status={name: dimensions[name]["status"] for name in conditional_names})
    if waiver_eval["error"]:
        warnings.append(f"{WAIVER_FILENAME} 不可解析，waiver 不生效: {waiver_eval['error']}")
    waived_dimensions = list(waiver_eval["waived_dimensions"])
    for name, info in (waiver_eval.get("waived_by") or {}).items():
        if name in dimensions:
            dimensions[name]["waived"] = dict(info)
    conditional_pending = [name for name in conditional_pending_before_waiver
                           if name not in waived_dimensions]
    if hard_failed:
        verdict_before_waiver = "FAIL"
        verdict = "FAIL"
    elif conditional_pending_before_waiver:
        verdict_before_waiver = "CONDITIONAL_PASS"
        verdict = "CONDITIONAL_PASS" if conditional_pending else "PASS"
    else:
        verdict_before_waiver = "PASS"
        verdict = "PASS"

    blockers: list[dict[str, Any]] = []
    for name in hard_names:
        for item in dimensions[name]["blockers"]:
            blockers.append({"dimension": name, **item})
    enforced_block = bool(blockers) and mode == "enforce"
    would_block = list(blockers) if mode == "observe" else []
    passed = not enforced_block

    next_actions: list[str] = []
    for item in blockers:
        action = str(item.get("action") or "")
        if action and action not in next_actions:
            next_actions.append(action)
    for action in review_component.get("next_actions") or []:
        if action not in next_actions:
            next_actions.append(action)

    report: dict[str, Any] = {
        "schema_version": 1,
        "suite_id": suite_id,
        "mode": mode,
        "verdict": verdict,
        "verdict_before_waiver": verdict_before_waiver,
        "passed": passed,
        "enforced_block": enforced_block,
        "would_block": would_block,
        "blockers": blockers,
        "hard_failed": hard_failed,
        "conditional_pending": conditional_pending,
        "conditional_pending_before_waiver": conditional_pending_before_waiver,
        "waived_dimensions": waived_dimensions,
        "waivers": waiver_eval,
        "partial_pass_count": partial_count,
        "dimensions": dimensions,
        "warnings": warnings,
        "next_actions": next_actions,
        "policy": {
            "source": resolved["source"],
            "trusted": trusted,
            "mode": mode,
            "hard_block_dimensions": hard_names,
            "conditional_dimensions": conditional_names,
            "partial_pass_allowed": partial_pass_allowed(policy),
            "quality_gate_thresholds": gate_policy,
            "waiver": policy.get("waiver"),
            "owner_approval": policy.get("owner_approval"),
        },
        "components": {
            "quality_gate": gate_component,
            "manifest": manifest_component,
            "review_gate": review_component,
            "external_acceptance": external_component,
        },
    }
    return _seal(report, mode=mode, reviewed_by=reviewed_by, passed=passed)


def _policy_failure_report(resolved: dict[str, Any], *, reviewed_by: str,
                           suite_path: Path) -> dict[str, Any]:
    detail = "; ".join(str(item) for item in resolved["errors"]) or \
        f"{POLICY_FILENAME} 缺失或校验失败"
    blocker = {
        "dimension": "evidence_integrity",
        "type": "policy_invalid",
        "detail": detail,
        "action": (f"在基线分支或 --policy 提供通过 validate_release_policy 校验的 {POLICY_FILENAME}"
                   "（fail-closed：策略不可用时不放行）"),
    }
    report: dict[str, Any] = {
        "schema_version": 1,
        "suite_id": _suite_id_from_disk(suite_path),
        "mode": "enforce",
        "verdict": "FAIL",
        "verdict_before_waiver": "FAIL",
        "passed": False,
        "enforced_block": True,
        "would_block": [],
        "blockers": [blocker],
        "hard_failed": ["evidence_integrity"],
        "conditional_pending": [],
        "conditional_pending_before_waiver": [],
        "waived_dimensions": [],
        "waivers": {"present": False, "source": "", "error": "", "current_version": "",
                    "applied": [], "rejected": [], "unused": [],
                    "waived_dimensions": [], "waived_by": {}},
        "partial_pass_count": 0,
        "dimensions": {"evidence_integrity": {"kind": "hard", "status": "fail",
                                              "blockers": [blocker]}},
        "warnings": list(resolved["warnings"]),
        "next_actions": [blocker["action"]],
        "policy": {"source": resolved["source"], "trusted": False, "mode": "enforce",
                   "errors": list(resolved["errors"])},
        "components": {},
    }
    return _seal(report, mode="enforce", reviewed_by=reviewed_by, passed=False)


def _seal(report: dict[str, Any], *, mode: str, reviewed_by: str, passed: bool) -> dict[str, Any]:
    report["verification_stamp"] = _verification_stamp(mode, ["release-gate"], reviewed_by, passed)
    report.pop("content_hash", None)
    report["content_hash"] = "sha256:" + canonical_hash(report)
    return report


# ── 输出 ────────────────────────────────────────────────────────


def write_release_gate(report: dict[str, Any], output: str | Path) -> Path:
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return path


def render_markdown(report: dict[str, Any]) -> str:
    stamp = report.get("verification_stamp") or {}
    policy = report.get("policy") or {}
    lines = [
        "# 发布放行判定（release-gate）", "",
        f"- 套件：`{report.get('suite_id') or '-'}`",
        f"- 判定：**{report.get('verdict')}**（mode={report.get('mode')}；passed={report.get('passed')}）",
        f"- 政策来源：`{policy.get('source')}`（trusted={policy.get('trusted')}）",
        f"- 验证戳：verified_via={stamp.get('verified_via')} "
        f"reviewed_by={stamp.get('reviewed_by') or '-'} hash=`{stamp.get('content_hash')}`",
        f"- 报告哈希：`{report.get('content_hash')}`",
        "", "## 维度", "",
    ]
    for name, dim in (report.get("dimensions") or {}).items():
        lines.append(f"- [{dim.get('kind')}] **{name}**：{dim.get('status')}")
    lines.extend(["", "## 阻塞项（硬维度）", ""])
    if report.get("blockers"):
        for item in report["blockers"]:
            reason = item.get("action") or item.get("detail") or ""
            lines.append(f"- **{item.get('dimension')}/{item.get('type')}**：{reason}")
        if report.get("mode") == "observe":
            lines.append("- 注：当前 mode=observe，以上阻塞项仅记入 would_block，不阻断（退出码 0）。")
    else:
        lines.append("- 无")
    if report.get("conditional_pending"):
        lines.extend(["", "## 仍待签认证据的 conditional 维度", ""])
        lines.extend(f"- {name}" for name in report["conditional_pending"])
    waivers = report.get("waivers") if isinstance(report.get("waivers"), dict) else {}
    applied = waivers.get("applied") or []
    rejected = waivers.get("rejected") or []
    unused = waivers.get("unused") or []
    if applied or rejected or unused or waivers.get("error"):
        lines.extend(["", "## Waiver（仅 conditional 维度；不改写原始判定字段）", ""])
        if waivers.get("error"):
            lines.append(f"- waiver 文件不可用：{waivers.get('error')}")
        before = report.get("verdict_before_waiver")
        if before and before != report.get("verdict"):
            lines.append(f"- 判定变化：{before} → {report.get('verdict')}")
        for item in applied:
            dims = ", ".join(item.get("applied_dimensions") or [])
            lines.append(f"- 生效 **{item.get('waiver_id')}**（owner={item.get('owner')}，"
                         f"expires_version={item.get('expires_version')}）：{dims}；"
                         f"理由：{item.get('reason')}")
        for item in rejected:
            lines.append(f"- 被拒 **{item.get('waiver_id')}**："
                         f"{'; '.join(item.get('reasons') or [])}")
        for item in unused:
            lines.append(f"- 未使用 **{item.get('waiver_id')}**："
                         f"{'; '.join(item.get('reasons') or [])}")
    if report.get("warnings"):
        lines.extend(["", "## 告警", ""])
        lines.extend(f"- {warning}" for warning in report["warnings"])
    return "\n".join(lines) + "\n"
