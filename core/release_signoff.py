"""conditional 维度签认:写 release-evidence.yaml 的 dimensions.<name> 并重算 manifest_hash。

release-gate 只认 ``dimensions.<name> = {status, evidence, ...}`` 且
``status ∈ CONDITIONAL_PASS_STATUSES``、``evidence`` 非空;以前只能手写 YAML
(手写后 manifest_hash 还会失配)。本模块提供最小签认能力:

- 只允许签认 ``conditional_dimensions``(硬维度不可签认,直接报错);
- ``evidence`` 非空、``signed_by`` 必须为具体人类负责人(AI 名称被拒绝,与 waiver 同口径);
- ``signed_at`` 缺省当前 UTC(ISO 8601),显式传入时校验格式;
- 写回前校验现有 ``manifest_hash`` 与内容一致(拒绝在已被改动的清单上签认),
  写回时去掉旧 hash 并用 ``core.manifest.freeze_manifest`` 重算。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from core.manifest import freeze_manifest, verify_manifest
from core.release_gate import CONDITIONAL_DIMENSIONS, CONDITIONAL_PASS_STATUSES, HARD_DIMENSIONS
from core.release_waiver import looks_like_ai

# CLI choices 用稳定顺序(与 release-gate 的放行集合同源,不另起一套)
SIGNOFF_STATUSES = tuple(sorted(CONDITIONAL_PASS_STATUSES))


class SignoffError(ValueError):
    """签认输入/清单不合法(脚本退出码 2)。"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _normalize_iso(value: str) -> str:
    text = str(value).strip()
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SignoffError(f"--signed-at 不是合法的 ISO 8601 时间: {text}") from exc
    return text


def _load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SignoffError(f"release-evidence manifest 不存在: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise SignoffError(f"release-evidence manifest 不可读: {exc}") from exc
    if not isinstance(raw, dict):
        raise SignoffError("release-evidence manifest 必须是 mapping")
    if not raw.get("feature_id"):
        raise SignoffError("release-evidence manifest 缺少 feature_id")
    required = raw.get("required_cases")
    if not isinstance(required, list) or not required:
        raise SignoffError("release-evidence manifest 缺少非空 required_cases")
    if "manifest_hash" in raw:
        errors = verify_manifest(raw)
        if errors:
            raise SignoffError(
                "现有 manifest_hash 与内容不一致,拒绝在已被改动的清单上签认: "
                + "; ".join(str(item) for item in errors))
    return raw


def signoff_manifest(manifest_path: str | Path, dimension: str, *,
                     status: str = "signed", evidence: str = "",
                     signed_by: str = "", signed_at: str = "", note: str = "",
                     write: bool = True) -> dict[str, Any]:
    """把 ``dimension`` 签认写入 ``dimensions.<name>`` 并重算 manifest_hash。

    ``write=False`` 只计算不落盘(等价 CLI 的 ``--dry-run``)。返回签认摘要;
    输入不合法时抛 :class:`SignoffError`。
    """
    target = str(dimension or "").strip()
    if target in HARD_DIMENSIONS:
        raise SignoffError(f"硬维度 {target!r} 不可签认:硬维度只能由真实证据通过,不能人工声明")
    if target not in CONDITIONAL_DIMENSIONS:
        raise SignoffError(
            f"未知维度 {target!r};可签认的 conditional 维度: {list(CONDITIONAL_DIMENSIONS)}")
    normalized_status = str(status or "").strip().lower()
    if normalized_status not in CONDITIONAL_PASS_STATUSES:
        raise SignoffError(
            f"status 必须是 {SIGNOFF_STATUSES} 之一: {status!r}")
    evidence_text = str(evidence or "").strip()
    if not evidence_text:
        raise SignoffError("evidence 不能为空:签认必须带可核对的证据引用")
    signer = str(signed_by or "").strip()
    if not signer:
        raise SignoffError("signed_by 不能为空:签认人必须是具体的人类负责人")
    if looks_like_ai(signer):
        raise SignoffError(f"AI 不得作为签认人(advisory_only): {signer}")
    at_text = _normalize_iso(signed_at) if str(signed_at or "").strip() else _now_iso()

    path = Path(manifest_path)
    raw = _load_manifest(path)
    dimensions = raw.get("dimensions") if isinstance(raw.get("dimensions"), dict) else {}
    previous = dimensions.get(target)
    entry: dict[str, Any] = {"status": normalized_status, "evidence": evidence_text,
                             "signed_by": signer, "signed_at": at_text}
    note_text = str(note or "").strip()
    if note_text:
        entry["note"] = note_text

    updated = dict(raw)
    updated["dimensions"] = {**dimensions, target: entry}
    updated.pop("manifest_hash", None)
    frozen = freeze_manifest(updated)
    errors = verify_manifest(frozen)
    if errors:
        raise SignoffError("签认后的清单未通过校验: " + "; ".join(str(item) for item in errors))

    if write:
        path.write_text(yaml.safe_dump(frozen, allow_unicode=True, sort_keys=False),
                        encoding="utf-8")
    return {
        "schema_version": 1,
        "manifest": str(path),
        "dimension": target,
        "status": normalized_status,
        "entry": entry,
        "previous": previous,
        "manifest_hash_before": raw.get("manifest_hash"),
        "manifest_hash": frozen["manifest_hash"],
        "written": bool(write),
    }
