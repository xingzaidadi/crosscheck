"""Release policy loader and validator (release-policy.yaml is the single source of truth).

The policy file lives on the baseline branch so the tested branch cannot edit it;
this module only reads and validates it and projects its thresholds onto the
existing quality-gate / external-acceptance building blocks.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

POLICY_FILENAME = "release-policy.yaml"

REQUIRED_SECTIONS = ("owner_approval", "gate", "thresholds", "skipped_mapping", "waiver",
                     "external", "scorecard")

TERMINAL_STATES = ("PASSED", "FAILED", "INCONCLUSIVE", "BLOCKED", "NEEDS_INPUT",
                   "AUTH_REQUIRED", "AUTH_UNCERTAIN", "ENV_ERROR")

REQUIRED_SIGNERS = ("test_architecture_owner", "release_manager")

MATURITY_LEVELS = ("M0", "M1", "M2", "M3", "M4")

# 与 evaluate_quality_gate 签名默认值保持一致的兜底阈值(发行包里没有 release-policy.yaml 时用)
FALLBACK_QUALITY_GATE_THRESHOLDS: dict[str, Any] = {
    "min_score": 75.0,
    "min_maturity": "M3",
    "min_preparation": 1.0,
    "min_oracle": 1.0,
    "max_inconclusive": 0.10,
    "max_degraded_assets": 0,
    "max_unhealthy_assets": 0,
    "max_open_handoffs": 0,
}


def default_policy_path() -> Path:
    return Path(__file__).resolve().parent.parent / POLICY_FILENAME


def load_release_policy(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else default_policy_path()
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{target} must contain a mapping")
    return data


def validate_release_policy(policy: dict[str, Any]) -> list[str]:
    """Return a list of schema/semantic errors; empty list means valid."""
    errors: list[str] = []
    if not isinstance(policy, dict):
        return ["release policy must be a mapping"]
    if policy.get("version") != 1:
        errors.append("version must be 1")
    for section in REQUIRED_SECTIONS:
        value = policy.get(section)
        if not isinstance(value, dict) or not value:
            errors.append(f"{section} section is required")
    approval = policy.get("owner_approval") if isinstance(policy.get("owner_approval"), dict) else {}
    if approval:
        if tuple(approval.get("required_signers") or ()) != REQUIRED_SIGNERS:
            errors.append("owner_approval.required_signers must be "
                          f"{list(REQUIRED_SIGNERS)}")
        if approval.get("ai_role") != "advisory_only":
            errors.append("owner_approval.ai_role must be advisory_only")
        if approval.get("policy_home") != "baseline-branch":
            errors.append("owner_approval.policy_home must be baseline-branch")
    gate = policy.get("gate") if isinstance(policy.get("gate"), dict) else {}
    if gate:
        if gate.get("mode") not in ("observe", "enforce"):
            errors.append("gate.mode must be observe or enforce")
        if not gate.get("hard_block_dimensions"):
            errors.append("gate.hard_block_dimensions must not be empty")
        if gate.get("partial_pass_allowed") is not False:
            errors.append("gate.partial_pass_allowed must be false for release gating")
    thresholds = policy.get("thresholds") if isinstance(policy.get("thresholds"), dict) else {}
    if thresholds:
        for key in ("strict_ratio_min", "every_expectation_needs_strict", "weak_assertions",
                    "inconclusive_max", "min_score", "min_maturity", "min_preparation",
                    "min_oracle", "max_degraded_assets", "max_unhealthy_assets",
                    "max_open_handoffs"):
            if key not in thresholds:
                errors.append(f"thresholds.{key} is required")
        inc = thresholds.get("inconclusive_max")
        if isinstance(inc, dict):
            for scope in ("release", "merge"):
                if scope not in inc:
                    errors.append(f"thresholds.inconclusive_max.{scope} is required")
        elif inc is not None:
            errors.append("thresholds.inconclusive_max must map release/merge scopes")
    mapping = policy.get("skipped_mapping") if isinstance(policy.get("skipped_mapping"), dict) else {}
    if mapping:
        for state in TERMINAL_STATES:
            entry = mapping.get(state)
            if not isinstance(entry, dict) or "skipped" not in entry or "blocker" not in entry:
                errors.append(f"skipped_mapping.{state} must declare skipped and blocker")
        for state in TERMINAL_STATES[3:]:
            if isinstance(mapping.get(state), dict) and not mapping[state].get("skipped"):
                errors.append(f"skipped_mapping.{state} must be skipped=true")
    waiver = policy.get("waiver") if isinstance(policy.get("waiver"), dict) else {}
    if waiver:
        if set(waiver.get("requires") or ()) != {"owner", "reason", "expires_version"}:
            errors.append("waiver.requires must be owner, reason, expires_version")
        if waiver.get("max_lifetime") != "1_release_cycle":
            errors.append("waiver.max_lifetime must be 1_release_cycle")
        if waiver.get("audit") != "append_only":
            errors.append("waiver.audit must be append_only")
    external = policy.get("external") if isinstance(policy.get("external"), dict) else {}
    if external:
        if external.get("policy_required") is not True:
            errors.append("external.policy_required must be true")
        if int(external.get("minimum_systems") or 0) < 3:
            errors.append("external.minimum_systems must be >= 3")
        if int(external.get("maximum_inconclusive_rate", 1)) != 0:
            errors.append("external.maximum_inconclusive_rate must be 0")
    scorecard = policy.get("scorecard") if isinstance(policy.get("scorecard"), dict) else {}
    if scorecard:
        if not scorecard.get("pinned_file"):
            errors.append("scorecard.pinned_file is required")
        if not scorecard.get("pinned_sha256"):
            errors.append("scorecard.pinned_sha256 is required (pinned hash, not floating)")
    return errors


def quality_gate_thresholds(policy: dict[str, Any], *, scope: str = "merge") -> dict[str, Any]:
    """Project release-policy thresholds onto evaluate_quality_gate keyword arguments."""
    thresholds = policy.get("thresholds") or {}
    inc = thresholds.get("inconclusive_max") or {}
    return {
        "min_score": float(thresholds.get("min_score", 75)),
        "min_maturity": str(thresholds.get("min_maturity", "M3")),
        "min_preparation": float(thresholds.get("min_preparation", 1.0)),
        "min_oracle": float(thresholds.get("min_oracle", 1.0)),
        "max_inconclusive": float(inc.get(scope, inc.get("merge", 0.10))),
        "max_degraded_assets": int(thresholds.get("max_degraded_assets", 0)),
        "max_unhealthy_assets": int(thresholds.get("max_unhealthy_assets", 0)),
        "max_open_handoffs": int(thresholds.get("max_open_handoffs", 0)),
    }


def _resolve_policy(policy_path: str | Path | None) -> dict[str, Any] | None:
    """Load + validate a policy file; None means missing or invalid (use fallback)."""
    target = Path(policy_path) if policy_path is not None else default_policy_path()
    try:
        policy = load_release_policy(target)
    except (OSError, ValueError, yaml.YAMLError):
        return None
    if validate_release_policy(policy):
        return None
    maturity = (policy.get("thresholds") or {}).get("min_maturity", "M3")
    if str(maturity) not in MATURITY_LEVELS:
        return None
    return policy


def quality_gate_defaults(policy_path: str | Path | None = None, *,
                          scope: str = "merge") -> dict[str, Any]:
    """Default quality-gate thresholds projected from release-policy.yaml.

    Falls back to ``FALLBACK_QUALITY_GATE_THRESHOLDS`` when the policy file is
    missing/invalid, so CLIs still run from an install without the YAML.
    """
    policy = _resolve_policy(policy_path)
    if policy is None:
        return dict(FALLBACK_QUALITY_GATE_THRESHOLDS)
    return quality_gate_thresholds(policy, scope=scope)


def quality_gate_defaults_source(policy_path: str | Path | None = None) -> str:
    """Where the default thresholds came from: the policy path or ``"fallback"``."""
    target = Path(policy_path) if policy_path is not None else default_policy_path()
    return "fallback" if _resolve_policy(policy_path) is None else str(target)


def external_policy(policy: dict[str, Any]) -> dict[str, Any]:
    """Project release-policy external thresholds onto external_acceptance policy keys."""
    external = policy.get("external") or {}
    return {
        "policy_required": True,
        "minimum_systems": int(external.get("minimum_systems", 3)),
        "minimum_cases_per_system": int(external.get("minimum_cases_per_system", 20)),
        "maximum_inconclusive_rate": float(external.get("maximum_inconclusive_rate", 0)),
        "minimum_soak_runs": int(external.get("minimum_soak_runs", 5)),
    }


def partial_pass_allowed(policy: dict[str, Any]) -> bool:
    return bool((policy.get("gate") or {}).get("partial_pass_allowed", False))


def hard_block_dimensions(policy: dict[str, Any]) -> list[str]:
    return list((policy.get("gate") or {}).get("hard_block_dimensions") or [])
