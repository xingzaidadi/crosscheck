"""P3-1: release-gate MVP —— 组装 quality_gate(显式 observe) + manifest.freeze/verify
+ review_gate + external_acceptance 现成积木，不另起哈希与验证戳体系。

锁死:
  1. release-policy.yaml 的解析优先级：显式 --policy > 基线分支(base-ref) > 工具仓默认回退；
     基线分支的 policy 权威，被测分支工作树的修改不参与判定；不可信/非法时 fail-closed。
  2. 6 个硬维度（traceability/functional/cross_layer/stability/external/evidence_integrity）
     各自从对应积木收 blocker；6 个 conditional 维度默认 pending，不阻断。
  3. 报告带 verification_stamp(verified_via=["release-gate"]) + content_hash，可 json 序列化。
  4. observe 只记 would_block 不阻断(passed True, 退出码 0)；enforce 阻断(passed False, 退出码 2)。
  5. quality_gate 必须被显式以 mode="observe" 调用；阈值取 release-policy 的 release 作用域。
  6. manifest 缺失/校验失败、external manifest 缺失/失败、partial pass、policy 不可信均有 blocker。
  7. CLI 注册 release-gate 子命令并转发参数；脚本产出 json/md。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import yaml

from core import manifest as manifest_mod
from core import release_gate, release_policy
from crosscheck_app import cli as product_cli

ROOT = Path(__file__).resolve().parent.parent

HARD = ("traceability", "functional", "cross_layer", "stability", "external",
        "evidence_integrity")
CONDITIONAL = ("business_oracle_signoff", "non_functional", "release_engineering",
               "defect_acceptance", "compatibility_resilience_migration", "uat")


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


def _write_release_manifest(path: Path, *, freeze: bool = True,
                            conditional: dict | None = None) -> Path:
    data = {"feature_id": "demo-feature", "required_cases": ["demo/case-a"]}
    if conditional is not None:
        data["dimensions"] = conditional
    if freeze:
        data = manifest_mod.freeze_manifest(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def _external_systems(base: Path, count: int = 3) -> list[dict]:
    evidence = base / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    specs = [("a", "inventory", "credential", "antd"),
             ("b", "billing", "sso", "element"),
             ("c", "hr", "manual", "plain")]
    systems = []
    for name, domain, auth, kit in specs[:count]:
        report = evidence / f"{name}.json"
        report.write_text(json.dumps({"verification_level": "external_pass", "total": 20,
                                      "passed": 20, "failed": 0, "blocked": 0,
                                      "inconclusive": 0, "soak_runs": 5}), encoding="utf-8")
        systems.append({"id": name, "business_domain": domain, "base_url": f"https://{name}.test",
                        "auth_mode": auth, "ui_kit": kit, "database": "mysql",
                        "verified_layers": ["ui", "api", "db"],
                        "run_report": f"evidence/{name}.json",
                        "run_report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()})
    return systems


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    assert result.returncode == 0, f"git {' '.join(args)} failed: {result.stderr}"
    return result.stdout


def _git_repo(root: Path, policy: dict | None = None) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "core.autocrlf", "false")
    if policy is not None:
        (repo / release_policy.POLICY_FILENAME).write_text(
            yaml.safe_dump(policy, allow_unicode=True), encoding="utf-8")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "base")
    return repo


def _types(blockers: list[dict]) -> set[str]:
    return {str(item.get("type")) for item in blockers}


def _fake_gate(monkeypatch, *, blockers: list[dict] | None = None) -> dict:
    calls: dict = {}

    def fake_build_quality_gate(suite_dir, workspace, **kwargs):
        calls["suite_dir"] = suite_dir
        calls["workspace"] = workspace
        calls["kwargs"] = kwargs
        return {
            "schema_version": 1,
            "suite_id": "demo",
            "mode": "observe",
            "skipped": False,
            "passed": True,
            "production_ready": not blockers,
            "enforced_block": False,
            "would_block": list(blockers or []),
            "maturity": {"level": "M3", "score": 88.0},
            "dimensions": {"preparation": 1.0, "oracle": 1.0, "inconclusive_rate": 0.0,
                           "has_run_evidence": True},
            "asset_health": {"counts": {"healthy": 1, "degraded": 0, "unhealthy": 0,
                                        "insufficient_data": 0}, "total": 1},
            "capability": {"coverage": 1.0, "valid": True, "missing_action_kinds": []},
            "policy": {},
            "blockers": list(blockers or []),
            "next_actions": [item.get("action", "") for item in (blockers or [])],
            "verification_stamp": {"reviewed_by": kwargs.get("reviewed_by", ""),
                                   "verified_via": ["release-gate"], "mode": "observe",
                                   "passed": True, "at": "2026-12-24T00:00:00Z",
                                   "content_hash": "sha256:deadbeef"},
        }

    monkeypatch.setattr(release_gate, "build_quality_gate", fake_build_quality_gate)
    return calls


def _full_pass_fixture(tmp_path: Path, *, conditional: dict | None = None, **policy_overrides):
    suite = _minimal_suite(tmp_path)
    _write_release_manifest(suite / "release-evidence.yaml", freeze=True, conditional=conditional)
    (suite / "external-acceptance.yaml").write_text(
        yaml.safe_dump({"systems": _external_systems(suite, 3)}, allow_unicode=True),
        encoding="utf-8")
    policy = _write_policy(tmp_path / "policy.yaml", **policy_overrides)
    workspace = tmp_path / "workspace"
    return suite, workspace, policy


# ── policy 解析：显式文件 / 基线分支 / 回退 / bad_ref ────────────


def test_resolve_policy_explicit_file(tmp_path):
    policy = _write_policy(tmp_path / "custom-policy.yaml", gate__mode="observe")
    resolved = release_gate.resolve_release_policy(repo=tmp_path, policy_path=policy)
    assert resolved["source"].startswith("file:")
    assert "custom-policy.yaml" in resolved["source"]
    assert resolved["trusted"] is True
    assert resolved["errors"] == []
    assert resolved["policy"]["gate"]["mode"] == "observe"


def test_resolve_policy_explicit_missing_file(tmp_path):
    resolved = release_gate.resolve_release_policy(repo=tmp_path,
                                                   policy_path=tmp_path / "no-such.yaml")
    assert resolved["policy"] is None
    assert resolved["trusted"] is False
    assert resolved["errors"]
    assert resolved["source"].startswith("file:")


def test_resolve_policy_invalid_reports_validation_errors(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\n", encoding="utf-8")
    resolved = release_gate.resolve_release_policy(repo=tmp_path, policy_path=bad)
    assert resolved["errors"]
    assert any("owner_approval" in error for error in resolved["errors"])
    assert resolved["trusted"] is False


def test_resolve_policy_reads_base_branch_not_worktree(tmp_path):
    base_policy = _policy_dict(gate__mode="enforce", thresholds__min_score=99)
    repo = _git_repo(tmp_path, policy=base_policy)
    _git(repo, "checkout", "-b", "feature")
    tampered = _policy_dict(gate__mode="observe", thresholds__min_score=1)
    (repo / release_policy.POLICY_FILENAME).write_text(
        yaml.safe_dump(tampered, allow_unicode=True), encoding="utf-8")
    resolved = release_gate.resolve_release_policy(repo=repo, base_ref="main")
    assert resolved["source"] == "base:main"
    assert resolved["trusted"] is True
    assert resolved["errors"] == []
    assert resolved["policy"]["gate"]["mode"] == "enforce"
    assert resolved["policy"]["thresholds"]["min_score"] == 99


def test_resolve_policy_fallback_when_base_absent_in_git_repo(tmp_path):
    repo = _git_repo(tmp_path, policy=None)
    resolved = release_gate.resolve_release_policy(repo=repo, base_ref="main")
    assert resolved["source"].startswith("worktree:")
    assert resolved["trusted"] is False
    assert resolved["policy"] is not None
    assert release_policy.validate_release_policy(resolved["policy"]) == []
    assert any("release-policy.yaml" in warning for warning in resolved["warnings"])


def test_resolve_policy_fallback_when_not_a_git_repo(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    resolved = release_gate.resolve_release_policy(repo=plain, base_ref="main")
    assert resolved["source"].startswith("worktree:")
    assert resolved["trusted"] is False
    assert resolved["policy"] is not None
    assert resolved["warnings"]


def test_resolve_policy_bad_ref_is_error(tmp_path):
    repo = _git_repo(tmp_path, policy=None)
    resolved = release_gate.resolve_release_policy(repo=repo, base_ref="no-such-ref")
    assert resolved["policy"] is None
    assert resolved["source"] == "bad_ref:no-such-ref"
    assert resolved["trusted"] is False
    assert any("no-such-ref" in error for error in resolved["errors"])


# ── fail-closed ─────────────────────────────────────────────────


def test_release_gate_fails_closed_when_policy_missing(tmp_path):
    suite = _minimal_suite(tmp_path)
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=tmp_path,
        policy_path=tmp_path / "nope.yaml")
    assert report["mode"] == "enforce"
    assert report["verdict"] == "FAIL"
    assert report["passed"] is False
    assert report["enforced_block"] is True
    assert report["blockers"]
    assert report["blockers"][0]["dimension"] == "evidence_integrity"
    assert report["blockers"][0]["type"] == "policy_invalid"
    stamp = report["verification_stamp"]
    assert stamp["verified_via"] == ["release-gate"]
    assert stamp["mode"] == "enforce"
    assert stamp["passed"] is False
    assert report["content_hash"].startswith("sha256:")


def test_release_gate_fails_closed_on_bad_base_ref(tmp_path):
    repo = _git_repo(tmp_path, policy=None)
    suite = _minimal_suite(tmp_path)
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=repo, base_ref="no-such-ref")
    assert report["verdict"] == "FAIL"
    assert report["passed"] is False
    assert report["blockers"][0]["type"] == "policy_invalid"
    assert "no-such-ref" in report["blockers"][0]["detail"]


# ── 最小 suite 集成：observe 下 FAIL 但不阻断 ────────────────────


def test_release_gate_minimal_suite_observe_reports_hard_dimension_blockers(tmp_path):
    suite = _minimal_suite(tmp_path)
    workspace = tmp_path / "workspace"
    report = release_gate.build_release_gate(suite, workspace, repo=tmp_path, base_ref="main")

    assert report["mode"] == "observe"
    assert report["verdict"] == "FAIL"
    assert report["passed"] is True
    assert report["enforced_block"] is False
    assert report["blockers"]
    assert report["would_block"] == report["blockers"]
    assert set(report["hard_failed"]) == set(HARD)

    dims = report["dimensions"]
    assert dims["traceability"]["kind"] == "hard"
    assert dims["traceability"]["status"] == "fail"
    assert "manifest_missing" in _types(dims["traceability"]["blockers"])

    functional = _types(dims["functional"]["blockers"])
    assert {"maturity_score", "maturity_level"} <= functional

    cross_layer = _types(dims["cross_layer"]["blockers"])
    assert "capability_pack_invalid" in cross_layer

    stability = _types(dims["stability"]["blockers"])
    assert {"inconclusive_rate", "run_evidence_missing"} <= stability

    assert "external_manifest_missing" in _types(dims["external"]["blockers"])
    assert "policy_untrusted" in _types(dims["evidence_integrity"]["blockers"])

    for name in CONDITIONAL:
        assert dims[name]["kind"] == "conditional"
        assert dims[name]["status"] == "pending"
    assert set(report["conditional_pending"]) == set(CONDITIONAL)

    # 顶层 blockers 扁平列表带 dimension 键
    flat_dims = {item["dimension"] for item in report["blockers"]}
    assert flat_dims == set(HARD)

    # 组装 quality_gate 时显式 observe、带工具身份
    gate = report["components"]["quality_gate"]
    assert gate["mode"] == "observe"
    assert gate["verification_stamp"]["verified_via"] == ["release-gate"]
    assert gate["verification_stamp"]["content_hash"].startswith("sha256:")

    # 校验 policy 来源回退为不可信 + warning
    assert report["policy"]["source"].startswith("worktree:")
    assert report["policy"]["trusted"] is False
    assert report["policy"]["mode"] == "observe"
    assert report["policy"]["partial_pass_allowed"] is False
    assert report["policy"]["hard_block_dimensions"] == list(HARD)
    assert report["policy"]["conditional_dimensions"] == list(CONDITIONAL)
    assert any("release-policy.yaml" in warning for warning in report["warnings"])

    # review_gate 积木原样带入（含 content_hash）
    review = report["components"]["review_gate"]
    assert review["content_hash"].startswith("sha256:")

    # 验证戳 + 报告 content_hash（不另起体系，复用 canonical_hash）
    stamp = report["verification_stamp"]
    assert stamp["verified_via"] == ["release-gate"]
    assert stamp["mode"] == "observe"
    assert stamp["passed"] is True
    assert stamp["at"].endswith("Z")
    assert stamp["content_hash"].startswith("sha256:")
    hashable = {key: value for key, value in report.items() if key != "content_hash"}
    assert report["content_hash"] == "sha256:" + manifest_mod.canonical_hash(hashable)

    json.dumps(report, ensure_ascii=False)  # 可序列化
    assert report["partial_pass_count"] == 0


def test_release_gate_enforce_blocks_minimal_suite(tmp_path):
    suite = _minimal_suite(tmp_path)
    policy = _write_policy(tmp_path / "policy.yaml", gate__mode="enforce")
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=tmp_path, policy_path=policy)
    assert report["mode"] == "enforce"
    assert report["verdict"] == "FAIL"
    assert report["passed"] is False
    assert report["enforced_block"] is True
    assert report["would_block"] == []
    assert report["verification_stamp"]["mode"] == "enforce"
    assert report["verification_stamp"]["passed"] is False
    # 显式可信 policy：不应再有 policy_untrusted
    assert "policy_untrusted" not in _types(report["dimensions"]["evidence_integrity"]["blockers"])


# ── 被测分支改 policy 无效（基线与工作树两个方向） ────────────────


def test_worktree_policy_edit_cannot_tighten_gate(tmp_path):
    repo = _git_repo(tmp_path / "a", policy=_policy_dict(gate__mode="observe"))
    _git(repo, "checkout", "-b", "feature")
    (repo / release_policy.POLICY_FILENAME).write_text(
        yaml.safe_dump(_policy_dict(gate__mode="enforce", thresholds__min_score=1),
                       allow_unicode=True), encoding="utf-8")
    suite = _minimal_suite(tmp_path / "a")
    report = release_gate.build_release_gate(
        suite, tmp_path / "a" / "workspace", repo=repo, base_ref="main")
    assert report["mode"] == "observe"
    assert report["passed"] is True
    assert report["policy"]["source"] == "base:main"
    assert report["policy"]["trusted"] is True
    assert report["policy"]["quality_gate_thresholds"]["min_score"] == 75.0


def test_worktree_policy_edit_cannot_relax_enforce_gate(tmp_path):
    repo = _git_repo(tmp_path / "b", policy=_policy_dict(gate__mode="enforce"))
    _git(repo, "checkout", "-b", "feature")
    (repo / release_policy.POLICY_FILENAME).write_text(
        yaml.safe_dump(_policy_dict(gate__mode="observe", gate__hard_block_dimensions=[]),
                       allow_unicode=True), encoding="utf-8")
    suite = _minimal_suite(tmp_path / "b")
    report = release_gate.build_release_gate(
        suite, tmp_path / "b" / "workspace", repo=repo, base_ref="main")
    assert report["mode"] == "enforce"
    assert report["passed"] is False
    assert report["enforced_block"] is True
    assert report["policy"]["source"] == "base:main"
    assert report["policy"]["trusted"] is True
    assert "policy_untrusted" not in _types(
        report["dimensions"]["evidence_integrity"]["blockers"])


# ── manifest（traceability） ────────────────────────────────────


def test_manifest_without_hash_is_frozen_in_memory(tmp_path):
    suite = _minimal_suite(tmp_path)
    manifest = suite / "release-evidence.yaml"
    _write_release_manifest(manifest, freeze=False)
    policy = _write_policy(tmp_path / "policy.yaml")
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=tmp_path, policy_path=policy)
    component = report["components"]["manifest"]
    assert component["frozen"] is True
    assert len(component["manifest_hash"]) == 64
    assert report["dimensions"]["traceability"]["status"] == "pass"
    # 原始文件不被改写
    assert "manifest_hash" not in yaml.safe_load(manifest.read_text(encoding="utf-8"))


def test_manifest_tampered_hash_fails_traceability(tmp_path):
    suite = _minimal_suite(tmp_path)
    manifest = suite / "release-evidence.yaml"
    data = manifest_mod.freeze_manifest({"feature_id": "f", "required_cases": ["c1"]})
    data["required_cases"].append("c2")  # 篡改
    manifest.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    policy = _write_policy(tmp_path / "policy.yaml")
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=tmp_path, policy_path=policy)
    component = report["components"]["manifest"]
    assert component["frozen"] is False
    assert any("mismatch" in error for error in component["errors"])
    dim = report["dimensions"]["traceability"]
    assert dim["status"] == "fail"
    assert "manifest_invalid" in _types(dim["blockers"])


# ── external_acceptance（external） ──────────────────────────────


def test_external_acceptance_uses_release_policy_and_passes(tmp_path):
    suite = _minimal_suite(tmp_path)
    external = suite / "external-acceptance.yaml"
    external.write_text(yaml.safe_dump({"systems": _external_systems(suite, 3)},
                                       allow_unicode=True), encoding="utf-8")
    policy = _write_policy(tmp_path / "policy.yaml")
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=tmp_path, policy_path=policy)
    component = report["components"]["external_acceptance"]
    assert component["present"] is True
    assert component["passed"] is True, component["errors"]
    assert component["systems"] == 3
    assert component["policy"]["minimum_systems"] == 3
    assert component["manifest_hash"]
    dim = report["dimensions"]["external"]
    assert dim["status"] == "pass"
    assert dim["blockers"] == []
    # 临时注入 policy 的文件已清理
    assert not list(suite.glob("*release-gate*"))


def test_external_acceptance_release_policy_is_authoritative(tmp_path):
    suite = _minimal_suite(tmp_path)
    external = suite / "external-acceptance.yaml"
    payload = {"policy": {"policy_required": False}, "systems": _external_systems(suite, 2)}
    external.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    policy = _write_policy(tmp_path / "policy.yaml")
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=tmp_path, policy_path=policy)
    component = report["components"]["external_acceptance"]
    assert component["passed"] is False
    assert any("at least 3" in error for error in component["errors"])
    dim = report["dimensions"]["external"]
    assert dim["status"] == "fail"
    assert "external_acceptance" in _types(dim["blockers"])


# ── partial pass（functional） ──────────────────────────────────


def test_partial_pass_is_blocked_by_policy(tmp_path):
    suite = _minimal_suite(tmp_path)
    run_dir = suite / "reports" / "runs" / "run1"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "run1", "partial": 1, "total": 1,
        "cases": [{"case_id": "c1", "verdict": "PARTIAL"}]}), encoding="utf-8")
    policy = _write_policy(tmp_path / "policy.yaml")
    report = release_gate.build_release_gate(
        suite, tmp_path / "workspace", repo=tmp_path, policy_path=policy)
    assert report["partial_pass_count"] == 1
    functional = report["dimensions"]["functional"]["blockers"]
    assert "partial_pass_not_allowed" in _types(functional)


# ── 全过路径（monkeypatch 假 quality_gate）：CONDITIONAL_PASS / PASS ──


def test_release_gate_full_hard_pass_is_conditional_pass_until_signoff(tmp_path, monkeypatch):
    calls = _fake_gate(monkeypatch)
    suite, workspace, policy = _full_pass_fixture(
        tmp_path, gate__mode="enforce",
        thresholds__min_score=80, thresholds__inconclusive_max={"release": 0.0, "merge": 0.25})
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy, reviewed_by="tester")

    assert report["mode"] == "enforce"
    assert report["verdict"] == "CONDITIONAL_PASS"
    assert report["passed"] is True
    assert report["enforced_block"] is False
    assert report["blockers"] == []
    assert report["hard_failed"] == []
    assert set(report["conditional_pending"]) == set(CONDITIONAL)
    for name in HARD:
        assert report["dimensions"][name]["status"] == "pass", name
        assert report["dimensions"][name]["blockers"] == []

    kwargs = calls["kwargs"]
    assert kwargs["mode"] == "observe"
    assert kwargs["verified_via"] == ["release-gate"]
    assert kwargs["reviewed_by"] == "tester"
    assert kwargs["min_score"] == 80.0
    assert kwargs["max_inconclusive"] == 0.0  # release 作用域，不取 merge 的 0.25
    assert kwargs["min_maturity"] == "M3"

    stamp = report["verification_stamp"]
    assert stamp["verified_via"] == ["release-gate"]
    assert stamp["mode"] == "enforce"
    assert stamp["passed"] is True
    assert stamp["reviewed_by"] == "tester"


def test_release_gate_conditional_signoff_turns_pass(tmp_path, monkeypatch):
    _fake_gate(monkeypatch)
    signoff = {name: {"status": "pass", "evidence": f"docs/{name}.md"} for name in CONDITIONAL}
    suite, workspace, policy = _full_pass_fixture(
        tmp_path / "pass", conditional=signoff, gate__mode="enforce")
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path / "pass", policy_path=policy)
    assert report["verdict"] == "PASS"
    assert report["conditional_pending"] == []
    assert report["passed"] is True
    for name in CONDITIONAL:
        assert report["dimensions"][name]["status"] == "pass"
        assert report["dimensions"][name]["evidence"]

    # 有一项仍 pending 则退回 CONDITIONAL_PASS
    partial_signoff = dict(signoff)
    partial_signoff["uat"] = {"status": "pending", "evidence": ""}
    suite2, workspace2, policy2 = _full_pass_fixture(
        tmp_path / "pending", conditional=partial_signoff, gate__mode="enforce")
    report2 = release_gate.build_release_gate(
        suite2, workspace2, repo=tmp_path / "pending", policy_path=policy2)
    assert report2["verdict"] == "CONDITIONAL_PASS"
    assert report2["conditional_pending"] == ["uat"]


def test_release_gate_quality_gate_blockers_map_to_dimensions(tmp_path, monkeypatch):
    _fake_gate(monkeypatch, blockers=[
        {"type": "maturity_score", "actual": 10.0, "required": 75.0, "action": "a1"},
        {"type": "inconclusive_rate", "actual": 0.5, "required": 0.0, "action": "a2"},
        {"type": "unhealthy_assets", "actual": 1, "required": 0, "action": "a3"},
    ])
    suite, workspace, policy = _full_pass_fixture(tmp_path, gate__mode="enforce")
    report = release_gate.build_release_gate(
        suite, workspace, repo=tmp_path, policy_path=policy)
    assert report["verdict"] == "FAIL"
    assert report["passed"] is False
    assert report["enforced_block"] is True
    assert set(report["hard_failed"]) == {"functional", "stability", "cross_layer"}
    assert "maturity_score" in _types(report["dimensions"]["functional"]["blockers"])
    assert "inconclusive_rate" in _types(report["dimensions"]["stability"]["blockers"])
    assert "unhealthy_assets" in _types(report["dimensions"]["cross_layer"]["blockers"])
    assert report["would_block"] == []


# ── 脚本与 CLI ──────────────────────────────────────────────────


def test_release_gate_script_observe_exit_zero(tmp_path):
    suite = _minimal_suite(tmp_path)
    policy = _write_policy(tmp_path / "policy.yaml", gate__mode="observe")
    output = tmp_path / "out" / "release_gate.json"
    result = subprocess.run(
        [sys.executable, "scripts/release_gate.py", "--suite", str(suite),
         "--workspace", str(tmp_path / "workspace"), "--repo", str(tmp_path),
         "--policy", str(policy), "--output", str(output), "--reviewed-by", "tester"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["mode"] == "observe"
    assert report["passed"] is True
    assert report["verdict"] == "FAIL"
    assert report["verification_stamp"]["reviewed_by"] == "tester"
    markdown = output.with_suffix(".md")
    assert markdown.is_file()
    text = markdown.read_text(encoding="utf-8")
    assert "FAIL" in text
    assert "traceability" in text
    assert "observe" in text
    summary = json.loads(result.stdout)
    assert summary["verdict"] == "FAIL"
    assert summary["mode"] == "observe"
    assert summary["passed"] is True
    assert summary["blockers"] > 0


def test_release_gate_script_enforce_exit_two(tmp_path):
    suite = _minimal_suite(tmp_path)
    policy = _write_policy(tmp_path / "policy.yaml", gate__mode="enforce")
    output = tmp_path / "gate.json"
    result = subprocess.run(
        [sys.executable, "scripts/release_gate.py", "--suite", str(suite),
         "--workspace", str(tmp_path / "workspace"), "--repo", str(tmp_path),
         "--policy", str(policy), "--output", str(output)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 2, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["mode"] == "enforce"
    assert report["passed"] is False
    assert report["enforced_block"] is True


def test_write_release_gate_and_markdown(tmp_path):
    report = {"schema_version": 1, "suite_id": "demo", "mode": "observe",
              "verdict": "CONDITIONAL_PASS", "passed": True, "blockers": [], "would_block": [],
              "conditional_pending": ["uat"], "partial_pass_count": 0,
              "dimensions": {"traceability": {"kind": "hard", "status": "pass", "blockers": []},
                             "uat": {"kind": "conditional", "status": "pending", "blockers": []}},
              "policy": {"source": "base:main", "trusted": True},
              "warnings": ["w"], "next_actions": [],
              "verification_stamp": {"verified_via": ["release-gate"], "reviewed_by": "a",
                                     "content_hash": "sha256:x"},
              "content_hash": "sha256:y"}
    target = release_gate.write_release_gate(report, tmp_path / "nested" / "release_gate.json")
    assert target.is_file()
    assert json.loads(target.read_text(encoding="utf-8"))["verdict"] == "CONDITIONAL_PASS"
    assert not list(target.parent.glob("*.tmp"))
    text = release_gate.render_markdown(report)
    assert "CONDITIONAL_PASS" in text
    assert "traceability" in text
    assert "uat" in text


def test_cli_parser_registers_release_gate_and_forwards_flags():
    args = product_cli.build_parser().parse_args(
        ["release-gate", "--suite", "s", "--workspace", "ws", "--repo", "r",
         "--base-ref", "develop", "--policy", "p.yaml", "--manifest", "m.yaml",
         "--external", "e.yaml", "--reviewed-by", "alice", "--output", "out.json"])
    assert args.command == "release-gate"
    forwarded = product_cli._forward(
        args, ["suite", "workspace", "repo", "base_ref", "policy", "manifest",
               "external", "reviewed_by", "output"])
    assert forwarded == ["--suite", "s", "--workspace", "ws", "--repo", "r",
                         "--base-ref", "develop", "--policy", "p.yaml",
                         "--manifest", "m.yaml", "--external", "e.yaml",
                         "--reviewed-by", "alice", "--output", "out.json"]


def test_cli_release_gate_defaults():
    args = product_cli.build_parser().parse_args(["release-gate", "--suite", "s"])
    assert args.workspace == "workspace"
    assert args.repo == "."
    assert args.base_ref == "main"
    assert args.policy is None
    assert args.manifest is None
    assert args.external is None
    assert args.reviewed_by == ""
