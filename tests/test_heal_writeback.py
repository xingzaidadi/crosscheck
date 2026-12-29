"""Phase 3 三.1 B5:core/heal_writeback —— 自愈候选池 + binding_patch 草稿 + 审批激活 + 回滚。"""
from __future__ import annotations

import json

import pytest

from core.heal_writeback import HealWritebackStore, PATCH_STATUSES


def _store(tmp_path):
    return HealWritebackStore(tmp_path / "writeback")


def test_record_heal_dedups_and_counts_hits(tmp_path):
    store = _store(tmp_path)
    first = store.record_heal(asset="fixture:create", change="selector_replace",
                              old='[data-testid="create"]', new='[data-testid="create-v2"]',
                              confidence=0.9, evidence={"case_id": "c1"}, case_id="c1")
    second = store.record_heal(asset="fixture:create", change="selector_replace",
                               old='[data-testid="create"]', new='[data-testid="create-v2"]',
                               confidence=0.95, evidence={"case_id": "c2"}, case_id="c2")
    assert first["hits"] == 1
    assert second["hits"] == 2
    assert second["confidence"] == pytest.approx(0.95)
    assert len(second["evidence"]) == 2
    candidates = store.candidates(asset="fixture:create")
    assert len(candidates) == 1
    assert candidates[0]["status"] == "candidate"
    # 持久化:重新打开仍在
    reloaded = HealWritebackStore(tmp_path / "writeback")
    assert len(reloaded.candidates()) == 1


def test_draft_binding_patch_is_idempotent_and_pending_approval(tmp_path):
    store = _store(tmp_path)
    patch = store.draft_binding_patch(asset="fixture:create", change="selector_replace",
                                      old='#create', new='#create-v2', confidence=0.9,
                                      evidence=[{"case_id": "c1"}], reason="healed")
    assert patch["status"] == "draft"
    assert patch["approval_status"] == "pending"
    assert patch["from"] == "#create" and patch["to"] == "#create-v2"
    assert patch["rollback"]["restored_selector"] == "#create"
    again = store.draft_binding_patch(asset="fixture:create", change="selector_replace",
                                      old='#create', new='#create-v2', confidence=0.9,
                                      evidence=[{"case_id": "c1"}], reason="healed")
    assert again["patch_id"] == patch["patch_id"]
    files = list((tmp_path / "writeback" / "binding_patches").glob("*.json"))
    assert len(files) == 1
    loaded = json.loads(files[0].read_text(encoding="utf-8"))
    assert loaded["status"] == "draft"


def test_only_approved_patch_becomes_active_and_requires_named_human(tmp_path):
    store = _store(tmp_path)
    patch = store.draft_binding_patch(asset="fixture:create", change="selector_replace",
                                      old="#create", new="#create-v2", confidence=0.9)
    assert store.active_bindings(asset="fixture:create") == {}
    assert store.resolve_active("fixture:create", "#create") == "#create"
    with pytest.raises(ValueError):
        store.approve_patch(patch["patch_id"], approver="")
    with pytest.raises(ValueError):
        store.approve_patch(patch["patch_id"], approver="auto")
    approved = store.approve_patch(patch["patch_id"], approver="liu", note="checked")
    assert approved["status"] == "approved"
    assert approved["approval_status"] == "approved"
    assert approved["approval"]["approver"] == "liu"
    assert store.active_bindings(asset="fixture:create") == {"#create": "#create-v2"}
    assert store.resolve_active("fixture:create", "#create") == "#create-v2"
    # 别的资产/别的选择器不受影响
    assert store.resolve_active("fixture:other", "#create") == "#create"
    # 已激活的 patch 不能重复审批
    with pytest.raises(ValueError):
        store.approve_patch(patch["patch_id"], approver="liu")


def test_rejected_patch_never_activates(tmp_path):
    store = _store(tmp_path)
    patch = store.draft_binding_patch(asset="fixture:save", change="selector_replace",
                                      old="#save", new="#save-v2", confidence=0.8)
    rejected = store.reject_patch(patch["patch_id"], reviewer="liu", reason="误报")
    assert rejected["status"] == "rejected"
    assert store.active_bindings(asset="fixture:save") == {}
    assert [p["patch_id"] for p in store.list_patches(status="rejected")] == [patch["patch_id"]]
    with pytest.raises(ValueError):
        store.draft_binding_patch(asset="fixture:save", change="selector_replace",
                                  old="#save", new="#save-v2", confidence=0.8)


def test_rollback_restores_original_selector_with_audit(tmp_path):
    store = _store(tmp_path)
    patch = store.draft_binding_patch(asset="fixture:create", change="selector_replace",
                                      old="#create", new="#create-v2", confidence=0.9)
    store.approve_patch(patch["patch_id"], approver="liu")
    assert store.resolve_active("fixture:create", "#create") == "#create-v2"
    rolled = store.rollback_patch(patch["patch_id"], actor="liu", reason="回滚演练")
    assert rolled["status"] == "rolled_back"
    assert rolled["rollback"]["actor"] == "liu"
    assert rolled["rollback"]["restored_selector"] == "#create"
    assert store.resolve_active("fixture:create", "#create") == "#create"
    assert store.active_bindings(asset="fixture:create") == {}
    actions = [item["action"] for item in rolled["history"]]
    assert actions == ["draft", "approve", "rollback"]
    # 已回滚的不能再次回滚
    with pytest.raises(ValueError):
        store.rollback_patch(patch["patch_id"], actor="liu")


def test_approve_reject_rollback_unknown_patch_raises(tmp_path):
    store = _store(tmp_path)
    for action in ("approve_patch", "reject_patch", "rollback_patch"):
        kwargs = {"approver": "liu"} if action == "approve_patch" else (
            {"reviewer": "liu", "reason": "x"} if action == "reject_patch" else {"actor": "liu"})
        with pytest.raises(ValueError):
            getattr(store, action)("bp-missing", **kwargs)
    assert set(PATCH_STATUSES) == {"draft", "approved", "rejected", "rolled_back"}


def test_patch_ids_are_safe_file_names(tmp_path):
    store = _store(tmp_path)
    patch = store.draft_binding_patch(asset="oracle:total/../x", change="text_replace",
                                      old="共 10 条", new="共 20 条", confidence=0.6)
    assert "/" not in patch["patch_id"] and ".." not in patch["patch_id"]
    assert store.load_patch(patch["patch_id"])["patch_id"] == patch["patch_id"]
