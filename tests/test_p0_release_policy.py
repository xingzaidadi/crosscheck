"""P0-2/P0-4/P0-5: release-policy.yaml 口径统一、external_acceptance policy_required 单测。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from core.quality_gate import evaluate_quality_gate
from core.release_policy import (POLICY_FILENAME, load_release_policy, quality_gate_thresholds,
                                 validate_release_policy)
from scripts.external_acceptance import assess

ROOT = Path(__file__).resolve().parent.parent

TERMINAL_STATES = ("PASSED", "FAILED", "INCONCLUSIVE", "BLOCKED", "NEEDS_INPUT",
                   "AUTH_REQUIRED", "AUTH_UNCERTAIN", "ENV_ERROR")


def _valid_systems(tmp_path: Path, count: int = 3) -> list[dict]:
    evidence = tmp_path / "evidence"
    evidence.mkdir(exist_ok=True)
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


def test_release_policy_file_matches_plan():
    policy = load_release_policy(ROOT / POLICY_FILENAME)
    assert validate_release_policy(policy) == []
    assert policy["version"] == 1
    approval = policy["owner_approval"]
    assert approval["required_signers"] == ["test_architecture_owner", "release_manager"]
    assert approval["ai_role"] == "advisory_only"
    assert approval["policy_home"] == "baseline-branch"
    gate = policy["gate"]
    assert gate["mode"] == "observe"
    assert gate["hard_block_dimensions"] == ["traceability", "functional", "cross_layer",
                                             "stability", "external", "evidence_integrity"]
    assert gate["conditional_dimensions"] == ["business_oracle_signoff", "non_functional",
                                              "release_engineering", "defect_acceptance",
                                              "compatibility_resilience_migration", "uat"]
    assert gate["partial_pass_allowed"] is False
    thresholds = policy["thresholds"]
    assert thresholds["strict_ratio_min"] == 0.9
    assert thresholds["every_expectation_needs_strict"] is True
    assert thresholds["weak_assertions"] == "info_only"
    assert thresholds["inconclusive_max"] == {"release": 0.0, "merge": 0.10}
    assert thresholds["min_score"] == 75
    assert thresholds["min_maturity"] == "M3"
    assert thresholds["min_preparation"] == 1.0
    assert thresholds["min_oracle"] == 1.0
    assert thresholds["max_degraded_assets"] == 0
    assert thresholds["max_unhealthy_assets"] == 0
    assert thresholds["max_open_handoffs"] == 0


def test_skipped_mapping_covers_all_terminal_states():
    policy = load_release_policy(ROOT / POLICY_FILENAME)
    mapping = policy["skipped_mapping"]
    assert set(mapping) == set(TERMINAL_STATES)
    assert mapping["PASSED"] == {"skipped": False, "blocker": False}
    assert mapping["FAILED"] == {"skipped": False, "blocker": True}
    assert mapping["INCONCLUSIVE"] == {"skipped": False, "blocker": True}
    for state in TERMINAL_STATES[3:]:
        assert mapping[state] == {"skipped": True, "blocker": True}, state


def test_waiver_external_and_scorecard_sections():
    policy = load_release_policy(ROOT / POLICY_FILENAME)
    assert policy["waiver"] == {"requires": ["owner", "reason", "expires_version"],
                                "max_lifetime": "1_release_cycle", "audit": "append_only"}
    external = policy["external"]
    assert external["policy_required"] is True
    assert external["minimum_systems"] == 3
    assert external["minimum_cases_per_system"] == 20
    assert external["maximum_inconclusive_rate"] == 0
    assert external["minimum_soak_runs"] == 5
    assert external["verified_layers"] == ["ui", "api", "db"]
    assert external["require_run_report_sha256"] is True
    assert external["require_distinct_business_domains"] == 3
    assert external["auth_modes"] == {"credential_min": 1, "sso_or_mfa_or_manual_min": 1}
    assert external["min_ui_kits"] == 2
    assert policy["scorecard"] == {"pinned_file": ".mico/scorecard_.json",
                                   "pinned_sha256": "REQUIRED"}


def test_validate_release_policy_reports_missing_sections():
    errors = validate_release_policy({"version": 1})
    joined = " ".join(errors)
    for section in ("owner_approval", "gate", "thresholds", "skipped_mapping", "waiver",
                    "external", "scorecard"):
        assert section in joined


def test_quality_gate_defaults_aligned_with_policy():
    policy = load_release_policy(ROOT / POLICY_FILENAME)
    mapped = quality_gate_thresholds(policy)
    gate = evaluate_quality_gate({}, {}, mode="off")
    for key in ("min_score", "min_maturity", "min_preparation", "min_oracle", "max_inconclusive",
                "max_degraded_assets", "max_unhealthy_assets", "max_open_handoffs"):
        assert gate["policy"][key] == mapped[key], key


def test_external_acceptance_missing_policy_section_must_fail(tmp_path: Path):
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(yaml.safe_dump({"systems": _valid_systems(tmp_path)}), encoding="utf-8")
    result = assess(manifest)
    assert result["passed"] is False
    assert any("policy" in error for error in result["errors"])


def test_external_acceptance_empty_policy_must_fail(tmp_path: Path):
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(yaml.safe_dump({"policy": {}, "systems": _valid_systems(tmp_path)}),
                        encoding="utf-8")
    result = assess(manifest)
    assert result["passed"] is False
    assert any("policy" in error for error in result["errors"])


def test_external_acceptance_with_policy_passes_for_three_systems(tmp_path: Path):
    manifest = tmp_path / "manifest.yaml"
    payload = {"policy": {"policy_required": True, "minimum_systems": 3,
                          "minimum_cases_per_system": 20, "maximum_inconclusive_rate": 0,
                          "minimum_soak_runs": 5},
               "systems": _valid_systems(tmp_path)}
    manifest.write_text(yaml.safe_dump(payload), encoding="utf-8")
    result = assess(manifest)
    assert result["passed"] is True, result["errors"]
    assert result["policy"]["minimum_systems"] == 3


def test_external_acceptance_lenient_only_when_explicitly_disabled(tmp_path: Path):
    manifest = tmp_path / "manifest.yaml"
    payload = {"policy": {"policy_required": False}, "systems": _valid_systems(tmp_path, 2)}
    manifest.write_text(yaml.safe_dump(payload), encoding="utf-8")
    result = assess(manifest)
    assert result["errors"] == []
    assert result["passed"] is True
    assert result["policy"]["minimum_systems"] == 2


def test_example_yaml_and_docs_aligned():
    example = yaml.safe_load((ROOT / "docs" / "external-acceptance.example.yaml").read_text(encoding="utf-8"))
    assert example["policy"]["maximum_inconclusive_rate"] == 0
    assert example["policy"]["policy_required"] is True
    assert len(example["systems"]) == 3
    checklist = (ROOT / "docs" / "RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
    assert "三个真实系统" in checklist
    assert "两个真实系统" not in checklist
    script = (ROOT / "scripts" / "external_acceptance.py").read_text(encoding="utf-8")
    assert "three real" in script
    assert "两个真实系统" not in script
