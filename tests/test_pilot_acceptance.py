"""试点验收（pilot）评估：v1.6 §4.7 选项 A，pilot 口径与严格 external_pass 分开。"""
from __future__ import annotations

import hashlib
import json

import pytest
import yaml

from core.pilot_acceptance import (
    PILOT_LEVEL,
    PILOT_MAX_INCONCLUSIVE_RATE,
    PILOT_MIN_CASES_PER_SYSTEM,
    PILOT_MIN_SOAK_RUNS,
    PILOT_MIN_SYSTEMS,
    PILOT_REQUIRED_LAYERS,
    assess_pilot,
    strict_external_gaps,
)
from scripts import pilot_acceptance as pilot_cli


def _report(**overrides) -> dict:
    report = {
        "verification_level": "pilot",
        "total": PILOT_MIN_CASES_PER_SYSTEM,
        "passed": PILOT_MIN_CASES_PER_SYSTEM,
        "failed": 0,
        "blocked": 0,
        "inconclusive": 0,
        "soak_runs": PILOT_MIN_SOAK_RUNS,
    }
    report.update(overrides)
    return report


def _write_manifest(tmp_path, report_overrides=None, system_overrides=None):
    """写 3 个系统各 1 份 pilot 报告的 manifest；返回 manifest 路径与报告路径。"""
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir(exist_ok=True)
    systems = []
    report_paths = {}
    for index, name in enumerate(("mod-a", "mod-b", "mod-c"), 1):
        report_path = evidence_dir / f"{name}.json"
        report = _report(**(report_overrides or {}).get(name, {}))
        report_path.write_text(json.dumps(report), encoding="utf-8")
        report_paths[name] = report_path
        entry = {
            "id": name,
            "business_domain": f"domain-{name}",
            "base_url": f"https://{name}.test.example.com",
            "auth_mode": "sso",
            "ui_kit": "TBD",
            "database": "TBD",
            "verified_layers": list(PILOT_REQUIRED_LAYERS),
            "run_report": f"evidence/{name}.json",
            "run_report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        }
        entry.update((system_overrides or {}).get(name, {}))
        systems.append(entry)
    manifest = tmp_path / "pilot-manifest.yaml"
    manifest.write_text(yaml.safe_dump({"systems": systems}, allow_unicode=True), encoding="utf-8")
    return manifest, report_paths


def test_pilot_accepts_three_pilot_reports_and_never_claims_external_pass(tmp_path):
    manifest, _ = _write_manifest(tmp_path)
    result = assess_pilot(manifest)
    assert result["passed"] is True
    assert result["errors"] == []
    assert result["verification_level"] == PILOT_LEVEL == "pilot"
    assert result["verification_level"] != "external_pass"
    assert result["systems"] == 3
    assert result["report_levels"] == ["pilot", "pilot", "pilot"]
    assert result["policy"] == {
        "policy_required": True,
        "minimum_systems": PILOT_MIN_SYSTEMS,
        "minimum_cases_per_system": PILOT_MIN_CASES_PER_SYSTEM,
        "maximum_inconclusive_rate": PILOT_MAX_INCONCLUSIVE_RATE,
        "minimum_soak_runs": PILOT_MIN_SOAK_RUNS,
    }
    # 即便 pilot 通过，也如实列出严格 external_pass 还缺的项（同 sso + 同 ui_kit）
    gaps = result["strict_external_gaps"]
    assert any("credential" in gap for gap in gaps)
    assert any("two UI implementations" in gap for gap in gaps)


def test_pilot_report_may_already_be_external_pass_level(tmp_path):
    manifest, _ = _write_manifest(
        tmp_path, report_overrides={name: {"verification_level": "external_pass"} for name in ("mod-a", "mod-b", "mod-c")}
    )
    result = assess_pilot(manifest)
    assert result["passed"] is True
    assert result["verification_level"] == "pilot"
    assert result["report_levels"] == ["external_pass"] * 3


def test_pilot_rejects_report_with_external_ready_level(tmp_path):
    manifest, _ = _write_manifest(tmp_path, report_overrides={"mod-b": {"verification_level": "external_ready"}})
    result = assess_pilot(manifest)
    assert result["passed"] is False
    assert result["verification_level"] == "external_ready"
    assert any("systems[2].run_report must declare verification_level=pilot" in e for e in result["errors"])


def test_pilot_requires_twenty_cases_per_system(tmp_path):
    manifest, _ = _write_manifest(tmp_path, report_overrides={"mod-c": {"total": 19, "passed": 19}})
    result = assess_pilot(manifest)
    assert result["passed"] is False
    assert any("systems[3].run_report requires at least 20 cases" in e for e in result["errors"])


def test_pilot_requires_five_soak_runs(tmp_path):
    manifest, _ = _write_manifest(tmp_path, report_overrides={"mod-a": {"soak_runs": 4}})
    result = assess_pilot(manifest)
    assert result["passed"] is False
    assert any("systems[1].run_report requires at least 5 soak runs" in e for e in result["errors"])


def test_pilot_rejects_inconclusive_and_failed_cases(tmp_path):
    manifest, _ = _write_manifest(
        tmp_path,
        report_overrides={
            "mod-a": {"inconclusive": 1, "passed": 19},
            "mod-b": {"failed": 1, "passed": 19},
        },
    )
    result = assess_pilot(manifest)
    assert result["passed"] is False
    errors = "\n".join(result["errors"])
    assert "systems[1].run_report inconclusive rate exceeds 0.0" in errors
    assert "systems[1].run_report does not prove all cases passed" in errors
    assert "systems[2].run_report is not a conclusive passing run" in errors


def test_pilot_rejects_partial_pass_marked_passed_true(tmp_path):
    manifest, _ = _write_manifest(tmp_path, report_overrides={"mod-a": {"passed": 18}})
    result = assess_pilot(manifest)
    assert result["passed"] is False
    assert any("does not prove all cases passed" in e for e in result["errors"])


def test_pilot_requires_ui_api_db_layers(tmp_path):
    manifest, _ = _write_manifest(tmp_path, system_overrides={"mod-b": {"verified_layers": ["ui", "api"]}})
    result = assess_pilot(manifest)
    assert result["passed"] is False
    assert any("systems[2].verified_layers must include ui/api/db" in e for e in result["errors"])


def test_pilot_rejects_hash_mismatch_and_missing_hash(tmp_path):
    manifest, report_paths = _write_manifest(
        tmp_path,
        system_overrides={
            "mod-a": {"run_report_sha256": "0" * 64},
            "mod-b": {"run_report_sha256": ""},
        },
    )
    result = assess_pilot(manifest)
    assert result["passed"] is False
    errors = "\n".join(result["errors"])
    assert "systems[1].run_report_sha256 mismatch" in errors
    assert "systems[2].run_report_sha256 is required" in errors
    assert report_paths["mod-a"].is_file()


def test_pilot_rejects_missing_report_and_path_escape(tmp_path):
    manifest, report_paths = _write_manifest(
        tmp_path,
        system_overrides={
            "mod-a": {"run_report": "evidence/missing.json"},
            "mod-b": {"run_report": "../outside.json"},
        },
    )
    result = assess_pilot(manifest)
    assert result["passed"] is False
    errors = "\n".join(result["errors"])
    assert "systems[1].run_report does not exist" in errors
    assert "systems[2].run_report escapes evidence directory" in errors


def test_pilot_requires_identity_fields(tmp_path):
    manifest, _ = _write_manifest(tmp_path, system_overrides={"mod-c": {"base_url": ""}})
    result = assess_pilot(manifest)
    assert result["passed"] is False
    assert any("systems[3].base_url is required" in e for e in result["errors"])


def test_pilot_requires_three_systems(tmp_path):
    manifest, _ = _write_manifest(tmp_path)
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["systems"] = data["systems"][:2]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = assess_pilot(manifest)
    assert result["passed"] is False
    assert result["verification_level"] == "external_ready"
    assert result["systems"] == 2
    assert result["errors"] == ["at least 3 pilot systems are required"]
    assert result["strict_external_gaps"] == []


def test_strict_external_gaps_reuses_release_policy_external_section(tmp_path):
    manifest, _ = _write_manifest(tmp_path)
    gaps = strict_external_gaps(manifest)
    text = "\n".join(gaps)
    # 严格门禁还会因为报告级别不是 external_pass 报错
    assert "must declare verification_level=external_pass" in text
    assert "credential" in text
    assert "two UI implementations" in text
    # 临时文件必须被清理
    assert list(tmp_path.glob(".*pilot-strict*")) == []


def test_pilot_cli_returns_zero_on_pass_and_one_on_gap(tmp_path, capsys):
    manifest, report_paths = _write_manifest(tmp_path)
    assert pilot_cli.main([str(manifest)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True
    assert payload["verification_level"] == "pilot"

    report = _report(total=5, passed=5)
    report_paths["mod-a"].write_text(json.dumps(report), encoding="utf-8")
    assert pilot_cli.main([str(manifest)]) == 1
    out = capsys.readouterr().out
    assert "ERROR: systems[1].run_report requires at least 20 cases" in out
    assert "GAP(external_pass):" in out
