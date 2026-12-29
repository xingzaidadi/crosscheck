"""Re-certify degraded or unhealthy approved assets with explicit evidence."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml


STATES = {"healthy", "degraded", "unhealthy", "recertification_pending", "recertification_failed"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe(value: str) -> str:
    return "".join(char if char.isalnum() or char in "._-" else "_" for char in value)


def asset_path(suite_dir: str | Path, asset_type: str, asset_id: str) -> Path:
    folder = "fixtures" if asset_type == "fixture" else "oracles"
    return Path(suite_dir) / "approved_assets" / folder / f"{_safe(asset_id)}.yaml"


def load_asset(suite_dir: str | Path, asset_type: str, asset_id: str) -> dict[str, Any]:
    path = asset_path(suite_dir, asset_type, asset_id)
    if not path.is_file():
        raise FileNotFoundError(asset_id)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or data.get("status") != "approved" or not data.get("approved_by"):
        raise ValueError("asset must be approved before recertification")
    return data


def _save(path: Path, asset: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(yaml.safe_dump(asset, allow_unicode=True, sort_keys=False), encoding="utf-8")
    temporary.replace(path)


def request_recertification(
    suite_dir: str | Path,
    asset_type: str,
    asset_id: str,
    *,
    requester: str,
    reason: str,
) -> dict[str, Any]:
    if not requester.strip() or not reason.strip():
        raise ValueError("requester and reason are required")
    path = asset_path(suite_dir, asset_type, asset_id)
    asset = load_asset(suite_dir, asset_type, asset_id)
    health = asset.get("health") or {}
    current = str(health.get("status") or "unknown")
    if current not in {"degraded", "unhealthy", "recertification_failed", "unknown"}:
        raise ValueError(f"asset does not need recertification: {current}")
    asset["health"] = {**health, "status": "recertification_pending"}
    asset["recertification"] = {
        "status": "pending", "requested_by": requester, "requested_at": _now(),
        "reason": reason, "evidence": [], "soak_runs": 0,
    }
    _save(path, asset)
    return {"asset_id": asset_id, "asset_type": asset_type, "status": "recertification_pending",
            "path": str(path)}


def _resolve_asset_file(suite_dir: str | Path, asset_id: str) -> tuple[str, str] | None:
    """漂移报告里的 asset_id(可能带 fixture:/oracle: 前缀)→ (asset_type, asset_id)。"""
    candidates: list[tuple[str, str]] = []
    if ":" in asset_id:
        prefix = asset_id.split(":", 1)[0]
        if prefix == "fixture":
            candidates.append(("fixture", asset_id))
        elif prefix == "oracle":
            candidates.append(("oracle", asset_id))
    candidates.append(("fixture", asset_id))
    candidates.append(("oracle", asset_id))
    for asset_type, key in candidates:
        if asset_path(suite_dir, asset_type, key).is_file():
            return asset_type, key
    return None


_SEVERITY_RANK = {"none": 0, "minor": 1, "major": 2, "critical": 3}


def request_recertification_from_drift(
    suite_dir: str | Path,
    drift_report: dict[str, Any],
    *,
    requester: str,
    reason: str = "",
    minimum_severity: str = "major",
) -> dict[str, Any]:
    """drift 报告 → 对受影响且已批准的资产半自动发起复认证(仍需证据 + 人工批准才恢复健康)。

    触发条件:报告级 ``severity`` ≥ ``minimum_severity``(默认 major)。健康资产也会被
    漂移单独触发(选择器变了就必须复认证),随后走既有 ``submit_recertification_evidence``
    → ``approve_recertification`` 流程。返回 ``{requested, skipped}``,每个被跳过的资产
    都给出原因(asset_not_found / not_approved / already_pending / severity_below_threshold)。
    """
    if not str(requester or "").strip():
        raise ValueError("requester is required")
    if minimum_severity not in _SEVERITY_RANK:
        raise ValueError(f"unknown severity: {minimum_severity}")
    if not isinstance(drift_report, dict) or not isinstance(drift_report.get("impacted_assets"), list):
        raise ValueError("drift_report must carry impacted_assets")
    severity = str(drift_report.get("severity") or "none")
    impacted = [str(item) for item in drift_report.get("impacted_assets") or [] if str(item)]
    requested: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    if _SEVERITY_RANK.get(severity, 0) < _SEVERITY_RANK[minimum_severity]:
        return {"requested": requested,
                "skipped": [{"asset_id": asset_id, "reason": "severity_below_threshold"}
                            for asset_id in impacted],
                "report_severity": severity}
    page = str(drift_report.get("page") or "")
    candidates = [item for item in (drift_report.get("repair_candidates") or [])
                  if isinstance(item, dict)]
    base_reason = str(reason or "").strip() or f"页面漂移 {severity} 触发复认证: {page}".strip()
    for asset_id in impacted:
        resolved = _resolve_asset_file(suite_dir, asset_id)
        if resolved is None:
            skipped.append({"asset_id": asset_id, "reason": "asset_not_found"})
            continue
        asset_type, key = resolved
        path = asset_path(suite_dir, asset_type, key)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict) or data.get("status") != "approved" or not data.get("approved_by"):
            skipped.append({"asset_id": asset_id, "reason": "not_approved"})
            continue
        request = data.get("recertification") or {}
        if request.get("status") == "pending":
            skipped.append({"asset_id": asset_id, "reason": "already_pending"})
            continue
        evidence = [f"drift:{page}:{severity}:drift_rate={drift_report.get('drift_rate', 0)}"]
        for candidate in candidates:
            if str(candidate.get("asset") or "") != asset_id:
                continue
            evidence.append(
                f"drift:{page}:{candidate.get('change')}:"
                f"{candidate.get('from')}->{candidate.get('to')} "
                f"(confidence {candidate.get('confidence')})")
        data["health"] = {**(data.get("health") or {}), "status": "recertification_pending"}
        data["recertification"] = {
            "status": "pending", "requested_by": str(requester).strip(), "requested_at": _now(),
            "reason": base_reason, "evidence": evidence, "soak_runs": 0, "trigger": "drift",
            "drift": {"page": page, "severity": severity,
                      "drift_rate": drift_report.get("drift_rate", 0.0)},
        }
        _save(path, data)
        requested.append({"asset_type": asset_type, "asset_id": key,
                          "status": "recertification_pending", "path": str(path)})
    return {"requested": requested, "skipped": skipped, "report_severity": severity}


def submit_recertification_evidence(
    suite_dir: str | Path,
    asset_type: str,
    asset_id: str,
    *,
    submitter: str,
    soak_runs: int,
    passed_runs: int,
    evidence: list[str],
) -> dict[str, Any]:
    if not submitter.strip() or soak_runs < 1 or passed_runs < 0 or passed_runs > soak_runs:
        raise ValueError("submitter and valid soak run counts are required")
    if not evidence:
        raise ValueError("recertification evidence is required")
    path = asset_path(suite_dir, asset_type, asset_id)
    asset = load_asset(suite_dir, asset_type, asset_id)
    request = asset.get("recertification") or {}
    if request.get("status") != "pending":
        raise ValueError("asset must have a pending recertification request")
    passed = passed_runs == soak_runs
    result = {
        "status": "evidence_submitted" if passed else "failed",
        "submitted_by": submitter, "submitted_at": _now(), "soak_runs": soak_runs,
        "passed_runs": passed_runs, "pass_rate": round(passed_runs / soak_runs, 4),
        "evidence": list(evidence),
    }
    asset["recertification"] = {**request, **result}
    asset["health"] = {**(asset.get("health") or {}),
                        "status": "recertification_pending" if passed else "recertification_failed"}
    _save(path, asset)
    return {"asset_id": asset_id, "asset_type": asset_type, **result, "path": str(path)}


def approve_recertification(
    suite_dir: str | Path,
    asset_type: str,
    asset_id: str,
    *,
    reviewer: str,
    minimum_soak_runs: int = 5,
) -> dict[str, Any]:
    if not reviewer.strip():
        raise ValueError("reviewer is required")
    path = asset_path(suite_dir, asset_type, asset_id)
    asset = load_asset(suite_dir, asset_type, asset_id)
    request = asset.get("recertification") or {}
    if request.get("status") != "evidence_submitted":
        raise ValueError("recertification evidence has not passed")
    if int(request.get("soak_runs") or 0) < minimum_soak_runs:
        raise ValueError(f"at least {minimum_soak_runs} soak runs are required")
    if int(request.get("passed_runs") or 0) != int(request.get("soak_runs") or 0):
        raise ValueError("all recertification soak runs must pass")
    content = {key: value for key, value in asset.items() if key not in {"health", "recertification"}}
    content_hash = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    asset["content_hash"] = content_hash
    asset["health"] = {**(asset.get("health") or {}), "status": "healthy",
                        "recertified_at": _now(), "recertified_by": reviewer,
                        "last_soak_runs": request["soak_runs"], "success_rate": 1.0,
                        "consecutive_failures": 0}
    asset["recertification"] = {**request, "status": "approved", "reviewed_by": reviewer,
                                "reviewed_at": _now()}
    _save(path, asset)
    return {"asset_id": asset_id, "asset_type": asset_type, "status": "healthy",
            "reviewer": reviewer, "content_hash": content_hash, "path": str(path)}
