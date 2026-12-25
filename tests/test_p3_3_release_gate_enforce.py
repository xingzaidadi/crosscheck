"""P3-3: release-gate 剩余代码部分 —— waiver 自动生效 + append-only 审计留痕 + CI 接入。

锁死:
  1. waiver 按 owner/reason/expires_version 自动生效：三者必填；仅允许 conditional 维度；
     双签（test_architecture_owner + release_manager，人类、不同名、带 signed_at，AI 不得签署）；
     current_version >= expires_version 自动失效；current_version 缺失 fail-closed 不生效；
     granted_version 与 current_version 不一致（跨发布版本）需重新申请。
  2. waiver 生效只改「有效待签认集合」：原始 dimensions.status / blockers / would_block /
     verification_stamp 不被改写；dimensions[name] 追加 waived 注解；verdict_before_waiver 与
     verdict 可不同（CONDITIONAL_PASS -> PASS）。
  3. 硬维度不可 waiver；任何未通过校验的 waiver 记为 rejected，不影响 verdict。
  4. append-only 审计：release_gate_audit.jsonl 每条 JSON 一行、seq 递增、prev_hash/entry_hash
     哈希链；只追加不改写既有行；verify_audit_log 能检出改写/删行/乱序/空文件/缺文件；
     审计末行损坏时拒绝追加（fail-closed）。
  5. 脚本/CLI：--waivers/--current-version/--audit/--no-audit/--verify-audit；
     summary 带 waiver 与 audit 摘要。
  6. CI：.github/workflows/tests.yml 调用 scripts/release_gate.py 跑 examples/release-gate-smoke
     并以 --audit 落盘、上传工件、校验审计链；checkout fetch-depth 0 以便读取 origin/main。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

from core import manifest as manifest_mod
from core import release_audit, release_gate, release_policy, release_waiver
from crosscheck_app import cli as product_cli

ROOT = Path(__file__).resolve().parent.parent
CONDITIONAL = ("business_oracle_signoff", "non_functional", "release_engineering",
               "defect_acceptance", "compatibility_resilience_migration", "uat")
SIGNED_AT = "2026-12-25T00:00:00Z"


# ── fixtures ────────────────────────────────────────────────────


def _minimal_suite(root: Path, suite_id: str = "demo") -> Path:
    workspace = root / "workspace"
    suite = workspace / "suites" / suite_id
    (suite / "cases").mkdir(parents=True, exist_ok=True)
    (suite / "suite.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "suite_id": suite_id, "environment": "test"}),
        encoding="utf-8")
    return suite


def _policy_dict(**overrides):
    policy = release_policy.load_release_policy(ROOT / release_policy.POLICY_FILENAME)
    for dotted, value in overrides.items():
        section, key = dotted.split("__", 1)
        policy[section][key] = value
    return policy


def _write_policy(path: Path, **overrides) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(_policy_dict(**overrides), allow_unicode=True), encoding="utf-8")
    return path


def _write_release_manifest(path: Path, *, conditional: dict | None = None) -> Path:
    data = {"feature_id": "demo-feature", "required_cases": ["demo/case-a"]}
    if conditional is not None:
        data["dimensions"] = conditional
    data = manifest_mod.freeze_manifest(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def _fake_gate(monkeypatch, *, blockers: list[dict] | None = None) -> None:
    def fake_build_quality_gate(suite_dir, workspace, **kwargs):
        return {
            "schema_version": 1, "suite_id": "demo", "mode": "observe", "skipped": False,
            "passed": True, "production_ready": not blockers, "enforced_block": False,
            "would_block": list(blockers or []),
            "maturity": {"level": "M3", "score": 88.0},
            "dimensions": {"preparation": 1.0, "oracle": 1.0, "inconclusive_rate": 0.0,
                           "has_run_evidence": True},
            "asset_health": {"counts": {"healthy": 1, "degraded": 0, "unhealthy": 0,
                                        "insufficient_data": 0}, "total": 1},
            "capability": {"coverage": 1.0, "valid": True, "missing_action_kinds": []},
            "policy": {}, "blockers": list(blockers or []),
            "next_actions": [item.get("action", "") for item in (blockers or [])],
            "verification_stamp": {"reviewed_by": kwargs.get("reviewed_by", ""),
                                   "verified_via": ["release-gate"], "mode": "observe",
                                   "passed": True, "at": "2026-12-24T00:00:00Z",
                                   "content_hash": "sha256:deadbeef"},
        }

    monkeypatch.setattr(release_gate, "build_quality_gate", fake_build_quality_gate)


def _signer(role: str, name: str, signed_at: str = SIGNED_AT) -> dict:
    return {"role": role, "name": name, "signed_at": signed_at}


def _waiver(**overrides) -> dict:
    record = {
        "waiver_id": "WV-20261225-001",
        "owner": "张三",
        "reason": "UAT 排期延后至下个版本，风险已评估",
        "expires_version": "2027.01",
        "failed_dimensions": ["uat"],
        "created_at": "2026-12-25T00:00:00Z",
        "signers": [_signer("test_architecture_owner", "李四"),
                    _signer("release_manager", "王五")],
    }
    record.update(overrides)
    return record


def _write_waivers(path: Path, waivers: list[dict], *, current_version: str | None = "2026.12",
                   raw_text: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw_text is not None:
        path.write_text(raw_text, encoding="utf-8")
        return path
    payload: dict = {"waivers": waivers}
    if current_version is not None:
        payload["current_version"] = current_version
    path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return path


def _full_pass_fixture(tmp_path: Path, *, signoff: dict | None = None, **policy_overrides):
    """全硬维度通过 + conditional 按 signoff 声明；policy 显式文件（trusted）。"""
    suite = _minimal_suite(tmp_path)
    if signoff is None:
        signoff = {name: {"status": "pass", "evidence": f"docs/{name}.md"} for name in CONDITIONAL}
    _write_release_manifest(suite / "release-evidence.yaml", conditional=signoff)
    evidence = suite / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    specs = [("a", "inventory", "credential", "antd"),
             ("b", "billing", "sso", "element"),
             ("c", "hr", "manual", "plain")]
    systems = []
    for name, domain, auth, kit in specs:
        report = evidence / f"{name}.json"
        report.write_text(json.dumps({"verification_level": "external_pass", "total": 20,
                                      "passed": 20, "failed": 0, "blocked": 0,
                                      "inconclusive": 0, "soak_runs": 5}), encoding="utf-8")
        import hashlib
        systems.append({"id": name, "business_domain": domain, "base_url": f"https://{name}.test",
                        "auth_mode": auth, "ui_kit": kit, "database": "mysql",
                        "verified_layers": ["ui", "api", "db"],
                        "run_report": f"evidence/{name}.json",
                        "run_report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()})
    (suite / "external-acceptance.yaml").write_text(
        yaml.safe_dump({"systems": systems}, allow_unicode=True), encoding="utf-8")
    policy = _write_policy(tmp_path / "policy.yaml", **policy_overrides)
    return suite, tmp_path / "workspace", policy


def _pending_uat_signoff() -> dict:
    signoff = {name: {"status": "pass", "evidence": f"docs/{name}.md"}
               for name in CONDITIONAL if name != "uat"}
    signoff["uat"] = {"status": "pending", "evidence": ""}
    return signoff


# ── waiver 自动生效 ──────────────────────────────────────────────


def test_waiver_auto_applies_and_turns_conditional_pass_into_pass(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()])

    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)

    assert report["verdict_before_waiver"] == "CONDITIONAL_PASS"
    assert report["conditional_pending_before_waiver"] == ["uat"]
    assert report["verdict"] == "PASS"
    assert report["passed"] is True
    assert report["enforced_block"] is False
    assert report["conditional_pending"] == []
    assert report["waived_dimensions"] == ["uat"]

    # 原始判定字段不被改写：status 仍是 pending，blockers/would_block 不变
    uat = report["dimensions"]["uat"]
    assert uat["status"] == "pending"
    assert uat["waived"]["waiver_id"] == "WV-20261225-001"
    assert uat["waived"]["owner"] == "张三"
    assert uat["waived"]["expires_version"] == "2027.01"
    assert report["blockers"] == []
    assert report["would_block"] == []
    assert report["verification_stamp"]["verified_via"] == ["release-gate"]
    assert report["verification_stamp"]["passed"] is True
    assert report["content_hash"].startswith("sha256:")

    waivers = report["waivers"]
    assert waivers["present"] is True
    assert waivers["source"].endswith(release_waiver.WAIVER_FILENAME)
    assert waivers["current_version"] == "2026.12"
    assert waivers["error"] == ""
    assert waivers["rejected"] == []
    assert waivers["unused"] == []
    assert len(waivers["applied"]) == 1
    applied = waivers["applied"][0]
    assert applied["waiver_id"] == "WV-20261225-001"
    assert applied["owner"] == "张三"
    assert applied["reason"] == "UAT 排期延后至下个版本，风险已评估"
    assert applied["expires_version"] == "2027.01"
    assert applied["applied_dimensions"] == ["uat"]
    assert applied["reasons"] == []


def test_waiver_is_noop_when_file_absent(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report["verdict"] == "CONDITIONAL_PASS"
    assert report["conditional_pending"] == ["uat"]
    assert report["waived_dimensions"] == []
    assert report["waivers"]["present"] is False
    assert report["waivers"]["applied"] == []
    assert report["waivers"]["rejected"] == []
    assert "waived" not in report["dimensions"]["uat"]


def test_waiver_without_current_version_is_not_applied(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()], current_version=None)

    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)

    assert report["verdict"] == "CONDITIONAL_PASS"
    assert report["conditional_pending"] == ["uat"]
    assert report["waived_dimensions"] == []
    rejected = report["waivers"]["rejected"]
    assert len(rejected) == 1
    assert "current_version_missing" in rejected[0]["reasons"]
    assert "waived" not in report["dimensions"]["uat"]


def test_waiver_current_version_argument_overrides_waivers_file(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()], current_version="2026.12")

    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy, current_version="2027.01")

    assert report["waivers"]["current_version"] == "2027.01"
    assert report["verdict"] == "CONDITIONAL_PASS"
    assert report["waivers"]["applied"] == []
    assert any("waiver_expired" in reason
               for reason in report["waivers"]["rejected"][0]["reasons"])


def test_waiver_expired_at_or_after_expires_version(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    for current, should_apply in (("2026.12", True), ("2027.01", False), ("2027.02", False)):
        case = tmp_path / current
        suite, workspace, policy = _full_pass_fixture(
            case, signoff=_pending_uat_signoff(), gate__mode="enforce")
        _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()],
                       current_version=current)
        report = release_gate.build_release_gate(
            suite, workspace, repo=case, policy_path=policy)
        if should_apply:
            assert report["verdict"] == "PASS", current
            assert report["waived_dimensions"] == ["uat"]
        else:
            assert report["verdict"] == "CONDITIONAL_PASS", current
            assert report["waived_dimensions"] == []
            assert any("waiver_expired" in reason
                       for reason in report["waivers"]["rejected"][0]["reasons"])


def test_waiver_missing_required_fields_is_rejected(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    for field in ("owner", "reason", "expires_version"):
        case = tmp_path / field
        suite, workspace, policy = _full_pass_fixture(
            case, signoff=_pending_uat_signoff(), gate__mode="enforce")
        record = _waiver(**{field: ""})
        _write_waivers(suite / release_waiver.WAIVER_FILENAME, [record])
        report = release_gate.build_release_gate(
            suite, workspace, repo=case, policy_path=policy)
        assert report["verdict"] == "CONDITIONAL_PASS", field
        assert report["waived_dimensions"] == []
        rejected = report["waivers"]["rejected"]
        assert len(rejected) == 1
        assert f"missing_required_field:{field}" in rejected[0]["reasons"], field
        # 缺键与空串同等对待
        record2 = _waiver()
        record2.pop(field)
        _write_waivers(suite / release_waiver.WAIVER_FILENAME, [record2])
        report2 = release_gate.build_release_gate(
            suite, workspace, repo=case, policy_path=policy)
        assert f"missing_required_field:{field}" in report2["waivers"]["rejected"][0]["reasons"]


def test_waiver_requires_dual_human_signoff(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)

    def _reasons_for(record: dict) -> list[str]:
        case = tmp_path / f"case-{abs(hash(json.dumps(record, sort_keys=True, default=str)))}"
        suite, workspace, policy = _full_pass_fixture(
            case, signoff=_pending_uat_signoff(), gate__mode="enforce")
        _write_waivers(suite / release_waiver.WAIVER_FILENAME, [record])
        report = release_gate.build_release_gate(
            suite, workspace, repo=case, policy_path=policy)
        assert report["verdict"] == "CONDITIONAL_PASS"
        assert report["waived_dimensions"] == []
        assert len(report["waivers"]["rejected"]) == 1
        return report["waivers"]["rejected"][0]["reasons"]

    no_signers = _waiver()
    no_signers.pop("signers")
    assert "missing_signers" in _reasons_for(no_signers)

    one_signer = _waiver(signers=[_signer("test_architecture_owner", "李四")])
    assert "missing_signer:release_manager" in _reasons_for(one_signer)

    unsigned = _waiver(signers=[_signer("test_architecture_owner", "李四"),
                                _signer("release_manager", "王五", signed_at="")])
    assert "signer_missing_signed_at:release_manager" in _reasons_for(unsigned)

    no_name = _waiver(signers=[_signer("test_architecture_owner", ""),
                               _signer("release_manager", "王五")])
    assert "signer_missing_name:test_architecture_owner" in _reasons_for(no_name)

    same_name = _waiver(signers=[_signer("test_architecture_owner", "李四"),
                                 _signer("release_manager", "李四")])
    assert "duplicate_signer" in _reasons_for(same_name)

    ai_signer = _waiver(signers=[_signer("test_architecture_owner", "Claude"),
                                 _signer("release_manager", "王五")])
    assert any(reason.startswith("ai_signer_forbidden") for reason in _reasons_for(ai_signer))

    ai_owner = _waiver(owner="AI助手")
    assert any(reason.startswith("ai_owner_forbidden") for reason in _reasons_for(ai_owner))


def test_waiver_cannot_target_hard_dimension_or_unknown_dimension(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME,
                   [_waiver(failed_dimensions=["external", "uat"])])
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report["verdict"] == "CONDITIONAL_PASS"
    assert report["conditional_pending"] == ["uat"]  # 整条 waiver 被拒，不部分生效
    assert report["waived_dimensions"] == []
    reasons = report["waivers"]["rejected"][0]["reasons"]
    assert "hard_dimension_not_waivable:external" in reasons

    _write_waivers(suite / release_waiver.WAIVER_FILENAME,
                   [_waiver(failed_dimensions=["nope"])])
    report2 = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report2["verdict"] == "CONDITIONAL_PASS"
    assert "unknown_dimension:nope" in report2["waivers"]["rejected"][0]["reasons"]

    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver(failed_dimensions=[])])
    report3 = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert "no_target_dimensions" in report3["waivers"]["rejected"][0]["reasons"]

    _write_waivers(suite / release_waiver.WAIVER_FILENAME,
                   [_waiver(scope="hard", failed_dimensions=["uat"])])
    report4 = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert any(reason.startswith("invalid_scope") for reason in
               report4["waivers"]["rejected"][0]["reasons"])


def test_waiver_granted_version_must_match_current_release(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME,
                   [_waiver(granted_version="2026.11")], current_version="2026.12")
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report["verdict"] == "CONDITIONAL_PASS"
    assert any(reason.startswith("waiver_cross_release_version")
               for reason in report["waivers"]["rejected"][0]["reasons"])

    _write_waivers(suite / release_waiver.WAIVER_FILENAME,
                   [_waiver(granted_version="2026.12")], current_version="2026.12")
    report2 = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report2["verdict"] == "PASS"
    assert report2["waived_dimensions"] == ["uat"]


def test_waiver_for_already_passed_dimension_is_unused(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(tmp_path, gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()])
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report["verdict_before_waiver"] == "PASS"
    assert report["verdict"] == "PASS"
    assert report["waived_dimensions"] == []
    assert report["waivers"]["applied"] == []
    assert report["waivers"]["rejected"] == []
    assert len(report["waivers"]["unused"]) == 1
    assert report["waivers"]["unused"][0]["reasons"] == ["already_passed"]
    assert "waived" not in report["dimensions"]["uat"]


def test_waiver_does_not_mask_hard_blockers(tmp_path, monkeypatch):
    _fake_gate(monkeypatch, blockers=[
        {"type": "maturity_score", "actual": 10.0, "required": 75.0, "action": "a1"},
    ])
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="observe")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()])
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report["mode"] == "observe"
    assert report["verdict_before_waiver"] == "FAIL"
    assert report["verdict"] == "FAIL"
    assert report["hard_failed"] == ["functional"]
    assert report["waived_dimensions"] == ["uat"]
    assert report["conditional_pending"] == []
    assert "maturity_score" in {item["type"] for item in report["blockers"]}
    assert report["would_block"] == report["blockers"]  # waiver 不碰硬维度阻塞项
    assert report["passed"] is True  # observe 不阻断
    assert report["dimensions"]["functional"]["status"] == "fail"


def test_waiver_file_invalid_yaml_is_ignored_with_warning(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [], raw_text="waivers: [\n")
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report["verdict"] == "CONDITIONAL_PASS"
    assert report["waived_dimensions"] == []
    assert report["waivers"]["error"]
    assert any("release-waivers.yaml" in warning or "waiver" in warning.lower()
               for warning in report["warnings"])


def test_waiver_record_leaked_reason_codes_are_stable(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    bad = _waiver(owner="", signers=[], expires_version="2027.01")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [bad])
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    reasons = set(report["waivers"]["rejected"][0]["reasons"])
    assert {"missing_required_field:owner", "missing_signers"} <= reasons


def test_waiver_markdown_section_lists_waived_dimensions(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()])
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    text = release_gate.render_markdown(report)
    assert "CONDITIONAL_PASS" in text and "PASS" in text
    assert "WV-20261225-001" in text
    assert "uat" in text


def test_version_compare_handles_numeric_segments():
    assert release_waiver.compare_versions("2026.12", "2027.01") < 0
    assert release_waiver.compare_versions("2027.01", "2027.01") == 0
    assert release_waiver.compare_versions("1.10", "1.9") > 0
    assert release_waiver.compare_versions("v2026.12", "2027.01") < 0
    assert release_waiver.compare_versions("2026.12", "v2026.12") == 0
    assert release_waiver.is_expired("2027.01", "2027.01") is True
    assert release_waiver.is_expired("2027.01", "2026.12") is False


# ── append-only 审计 ───────────────────────────────────────────


def _sample_report(tmp_path: Path, monkeypatch) -> dict:
    _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, signoff=_pending_uat_signoff(), gate__mode="enforce")
    _write_waivers(suite / release_waiver.WAIVER_FILENAME, [_waiver()])
    return release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy, reviewed_by="tester")


def test_append_release_audit_creates_hash_chained_entry(tmp_path, monkeypatch):
    report = _sample_report(tmp_path, monkeypatch)
    log = tmp_path / "audit" / release_audit.AUDIT_FILENAME

    entry = release_audit.append_release_audit(report, log)

    assert log.is_file()
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert entry["schema_version"] == 1
    assert entry["seq"] == 1
    assert entry["prev_hash"] == release_audit.GENESIS
    assert entry["entry_hash"].startswith("sha256:")
    assert entry["at"].endswith("Z")
    assert entry["suite_id"] == "demo"
    assert entry["verdict"] == "PASS"
    assert entry["verdict_before_waiver"] == "CONDITIONAL_PASS"
    assert entry["mode"] == "enforce"
    assert entry["passed"] is True
    assert entry["waived_dimensions"] == ["uat"]
    assert entry["waivers_applied"][0]["waiver_id"] == "WV-20261225-001"
    assert entry["waivers_applied"][0]["owner"] == "张三"
    assert entry["waivers_applied"][0]["expires_version"] == "2027.01"
    assert entry["waivers_rejected"] == []
    assert entry["report_content_hash"] == report["content_hash"]
    assert entry["verification_stamp"] == report["verification_stamp"]
    assert entry["policy_source"].endswith("policy.yaml")
    assert entry["policy_trusted"] is True
    # 行内容与返回值一致，entry_hash 覆盖除 entry_hash 外的全部字段
    assert json.loads(lines[0]) == entry
    payload = {key: value for key, value in entry.items() if key != "entry_hash"}
    assert entry["entry_hash"] == "sha256:" + manifest_mod.canonical_hash(payload)


def test_append_release_audit_is_append_only_and_chains(tmp_path, monkeypatch):
    report = _sample_report(tmp_path, monkeypatch)
    log = tmp_path / "audit.jsonl"

    first = release_audit.append_release_audit(report, log)
    before = log.read_bytes()
    second = release_audit.append_release_audit(report, log)
    after = log.read_bytes()

    assert after.startswith(before)  # 既有字节原样保留，只追加
    lines = after.decode("utf-8").splitlines()
    assert len(lines) == 2
    assert second["seq"] == 2
    assert second["prev_hash"] == first["entry_hash"]
    assert release_audit.read_audit_log(log) == [first, second]

    verified = release_audit.verify_audit_log(log)
    assert verified["ok"] is True
    assert verified["entries"] == 2
    assert verified["errors"] == []
    assert verified["last_hash"] == second["entry_hash"]


def test_verify_audit_log_detects_tamper_deletion_and_reorder(tmp_path, monkeypatch):
    report = _sample_report(tmp_path, monkeypatch)
    log = tmp_path / "audit.jsonl"
    for _ in range(3):
        release_audit.append_release_audit(report, log)
    original_lines = log.read_text(encoding="utf-8").splitlines()
    assert release_audit.verify_audit_log(log)["ok"] is True

    # 改写第 2 条
    tampered = list(original_lines)
    entry = json.loads(tampered[1])
    entry["verdict"] = "FAIL"
    tampered[1] = json.dumps(entry, ensure_ascii=False)
    log.write_text("\n".join(tampered) + "\n", encoding="utf-8")
    result = release_audit.verify_audit_log(log)
    assert result["ok"] is False
    assert any("entry_hash" in error for error in result["errors"])

    # 删除第 2 条
    log.write_text("\n".join([original_lines[0], original_lines[2]]) + "\n", encoding="utf-8")
    result = release_audit.verify_audit_log(log)
    assert result["ok"] is False
    assert result["errors"]

    # 调换第 2、3 条
    log.write_text("\n".join([original_lines[0], original_lines[2], original_lines[1]]) + "\n",
                   encoding="utf-8")
    result = release_audit.verify_audit_log(log)
    assert result["ok"] is False

    # 缺失与空文件
    missing = release_audit.verify_audit_log(tmp_path / "nope.jsonl")
    assert missing["ok"] is False and missing["entries"] == 0
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    result = release_audit.verify_audit_log(empty)
    assert result["ok"] is False
    assert result["entries"] == 0


def test_append_release_audit_refuses_corrupt_tail(tmp_path, monkeypatch):
    report = _sample_report(tmp_path, monkeypatch)
    log = tmp_path / "audit.jsonl"
    release_audit.append_release_audit(report, log)
    with log.open("a", encoding="utf-8") as handle:
        handle.write("not-json\n")
    try:
        release_audit.append_release_audit(report, log)
    except ValueError as exc:
        assert "审计" in str(exc) or "audit" in str(exc).lower()
    else:  # pragma: no cover - 不应到达
        raise AssertionError("末行损坏时应拒绝追加，不得静默破坏哈希链")
    # 损坏后日志仍只有原来的两条
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2


# ── 脚本与 CLI ──────────────────────────────────────────────────


def test_release_gate_script_appends_audit_and_verify_flag(tmp_path):
    suite = _minimal_suite(tmp_path)
    policy = _write_policy(tmp_path / "policy.yaml", gate__mode="observe")
    output = tmp_path / "out" / "release_gate.json"
    audit = tmp_path / "out" / release_audit.AUDIT_FILENAME
    cmd = [sys.executable, "scripts/release_gate.py", "--suite", str(suite),
           "--workspace", str(tmp_path / "workspace"), "--repo", str(tmp_path),
           "--policy", str(policy), "--output", str(output), "--audit", str(audit),
           "--reviewed-by", "tester"]
    first = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    assert first.returncode == 0, first.stderr
    summary = json.loads(first.stdout)
    assert summary["audit"]["seq"] == 1
    assert summary["audit"]["path"] == str(audit)
    assert summary["audit"]["entry_hash"].startswith("sha256:")
    assert summary["audit_verified"] is True
    report = json.loads(output.read_text(encoding="utf-8"))
    entries = release_audit.read_audit_log(audit)
    assert len(entries) == 1
    assert entries[0]["report_content_hash"] == report["content_hash"]
    assert entries[0]["verification_stamp"] == report["verification_stamp"]

    second = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    assert second.returncode == 0, second.stderr
    summary2 = json.loads(second.stdout)
    assert summary2["audit"]["seq"] == 2
    assert len(release_audit.read_audit_log(audit)) == 2
    verify = subprocess.run(
        [sys.executable, "scripts/release_gate.py", "--verify-audit", str(audit)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert verify.returncode == 0, verify.stderr
    verdict = json.loads(verify.stdout)
    assert verdict["ok"] is True
    assert verdict["entries"] == 2

    # 篡改后 --verify-audit 返回非 0
    lines = audit.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["passed"] = False
    lines[0] = json.dumps(tampered, ensure_ascii=False)
    audit.write_text("\n".join(lines) + "\n", encoding="utf-8")
    bad = subprocess.run(
        [sys.executable, "scripts/release_gate.py", "--verify-audit", str(audit)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert bad.returncode == 1
    assert json.loads(bad.stdout)["ok"] is False


def test_release_gate_script_no_audit_skips_audit_file(tmp_path):
    suite = _minimal_suite(tmp_path)
    policy = _write_policy(tmp_path / "policy.yaml", gate__mode="observe")
    output = tmp_path / "out" / "release_gate.json"
    audit = tmp_path / "out" / release_audit.AUDIT_FILENAME
    result = subprocess.run(
        [sys.executable, "scripts/release_gate.py", "--suite", str(suite),
         "--workspace", str(tmp_path / "workspace"), "--repo", str(tmp_path),
         "--policy", str(policy), "--output", str(output), "--no-audit"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
    assert not audit.exists()
    summary = json.loads(result.stdout)
    assert summary["audit"] is None


def test_release_gate_script_accepts_waivers_and_current_version_flags(tmp_path):
    suite = _minimal_suite(tmp_path)
    policy = _write_policy(tmp_path / "policy.yaml", gate__mode="observe")
    waivers = _write_waivers(tmp_path / release_waiver.WAIVER_FILENAME, [_waiver()],
                             current_version="2026.12")
    output = tmp_path / "out" / "release_gate.json"
    audit = tmp_path / "out" / release_audit.AUDIT_FILENAME
    result = subprocess.run(
        [sys.executable, "scripts/release_gate.py", "--suite", str(suite),
         "--workspace", str(tmp_path / "workspace"), "--repo", str(tmp_path),
         "--policy", str(policy), "--waivers", str(waivers),
         "--current-version", "2026.12", "--output", str(output),
         "--audit", str(audit)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["waivers"]["present"] is True
    assert report["waivers"]["current_version"] == "2026.12"
    assert report["waivers"]["rejected"] == []
    summary = json.loads(result.stdout)
    # 最小 suite 不含 manifest，conditional 均 pending：waiver 可对 pending 的 uat 自动生效
    assert summary["waivers_applied"] == 1
    assert summary["waivers_rejected"] == 0
    assert report["waived_dimensions"] == ["uat"]


def test_cli_parser_forwards_new_release_gate_flags():
    args = product_cli.build_parser().parse_args([
        "release-gate", "--suite", "s", "--waivers", "w.yaml",
        "--current-version", "2026.12", "--audit", "a.jsonl",
        "--verify-audit", "v.jsonl", "--no-audit"])
    assert args.command == "release-gate"
    assert args.waivers == "w.yaml"
    assert args.current_version == "2026.12"
    assert args.audit == "a.jsonl"
    assert args.verify_audit == "v.jsonl"
    assert args.no_audit is True
    forwarded = product_cli._forward(
        args, ["suite", "waivers", "current_version", "audit", "verify_audit", "no_audit"])
    assert forwarded == ["--suite", "s", "--waivers", "w.yaml",
                         "--current-version", "2026.12", "--audit", "a.jsonl",
                         "--verify-audit", "v.jsonl", "--no-audit"]


# ── CI 接入 ─────────────────────────────────────────────────────


def _workflow() -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text(
        encoding="utf-8"))


def test_ci_workflow_runs_release_gate_with_audit_and_artifacts():
    workflow = _workflow()
    job = workflow["jobs"]["offline-tests"]
    steps = job["steps"]

    # checkout 需要拿到基线分支 origin/main（release-gate 从基线分支读 release-policy.yaml）
    checkout = next(step for step in steps if str(step.get("uses", "")).startswith("actions/checkout"))
    assert checkout.get("with", {}).get("fetch-depth") == 0

    run_text = "\n".join(str(step.get("run") or "") for step in steps)
    assert "scripts/release_gate.py" in run_text
    assert "--suite examples/release-gate-smoke" in run_text
    assert "--base-ref origin/main" in run_text
    assert "--audit release-gate-out/release_gate_audit.jsonl" in run_text
    assert "--verify-audit release-gate-out/release_gate_audit.jsonl" in run_text

    uploads = [step for step in steps if str(step.get("uses", "")).startswith(
        "actions/upload-artifact")]
    release_gate_upload = next(
        step for step in uploads if "release-gate-out" in str(step.get("with", {}).get("path", "")))
    paths = str(release_gate_upload["with"]["path"])
    assert "release-gate-out/release_gate.json" in paths
    assert "release-gate-out/release_gate.md" in paths
    assert "release-gate-out/release_gate_audit.jsonl" in paths
    assert release_gate_upload.get("if") == "always()"

    # release-gate 步骤排在 release-policy 已由基线读取之后即可；它不应依赖网络/浏览器
    gate_step = next(step for step in steps if "scripts/release_gate.py" in str(step.get("run") or ""))
    assert "--no-audit" not in str(gate_step["run"])


def test_ci_smoke_suite_fixture_exists_and_is_marked_as_smoke():
    suite_dir = ROOT / "examples" / "release-gate-smoke"
    suite_yaml = suite_dir / "suite.yaml"
    assert suite_yaml.is_file()
    data = yaml.safe_load(suite_yaml.read_text(encoding="utf-8"))
    assert data["suite_id"] == "release-gate-smoke"
    readme = (suite_dir / "README.md").read_text(encoding="utf-8")
    assert "observe" in readme
    assert "不代表" in readme or "smoke" in readme.lower()
    # 冒烟 fixture 不得伪造外部验收/发布证据
    assert not (suite_dir / "external-acceptance.yaml").exists()
    assert not (suite_dir / "release-evidence.yaml").exists()
