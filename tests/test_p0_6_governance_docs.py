"""P0-6: 发布策略治理文档与双签留痕模板回归。"""
from __future__ import annotations

from pathlib import Path

import yaml

from core.release_policy import load_release_policy

ROOT = Path(__file__).resolve().parent.parent
GOVERNANCE_FILE = ROOT / "docs" / "RELEASE_POLICY_GOVERNANCE.md"
SIGNOFF_FILE = ROOT / "docs" / "release-policy-signoff.template.yaml"
POLICY_FILE = ROOT / "release-policy.yaml"


def _governance_text() -> str:
    return GOVERNANCE_FILE.read_text(encoding="utf-8")


def _policy() -> dict:
    return load_release_policy(POLICY_FILE)


def test_governance_doc_exists_and_contains_key_keywords():
    assert GOVERNANCE_FILE.is_file()
    text = _governance_text()
    for keyword in (
        "测试架构负责人", "发布经理", "双签", "append-only", "waiver",
        "expires_version", "1 个发布周期", "advisory_only", "基线分支",
        "policy_home", "required_signers", "policy_owner", "override",
    ):
        assert keyword in text, f"治理文档缺少关键词：{keyword}"


def test_governance_doc_has_all_required_sections():
    text = _governance_text()
    for heading in (
        "角色与责任", "责任人名单", "策略变更流程", "override / waiver 流程",
        "记录模板", "评审与复核节奏",
    ):
        assert heading in text, f"治理文档缺少小节：{heading}"
    # 责任人表格含四列且不编造真实姓名（占位为空）
    assert "当前负责人（待填）" in text
    assert "备份（待填）" in text
    assert "| 角色 | 职责 | 当前负责人（待填） | 备份（待填） |" in text


def test_governance_doc_explicitly_forbids_ai_approval():
    text = _governance_text()
    assert "AI 不得作为审批人" in text
    assert "不批准" in text
    assert "不给自己或他人发证" in text
    # 引用 release-policy.yaml 的 ai_role
    assert "owner_approval.ai_role" in text


def test_signoff_template_shape_and_pending_status():
    data = yaml.safe_load(SIGNOFF_FILE.read_text(encoding="utf-8"))
    assert data["policy_version"] == 1
    assert data["policy_file"] == "release-policy.yaml"
    assert "policy_sha256" in data and data["policy_sha256"] == ""
    assert data["status"] == "PENDING"
    assert data.get("notes", "") == ""
    assert [entry["role"] for entry in data["signers"]] == [
        "test_architecture_owner", "release_manager",
    ]
    for entry in data["signers"]:
        assert entry["name"] == ""
        assert entry["signed_at"] == ""


def test_signoff_roles_match_policy_required_signers():
    policy = _policy()
    template = yaml.safe_load(SIGNOFF_FILE.read_text(encoding="utf-8"))
    template_roles = [entry["role"] for entry in template["signers"]]
    assert template_roles == policy["owner_approval"]["required_signers"]
    assert template_roles == ["test_architecture_owner", "release_manager"]
    assert policy["owner_approval"]["ai_role"] == "advisory_only"
    assert policy["owner_approval"]["policy_home"] == "baseline-branch"
    # 模板 file/version 与 release-policy.yaml 对齐
    assert template["policy_version"] == policy["version"]
    assert template["policy_file"] == "release-policy.yaml"


def test_waiver_requires_fields_match_governance_doc():
    policy = _policy()
    requires = policy["waiver"]["requires"]
    assert requires == ["owner", "reason", "expires_version"]
    text = _governance_text()
    for field in requires:
        assert f"{field}:" in text, f"治理文档 waiver 模板缺少字段：{field}"
    assert policy["waiver"]["max_lifetime"] == "1_release_cycle"
    assert "1 个发布周期" in text
    assert policy["waiver"]["audit"] == "append_only"
    assert "append_only" in text
    # 审计保留 quality_gate._verification_stamp 原值
    assert "quality_gate._verification_stamp" in text
    assert "_verification_stamp" in text


def test_review_cadence_and_enforce_conditions_documented():
    text = _governance_text()
    assert "每发布周期复核一次" in text
    assert "2–4 周" in text or "2-4 周" in text
    assert "observe" in text
    assert "enforce" in text
    assert "误报清单" in text
    policy = _policy()
    assert policy["gate"]["mode"] == "observe"
