"""Append-only audit trail for release-gate decisions (hash-chained JSONL).

Governance (``release-policy.yaml``: ``waiver.audit: append_only``; docs §4.4):

- every release-gate run appends exactly one JSON line to ``release_gate_audit.jsonl``;
- existing lines are never rewritten (open in append mode only);
- each entry carries ``seq`` and ``prev_hash`` so any rewrite/deletion/reorder of earlier
  lines breaks the chain and is detected by :func:`verify_audit_log`;
- the entry records the waiver outcome (applied / rejected) and a verbatim copy of the
  report's ``verification_stamp`` plus its ``content_hash`` — the original verdict fields
  are never modified, the override is expressed purely as an appended record.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.manifest import canonical_hash

AUDIT_FILENAME = "release_gate_audit.jsonl"
GENESIS = "GENESIS"
SCHEMA_VERSION = 1


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _entry_hash(entry: dict[str, Any]) -> str:
    payload = {key: value for key, value in entry.items() if key != "entry_hash"}
    return "sha256:" + canonical_hash(payload)


def _waiver_summary(report: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    waivers = report.get("waivers") if isinstance(report.get("waivers"), dict) else {}
    applied = [
        {
            "waiver_id": item.get("waiver_id"),
            "owner": item.get("owner"),
            "expires_version": item.get("expires_version"),
            "applied_dimensions": list(item.get("applied_dimensions") or []),
        }
        for item in (waivers.get("applied") or []) if isinstance(item, dict)
    ]
    rejected = [
        {"waiver_id": item.get("waiver_id"), "reasons": list(item.get("reasons") or [])}
        for item in (waivers.get("rejected") or []) if isinstance(item, dict)
    ]
    return applied, rejected


def build_audit_entry(report: dict[str, Any], *, seq: int, prev_hash: str, at: str | None = None) -> dict[str, Any]:
    """Build one hash-chained audit entry describing a release-gate report."""
    waivers_applied, waivers_rejected = _waiver_summary(report)
    policy = report.get("policy") if isinstance(report.get("policy"), dict) else {}
    blockers = [
        {"dimension": item.get("dimension"), "type": item.get("type")}
        for item in (report.get("blockers") or []) if isinstance(item, dict)
    ]
    entry: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "seq": int(seq),
        "at": at or _utc_now(),
        "prev_hash": prev_hash,
        "suite_id": report.get("suite_id") or "",
        "verdict": report.get("verdict") or "",
        "verdict_before_waiver": report.get("verdict_before_waiver") or report.get("verdict") or "",
        "mode": report.get("mode") or "",
        "passed": bool(report.get("passed")),
        "enforced_block": bool(report.get("enforced_block")),
        "hard_failed": list(report.get("hard_failed") or []),
        "conditional_pending": list(report.get("conditional_pending") or []),
        "waived_dimensions": list(report.get("waived_dimensions") or []),
        "blockers": blockers,
        "would_block_count": len(report.get("would_block") or []),
        "waivers_applied": waivers_applied,
        "waivers_rejected": waivers_rejected,
        "policy_source": policy.get("source") or "",
        "policy_trusted": bool(policy.get("trusted")),
        "report_content_hash": report.get("content_hash") or "",
        "verification_stamp": report.get("verification_stamp"),
    }
    entry["entry_hash"] = _entry_hash(entry)
    return entry


def read_audit_log(path: str | Path) -> list[dict[str, Any]]:
    """Read all audit entries in file order; raises ValueError on a corrupt line."""
    target = Path(path)
    if not target.is_file():
        return []
    text = target.read_text(encoding="utf-8")
    entries: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"审计日志 {target} 第 {number} 行不可解析: {exc}") from exc
        if not isinstance(entry, dict):
            raise ValueError(f"审计日志 {target} 第 {number} 行不是 JSON object")
        entries.append(entry)
    return entries


def append_release_audit(report: dict[str, Any], audit_path: str | Path, *,
                         at: str | None = None) -> dict[str, Any]:
    """Append one entry to the audit log, chaining it to the last entry's hash.

    Existing lines are never rewritten. If the existing tail is corrupt, appending is
    refused (fail-closed) so the hash chain is never silently broken.
    """
    target = Path(audit_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    needs_leading_newline = False
    seq = 1
    prev_hash = GENESIS
    if target.is_file():
        existing = target.read_text(encoding="utf-8")
        if existing.strip():
            entries = read_audit_log(target)
            if not entries:
                raise ValueError(f"审计日志 {target} 非空但无有效记录，拒绝追加")
            last = entries[-1]
            last_hash = last.get("entry_hash")
            last_seq = last.get("seq")
            if not isinstance(last_hash, str) or not last_hash.startswith("sha256:") \
                    or not isinstance(last_seq, int) or last_seq < 1:
                raise ValueError(f"审计日志 {target} 末行缺少有效的 seq/entry_hash，拒绝追加")
            seq = last_seq + 1
            prev_hash = last_hash
            needs_leading_newline = not existing.endswith("\n")
    entry = build_audit_entry(report, seq=seq, prev_hash=prev_hash, at=at)
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(("\n" if needs_leading_newline else "") + line + "\n")
    return entry


def verify_audit_log(path: str | Path) -> dict[str, Any]:
    """Verify the append-only hash chain; returns ``{"ok", "entries", "errors", "last_hash"}``."""
    target = Path(path)
    result: dict[str, Any] = {"ok": False, "entries": 0, "errors": [], "last_hash": ""}
    if not target.is_file():
        result["errors"].append(f"审计日志不存在: {target}")
        return result
    text = target.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        result["errors"].append(f"审计日志为空: {target}")
        return result
    errors: list[str] = result["errors"]
    expected_prev = GENESIS
    last_hash = ""
    count = 0
    for index, line in enumerate(lines, start=1):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"第 {index} 行不可解析: {exc}")
            expected_prev = ""
            continue
        if not isinstance(entry, dict):
            errors.append(f"第 {index} 行不是 JSON object")
            expected_prev = ""
            continue
        count += 1
        if entry.get("seq") != index:
            errors.append(f"第 {index} 行 seq={entry.get('seq')} 与期望的 {index} 不一致（删除/乱序/重复）")
        if entry.get("prev_hash") != expected_prev:
            errors.append(f"第 {index} 行 prev_hash 与上一条 entry_hash 不一致（链断裂）")
        recorded = entry.get("entry_hash")
        computed = _entry_hash(entry)
        if recorded != computed:
            errors.append(f"第 {index} 行 entry_hash 不匹配（内容被改写）")
        expected_prev = recorded if isinstance(recorded, str) else ""
        last_hash = expected_prev
    result["entries"] = count
    result["last_hash"] = last_hash
    result["ok"] = count > 0 and not errors
    return result
