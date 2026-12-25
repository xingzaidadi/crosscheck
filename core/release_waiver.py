"""Release waiver evaluation: auto-apply conditional-dimension waivers.

Governance (docs/RELEASE_POLICY_GOVERNANCE.md §4):

- waivers may only cover ``conditional_dimensions``; a hard dimension can never be waived;
- ``owner`` / ``reason`` / ``expires_version`` are mandatory on every waiver;
- dual human sign-off (``test_architecture_owner`` + ``release_manager``), distinct names,
  each with ``signed_at``; AI assistants may only advise and can never be owner or signer;
- ``max_lifetime: 1_release_cycle`` — the waiver is only valid for the release it was
  granted in (``granted_version``), and it expires automatically once the current release
  version reaches ``expires_version``;
- the waiver never rewrites the original verdict fields (``dimensions[*].status``,
  ``blockers``, ``would_block``, ``verification_stamp``): it only narrows the set of
  pending conditional dimensions, recorded as an appended ``waived`` annotation.

This module only *evaluates* the ``release-waivers.yaml`` file; applying the result to a
release-gate report happens in :mod:`core.release_gate`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from core.release_policy import REQUIRED_SIGNERS, hard_block_dimensions

WAIVER_FILENAME = "release-waivers.yaml"
REQUIRED_FIELDS = ("owner", "reason", "expires_version")
VALID_SCOPE = "conditional"
ALREADY_PASSED_REASON = "already_passed"
ALREADY_WAIVED_REASON = "already_waived"

_AI_TOKENS = {"ai", "aigc", "bot", "robot", "agent", "assistant", "llm", "gpt", "codex"}
_AI_SUBSTRINGS = ("claude", "chatgpt", "copilot", "gemini", "人工智能", "助手", "机器人")
_TOKEN_RE = re.compile(r"\d+|[a-z]+")
_DIGIT_RE = re.compile(r"\d")


def compare_versions(left: str, right: str) -> int:
    """Compare two release version strings numerically per segment (e.g. 1.10 > 1.9)."""
    left_tokens = _version_tokens(left)
    right_tokens = _version_tokens(right)
    width = max(len(left_tokens), len(right_tokens))
    for index in range(width):
        a = left_tokens[index] if index < len(left_tokens) else (2, "")
        b = right_tokens[index] if index < len(right_tokens) else (2, "")
        if a != b:
            return -1 if a < b else 1
    return 0


def _version_tokens(value: str) -> list[tuple[int, Any]]:
    text = str(value or "").strip().lower()
    if len(text) > 1 and text.startswith("v") and text[1].isdigit():
        text = text[1:]
    tokens: list[tuple[int, Any]] = []
    for token in _TOKEN_RE.findall(text):
        tokens.append((0, int(token)) if token.isdigit() else (1, token))
    return tokens


def is_expired(expires_version: str, current_version: str) -> bool:
    """A waiver expires automatically once the current release reaches ``expires_version``."""
    return compare_versions(current_version, expires_version) >= 0


def looks_like_ai(name: str) -> bool:
    """Heuristic guard so an AI assistant can never act as owner or signer."""
    text = str(name or "").strip().lower()
    if not text:
        return False
    tokens = set(re.findall(r"[a-z0-9]+", text))
    if tokens & _AI_TOKENS:
        return True
    return any(marker in text for marker in _AI_SUBSTRINGS)


def _empty_result(path: Path, current_version: str, *, present: bool, error: str = "") -> dict[str, Any]:
    return {
        "present": present,
        "source": str(path),
        "error": error,
        "current_version": current_version,
        "applied": [],
        "rejected": [],
        "unused": [],
        "waived_dimensions": [],
        "waived_by": {},
    }


def _required_signers(policy: dict[str, Any]) -> list[str]:
    approval = policy.get("owner_approval") if isinstance(policy.get("owner_approval"), dict) else {}
    signers = [str(role) for role in (approval.get("required_signers") or ())]
    return signers or list(REQUIRED_SIGNERS)


def _record_reasons(record: dict[str, Any], *, policy: dict[str, Any], current_version: str,
                    hard_names: list[str], conditional_names: list[str]) -> list[str]:
    reasons: list[str] = []

    for field in REQUIRED_FIELDS:
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            reasons.append(f"missing_required_field:{field}")

    owner = str(record.get("owner") or "").strip()
    if owner and looks_like_ai(owner):
        reasons.append(f"ai_owner_forbidden:{owner}")

    scope = record.get("scope")
    scope_text = VALID_SCOPE if scope is None else str(scope).strip().lower()
    if scope_text != VALID_SCOPE:
        reasons.append(f"invalid_scope:{scope}")

    targets = record.get("failed_dimensions")
    target_list = [str(item) for item in targets] if isinstance(targets, list) else []
    if not target_list:
        reasons.append("no_target_dimensions")
    for name in target_list:
        if name in hard_names:
            reasons.append(f"hard_dimension_not_waivable:{name}")
        elif name not in conditional_names:
            reasons.append(f"unknown_dimension:{name}")

    expires = str(record.get("expires_version") or "").strip()
    if expires and not _DIGIT_RE.search(expires):
        reasons.append(f"invalid_expires_version:{expires}")
    if not current_version:
        reasons.append("current_version_missing")
    else:
        if expires and _DIGIT_RE.search(expires) and is_expired(expires, current_version):
            reasons.append(f"waiver_expired:{expires}")
        granted = str(record.get("granted_version") or "").strip()
        if granted and compare_versions(granted, current_version) != 0:
            reasons.append(f"waiver_cross_release_version:{granted}")

    reasons.extend(_signer_reasons(record, _required_signers(policy)))
    return reasons


def _signer_reasons(record: dict[str, Any], required_roles: list[str]) -> list[str]:
    signers = record.get("signers")
    if not isinstance(signers, list) or not signers:
        return ["missing_signers"]
    reasons: list[str] = []
    seen_roles: set[str] = set()
    seen_names: set[str] = set()
    for index, signer in enumerate(signers):
        if not isinstance(signer, dict):
            reasons.append(f"invalid_signer:{index}")
            continue
        role = str(signer.get("role") or "").strip()
        name = str(signer.get("name") or "").strip()
        signed_at = str(signer.get("signed_at") or "").strip()
        if role:
            seen_roles.add(role)
        else:
            reasons.append(f"signer_missing_role:{index}")
        if not name:
            reasons.append(f"signer_missing_name:{role or index}")
        else:
            lowered = name.lower()
            if looks_like_ai(name):
                reasons.append(f"ai_signer_forbidden:{name}")
            if lowered in seen_names:
                reasons.append("duplicate_signer")
            seen_names.add(lowered)
        if not signed_at:
            reasons.append(f"signer_missing_signed_at:{role or index}")
    for role in required_roles:
        if role not in seen_roles:
            reasons.append(f"missing_signer:{role}")
    return reasons


def _record_view(record: dict[str, Any], index: int) -> dict[str, Any]:
    targets = record.get("failed_dimensions")
    return {
        "waiver_id": str(record.get("waiver_id") or f"waiver-{index + 1}"),
        "owner": str(record.get("owner") or ""),
        "reason": str(record.get("reason") or ""),
        "expires_version": str(record.get("expires_version") or ""),
        "granted_version": str(record.get("granted_version") or ""),
        "dimensions": [str(item) for item in targets] if isinstance(targets, list) else [],
        "signers": list(record.get("signers") or []) if isinstance(record.get("signers"), list) else [],
        "status": "rejected",
        "reasons": [],
        "applied_dimensions": [],
        "already_passed_dimensions": [],
    }


def evaluate_waivers(policy: dict[str, Any], *, path: str | Path,
                     current_version: str = "",
                     dimension_status: dict[str, str] | None = None) -> dict[str, Any]:
    """Evaluate ``release-waivers.yaml`` against the policy and the current release version.

    Returns a JSON-serialisable dict with ``applied`` / ``rejected`` / ``unused`` records and
    the resulting ``waived_dimensions`` / ``waived_by`` map. Invalid records are rejected
    as a whole (never partially applied); an unreadable file yields ``error`` and no waivers.
    """
    waivers_path = Path(path)
    status = dict(dimension_status or {})
    if not waivers_path.is_file():
        return _empty_result(waivers_path, current_version, present=False)
    try:
        data = yaml.safe_load(waivers_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        return _empty_result(waivers_path, current_version, present=True,
                             error=f"{waivers_path} 不可读: {exc}")
    if not isinstance(data, dict):
        return _empty_result(waivers_path, current_version, present=True,
                             error=f"{waivers_path} 必须是 mapping")
    records = data.get("waivers")
    if records is None:
        records = []
    if not isinstance(records, list):
        return _empty_result(waivers_path, current_version, present=True,
                             error=f"{waivers_path} 的 waivers 必须是列表")
    resolved_version = str(current_version or data.get("current_version") or "").strip()

    gate = policy.get("gate") if isinstance(policy.get("gate"), dict) else {}
    hard_names = list(hard_block_dimensions(policy))
    conditional_names = [str(name) for name in (gate.get("conditional_dimensions") or [])]

    result = _empty_result(waivers_path, resolved_version, present=True)
    waived_by: dict[str, dict[str, Any]] = {}
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            view = _record_view({}, index)
            view["reasons"] = ["invalid_record"]
            result["rejected"].append(view)
            continue
        view = _record_view(record, index)
        reasons = _record_reasons(record, policy=policy, current_version=resolved_version,
                                  hard_names=hard_names, conditional_names=conditional_names)
        if reasons:
            view["reasons"] = reasons
            result["rejected"].append(view)
            continue
        to_apply: list[str] = []
        already_passed: list[str] = []
        already_waived: list[str] = []
        for name in view["dimensions"]:
            if name in waived_by:
                already_waived.append(name)
            elif status.get(name, "pending") == "pass":
                already_passed.append(name)
            elif name not in to_apply:
                to_apply.append(name)
        view["already_passed_dimensions"] = already_passed
        if not to_apply:
            view["status"] = "unused"
            if already_waived and not already_passed:
                view["reasons"] = [ALREADY_WAIVED_REASON]
            else:
                view["reasons"] = [ALREADY_PASSED_REASON]
            result["unused"].append(view)
            continue
        view["status"] = "applied"
        view["applied_dimensions"] = to_apply
        for name in to_apply:
            waived_by[name] = {
                "waiver_id": view["waiver_id"],
                "owner": view["owner"],
                "expires_version": view["expires_version"],
                "reason": view["reason"],
            }
        result["applied"].append(view)

    result["waived_by"] = waived_by
    result["waived_dimensions"] = [name for name in conditional_names if name in waived_by]
    return result
