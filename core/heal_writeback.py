"""Phase 3 三.1 B5 heal_writeback:自愈事件候选池 + binding_patch 草稿 + 审批激活 + 可回滚。

机制(零业务):
  * ``record_heal``:把一次"选择器自愈成功"记为候选(同 asset/change/from/to 合并,
    累加 hits、取最高置信度、保留证据),候选池落盘 ``heal_candidates.json``;
  * ``draft_binding_patch``:候选 → ``binding_patch`` 草稿(``status="draft"``、
    ``approval_status="pending"``),按 (asset, change, from, to) 内容寻址生成稳定
    ``patch_id``(安全文件名),同内容幂等,落盘 ``binding_patches/<patch_id>.json``;
  * 审批:``approve_patch`` 必须给具名审批人(空 / auto / system 一律拒绝),
    ``reject_patch`` 驳回;只有 approved 的 patch 才进入 ``active_bindings``;
  * 回滚:``rollback_patch`` 把 approved 改成 rolled_back 并恢复原选择器,
    全程 history 留审计轨迹;
  * ``resolve_active(asset, selector)``:执行端查"当前激活的绑定",没有 approved
    patch 就返回原选择器 —— 于是"写回"与"回滚"都只改状态,不改任何页面事实。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
PATCH_STATUSES = ("draft", "approved", "rejected", "rolled_back")
_ACTIVE_STATUS = "approved"
_NON_HUMAN_APPROVERS = {"", "auto", "system", "bot", "none"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _safe(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("_") or "x"


def _patch_id(asset: str, change: str, old: str, new: str) -> str:
    key = "\x1f".join([str(asset), str(change), str(old), str(new)])
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return f"bp-{digest}"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


class HealWritebackStore:
    """自愈候选池 + binding_patch 的落盘存储(审批与回滚的唯一入口)。"""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.pool_path = self.root / "heal_candidates.json"
        self.patches_dir = self.root / "binding_patches"

    # ---------- 候选池 ----------
    def candidates(self, *, asset: str = "", change: str = "") -> list[dict[str, Any]]:
        raw = _read_json(self.pool_path, {"candidates": []})
        items = raw.get("candidates") if isinstance(raw, dict) else []
        out = [item for item in items or [] if isinstance(item, dict)]
        if asset:
            out = [item for item in out if item.get("asset") == asset]
        if change:
            out = [item for item in out if item.get("change") == change]
        out.sort(key=lambda item: (-float(item.get("confidence") or 0.0),
                                   -int(item.get("hits") or 0), str(item.get("asset"))))
        return out

    def record_heal(self, *, asset: str, change: str, old: str, new: str,
                    confidence: float, evidence: Any = None, case_id: str = "") -> dict[str, Any]:
        """记一次自愈事件;同 (asset, change, old, new) 合并计数并保留证据。"""
        if not asset or not change:
            raise ValueError("record_heal 需要 asset 与 change")
        raw = _read_json(self.pool_path, {"schema_version": SCHEMA_VERSION, "candidates": []})
        items = [item for item in (raw.get("candidates") or []) if isinstance(item, dict)]
        key = (str(asset), str(change), str(old), str(new))
        entry = next((item for item in items
                      if (item.get("asset"), item.get("change"), item.get("from"), item.get("to")) == key),
                     None)
        now = _now()
        if entry is None:
            entry = {
                "asset": str(asset), "change": str(change), "from": str(old), "to": str(new),
                "confidence": round(float(confidence), 4), "hits": 0,
                "status": "candidate", "evidence": [], "case_ids": [],
                "first_seen": now, "last_seen": now,
            }
            items.append(entry)
        entry["hits"] = int(entry.get("hits") or 0) + 1
        entry["confidence"] = round(max(float(entry.get("confidence") or 0.0), float(confidence)), 4)
        entry["last_seen"] = now
        if evidence is not None:
            entry.setdefault("evidence", []).append(evidence)
            entry["evidence"] = entry["evidence"][-20:]
        if case_id and case_id not in entry.setdefault("case_ids", []):
            entry["case_ids"].append(case_id)
        _write_json(self.pool_path, {"schema_version": SCHEMA_VERSION, "candidates": items})
        return entry

    # ---------- binding_patch ----------
    def _patch_path(self, patch_id: str) -> Path:
        if not re.fullmatch(r"bp-[0-9a-f]{12}", str(patch_id or "")):
            raise ValueError(f"非法 patch_id: {patch_id!r}")
        return self.patches_dir / f"{patch_id}.json"

    def load_patch(self, patch_id: str) -> dict[str, Any]:
        path = self._patch_path(patch_id)
        payload = _read_json(path, None)
        if not isinstance(payload, dict):
            raise ValueError(f"patch 不存在: {patch_id}")
        return payload

    def list_patches(self, *, status: str = "", asset: str = "") -> list[dict[str, Any]]:
        if not self.patches_dir.is_dir():
            return []
        patches = []
        for path in sorted(self.patches_dir.glob("bp-*.json")):
            payload = _read_json(path, None)
            if not isinstance(payload, dict):
                continue
            if status and payload.get("status") != status:
                continue
            if asset and payload.get("asset") != asset:
                continue
            patches.append(payload)
        patches.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("patch_id"))))
        return patches

    def draft_binding_patch(self, *, asset: str, change: str, old: str, new: str,
                            confidence: float, evidence: Any = None, reason: str = "",
                            created_by: str = "auto") -> dict[str, Any]:
        """候选 → binding_patch 草稿(幂等);已存在的非 draft patch 不静默重开。"""
        if not asset or not change:
            raise ValueError("draft_binding_patch 需要 asset 与 change")
        patch_id = _patch_id(asset, change, old, new)
        path = self._patch_path(patch_id)
        if path.exists():
            existing = self.load_patch(patch_id)
            if existing.get("status") == "draft":
                return existing
            raise ValueError(f"patch 已存在且状态为 {existing.get('status')}: {patch_id}")
        now = _now()
        evidence_list = [] if evidence is None else (evidence if isinstance(evidence, list) else [evidence])
        patch = {
            "schema_version": SCHEMA_VERSION,
            "patch_id": patch_id,
            "patch_type": "binding_patch",
            "status": "draft",
            "approval_status": "pending",
            "asset": str(asset),
            "change": str(change),
            "from": str(old),
            "to": str(new),
            "confidence": round(float(confidence), 4),
            "evidence": evidence_list,
            "reason": str(reason or ""),
            "created_by": str(created_by or "auto"),
            "created_at": now,
            "approval": {"approver": "", "approved_at": "", "note": ""},
            "rollback": {"actor": "", "rolled_back_at": "", "reason": "",
                         "restored_selector": str(old)},
            "history": [{"action": "draft", "actor": str(created_by or "auto"), "at": now,
                         "note": str(reason or "")}],
        }
        _write_json(path, patch)
        return patch

    def approve_patch(self, patch_id: str, *, approver: str, note: str = "") -> dict[str, Any]:
        patch = self.load_patch(patch_id)
        if patch.get("status") != "draft":
            raise ValueError(f"只有 draft 可审批,当前 {patch.get('status')}")
        actor = str(approver or "").strip()
        if actor.lower() in _NON_HUMAN_APPROVERS:
            raise ValueError("审批必须给具名审批人")
        now = _now()
        patch["status"] = "approved"
        patch["approval_status"] = "approved"
        patch["approval"] = {"approver": actor, "approved_at": now, "note": str(note or "")}
        patch.setdefault("history", []).append(
            {"action": "approve", "actor": actor, "at": now, "note": str(note or "")})
        _write_json(self._patch_path(patch_id), patch)
        return patch

    def reject_patch(self, patch_id: str, *, reviewer: str, reason: str = "") -> dict[str, Any]:
        patch = self.load_patch(patch_id)
        if patch.get("status") != "draft":
            raise ValueError(f"只有 draft 可驳回,当前 {patch.get('status')}")
        actor = str(reviewer or "").strip()
        if actor.lower() in _NON_HUMAN_APPROVERS:
            raise ValueError("驳回必须给具名评审人")
        now = _now()
        patch["status"] = "rejected"
        patch["approval_status"] = "rejected"
        patch["approval"] = {"approver": actor, "approved_at": "", "note": str(reason or "")}
        patch.setdefault("history", []).append(
            {"action": "reject", "actor": actor, "at": now, "note": str(reason or "")})
        _write_json(self._patch_path(patch_id), patch)
        return patch

    def rollback_patch(self, patch_id: str, *, actor: str, reason: str = "") -> dict[str, Any]:
        patch = self.load_patch(patch_id)
        if patch.get("status") != _ACTIVE_STATUS:
            raise ValueError(f"只有 approved 可回滚,当前 {patch.get('status')}")
        name = str(actor or "").strip()
        if name.lower() in _NON_HUMAN_APPROVERS:
            raise ValueError("回滚必须给具名操作人")
        now = _now()
        patch["status"] = "rolled_back"
        patch.setdefault("rollback", {})["actor"] = name
        patch["rollback"]["rolled_back_at"] = now
        patch["rollback"]["reason"] = str(reason or "")
        patch["rollback"]["restored_selector"] = str(patch.get("from") or "")
        patch.setdefault("history", []).append(
            {"action": "rollback", "actor": name, "at": now, "note": str(reason or "")})
        _write_json(self._patch_path(patch_id), patch)
        return patch

    # ---------- 执行端查询 ----------
    def active_bindings(self, *, asset: str) -> dict[str, str]:
        """该资产当前激活的 {原选择器: 新选择器}(仅 approved patch)。"""
        out: dict[str, str] = {}
        for patch in self.list_patches(status=_ACTIVE_STATUS, asset=asset):
            out[str(patch.get("from") or "")] = str(patch.get("to") or "")
        return out

    def resolve_active(self, asset: str, selector: str) -> str:
        """执行端:该选择器若被已批准的 patch 改绑,返回新选择器,否则原样返回。"""
        return self.active_bindings(asset=asset).get(selector, selector)
