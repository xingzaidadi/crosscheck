"""试点验收（pilot）评估：方案 v1.6 §4.7 选项 A 的诚实口径。

与严格 external_pass 门禁（core.external_acceptance.assess）分开：
  * pilot 门禁：3 个试点系统（模块）、每系统 run_report 申报
    verification_level ∈ {pilot, external_pass}、total >= 20、soak_runs >= 5、
    inconclusive 比例 <= 0、failed = blocked = 0、verified_layers 覆盖 ui/api/db、
    run_report_sha256 与报告文件一致；
  * pilot 通过只返回 verification_level="pilot"，绝不冒充 external_pass；
  * 同时列出同一 manifest 走严格 external 门禁（注入 release-policy 的
    external 段）还差的项 strict_external_gaps，供外部验收补缺口跟踪。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from core.external_acceptance import assess
from core.release_policy import external_policy, load_release_policy

PILOT_LEVEL = "pilot"
PILOT_MIN_SYSTEMS = 3
PILOT_MIN_CASES_PER_SYSTEM = 20
PILOT_MAX_INCONCLUSIVE_RATE = 0.0
PILOT_MIN_SOAK_RUNS = 5
PILOT_REQUIRED_LAYERS = ("ui", "api", "db")
PILOT_REPORT_LEVELS = ("pilot", "external_pass")
PILOT_REQUIRED_FIELDS = ("id", "business_domain", "base_url", "auth_mode", "run_report")


def _policy_block() -> dict:
    return {
        "policy_required": True,
        "minimum_systems": PILOT_MIN_SYSTEMS,
        "minimum_cases_per_system": PILOT_MIN_CASES_PER_SYSTEM,
        "maximum_inconclusive_rate": PILOT_MAX_INCONCLUSIVE_RATE,
        "minimum_soak_runs": PILOT_MIN_SOAK_RUNS,
    }


def _empty_result(errors: list[str], systems: int) -> dict:
    return {
        "passed": False,
        "verification_level": "external_ready",
        "errors": errors,
        "systems": systems,
        "report_levels": [],
        "policy": _policy_block(),
        "strict_external_gaps": [],
    }


def _check_report(prefix: str, system: dict, manifest_dir: Path, errors: list[str], levels: list[str]) -> None:
    report_path = (manifest_dir / str(system.get("run_report", ""))).resolve()
    try:
        report_path.relative_to(manifest_dir.resolve())
    except ValueError:
        errors.append(f"{prefix}.run_report escapes evidence directory")
        return
    if not report_path.is_file():
        errors.append(f"{prefix}.run_report does not exist")
        return
    report = json.loads(report_path.read_text(encoding="utf-8"))
    level = str(report.get("verification_level") or "external_ready")
    levels.append(level)
    if level not in PILOT_REPORT_LEVELS:
        errors.append(f"{prefix}.run_report must declare verification_level=pilot")
    if report.get("failed", 0) or report.get("blocked", 0) or report.get("total", 0) < 1:
        errors.append(f"{prefix}.run_report is not a conclusive passing run")
    total = int(report.get("total") or 0)
    pass_value = report.get("pass")
    passed_value = report.get("passed")
    partial_pass = pass_value is not None and pass_value != total
    numeric_passed = isinstance(passed_value, int) and not isinstance(passed_value, bool)
    if passed_value is False or partial_pass or (numeric_passed and passed_value != total):
        errors.append(f"{prefix}.run_report does not prove all cases passed")
    inconclusive = int(report.get("inconclusive") or 0)
    if total < PILOT_MIN_CASES_PER_SYSTEM:
        errors.append(f"{prefix}.run_report requires at least {PILOT_MIN_CASES_PER_SYSTEM} cases")
    if total and inconclusive / total > PILOT_MAX_INCONCLUSIVE_RATE:
        errors.append(f"{prefix}.run_report inconclusive rate exceeds {PILOT_MAX_INCONCLUSIVE_RATE}")
    if int(report.get("soak_runs") or 0) < PILOT_MIN_SOAK_RUNS:
        errors.append(f"{prefix}.run_report requires at least {PILOT_MIN_SOAK_RUNS} soak runs")
    declared_hash = system.get("run_report_sha256")
    actual_hash = hashlib.sha256(report_path.read_bytes()).hexdigest()
    if not declared_hash:
        errors.append(f"{prefix}.run_report_sha256 is required")
    elif str(declared_hash) != actual_hash:
        errors.append(f"{prefix}.run_report_sha256 mismatch")
    if not set(PILOT_REQUIRED_LAYERS).issubset(set(system.get("verified_layers") or [])):
        errors.append(f"{prefix}.verified_layers must include ui/api/db")


def strict_external_gaps(manifest_path: Path) -> list[str]:
    """同一 manifest 走严格 external 门禁（注入 release-policy external 段）会报的错。"""
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    injected = dict(data)
    injected["policy"] = external_policy(load_release_policy())
    suffix = manifest_path.suffix or ".yaml"
    temp = manifest_path.with_name(f".{manifest_path.stem}.pilot-strict.tmp{suffix}")
    temp.write_text(yaml.safe_dump(injected, allow_unicode=True), encoding="utf-8")
    try:
        return list(assess(temp).get("errors") or [])
    finally:
        temp.unlink(missing_ok=True)


def assess_pilot(manifest_path: Path) -> dict:
    manifest_path = Path(manifest_path)
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    systems = data.get("systems") or []
    if len(systems) < PILOT_MIN_SYSTEMS:
        return _empty_result([f"at least {PILOT_MIN_SYSTEMS} pilot systems are required"], len(systems))
    errors: list[str] = []
    levels: list[str] = []
    for index, system in enumerate(systems, 1):
        prefix = f"systems[{index}]"
        for field in PILOT_REQUIRED_FIELDS:
            if not system.get(field):
                errors.append(f"{prefix}.{field} is required")
        _check_report(prefix, system, manifest_path.parent, errors, levels)
    passed = not errors
    return {
        "passed": passed,
        "verification_level": PILOT_LEVEL if passed else "external_ready",
        "errors": errors,
        "systems": len(systems),
        "report_levels": levels,
        "policy": _policy_block(),
        "strict_external_gaps": strict_external_gaps(manifest_path),
    }
