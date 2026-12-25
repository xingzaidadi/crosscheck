"""P3-2: conditional 维度签认 CLI —— 写 release-evidence.yaml 并重算 manifest_hash。

锁死:
  1. 只允许签认 conditional 维度;硬维度/未知维度/非法 status/空 evidence/空签认人 → 拒绝;
  2. AI 名称作为签认人被拒绝(与 waiver 同口径);
  3. 已有 manifest_hash 与内容不一致时拒绝在被动过的清单上签认;
  4. 写回后 manifest_hash 重算且 verify_manifest 通过;--dry-run 不落盘;
  5. 签认结果被 release-gate 直接消费:dimensions.<name>.status=pass,不再 pending;
  6. CLI 注册 release-signoff 子命令并转发参数。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from core import manifest as manifest_mod
from core.release_gate import build_release_gate
from core.release_signoff import SIGNOFF_STATUSES, SignoffError, signoff_manifest
from crosscheck_app import cli as product_cli
from scripts import release_signoff as signoff_script

ROOT = Path(__file__).resolve().parent.parent


def _manifest(path: Path, *, freeze: bool = True, extra: dict | None = None) -> Path:
    data = {"feature_id": "demo-feature", "required_cases": ["demo/case-a"]}
    if extra:
        data.update(extra)
    if freeze:
        data = manifest_mod.freeze_manifest(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_signoff_writes_dimension_and_refreezes_manifest(tmp_path):
    path = _manifest(tmp_path / "release-evidence.yaml")
    before = _load(path)["manifest_hash"]

    result = signoff_manifest(
        path, "uat", status="signed", evidence="docs/uat/2026-12-report.pdf",
        signed_by="张三", note="UAT 已由业务方确认")

    after = _load(path)
    entry = after["dimensions"]["uat"]
    assert entry == {"status": "signed", "evidence": "docs/uat/2026-12-report.pdf",
                     "signed_by": "张三", "signed_at": result["entry"]["signed_at"],
                     "note": "UAT 已由业务方确认"}
    assert result["written"] is True
    assert result["manifest_hash"] != before
    assert after["manifest_hash"] == result["manifest_hash"]
    assert manifest_mod.verify_manifest(after) == []
    assert result["previous"] is None


def test_signoff_preserves_other_dimensions_and_omits_empty_note(tmp_path):
    path = _manifest(tmp_path / "release-evidence.yaml",
                     extra={"dimensions": {"non_functional": {
                         "status": "approved", "evidence": "perf-report",
                         "signed_by": "李四", "signed_at": "2026-12-01T00:00:00Z"}}})
    signoff_manifest(path, "uat", evidence="uat-report", signed_by="王五",
                     signed_at="2026-12-25T08:00:00Z")
    after = _load(path)
    assert after["dimensions"]["non_functional"]["evidence"] == "perf-report"
    uat = after["dimensions"]["uat"]
    assert uat == {"status": "signed", "evidence": "uat-report", "signed_by": "王五",
                   "signed_at": "2026-12-25T08:00:00Z"}
    assert "note" not in uat
    assert manifest_mod.verify_manifest(after) == []


def test_signoff_dry_run_does_not_write(tmp_path):
    path = _manifest(tmp_path / "release-evidence.yaml")
    raw_before = path.read_text(encoding="utf-8")
    result = signoff_manifest(path, "uat", evidence="uat-report", signed_by="张三", write=False)
    assert result["written"] is False
    assert path.read_text(encoding="utf-8") == raw_before
    assert result["manifest_hash"]


@pytest.mark.parametrize("dimension, fragment", [
    ("traceability", "硬维度"),
    ("functional", "硬维度"),
    ("no_such_dimension", "未知维度"),
])
def test_signoff_rejects_hard_or_unknown_dimension(tmp_path, dimension, fragment):
    path = _manifest(tmp_path / "release-evidence.yaml")
    with pytest.raises(SignoffError) as excinfo:
        signoff_manifest(path, dimension, evidence="e", signed_by="张三")
    assert fragment in str(excinfo.value)
    assert "dimensions" not in _load(path)


@pytest.mark.parametrize("kwargs, fragment", [
    ({"status": "pending", "evidence": "e", "signed_by": "张三"}, "status"),
    ({"status": "signed", "evidence": "  ", "signed_by": "张三"}, "evidence"),
    ({"status": "signed", "evidence": "e", "signed_by": ""}, "signed_by"),
    ({"status": "signed", "evidence": "e", "signed_by": "claude"}, "AI"),
    ({"status": "signed", "evidence": "e", "signed_by": "AI 助手"}, "AI"),
    ({"status": "signed", "evidence": "e", "signed_by": "张三",
      "signed_at": "not-a-date"}, "ISO 8601"),
])
def test_signoff_rejects_invalid_inputs(tmp_path, kwargs, fragment):
    path = _manifest(tmp_path / "release-evidence.yaml")
    with pytest.raises(SignoffError) as excinfo:
        signoff_manifest(path, "uat", **kwargs)
    assert fragment in str(excinfo.value)


def test_signoff_rejects_tampered_or_incomplete_manifest(tmp_path):
    tampered = _manifest(tmp_path / "tampered.yaml")
    data = _load(tampered)
    data["required_cases"].append("demo/case-b")  # 内容变了但 hash 还是旧的
    tampered.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(SignoffError) as excinfo:
        signoff_manifest(tampered, "uat", evidence="e", signed_by="张三")
    assert "manifest_hash" in str(excinfo.value)

    missing_cases = tmp_path / "missing.yaml"
    missing_cases.write_text(yaml.safe_dump({"feature_id": "f", "required_cases": []}),
                             encoding="utf-8")
    with pytest.raises(SignoffError) as excinfo:
        signoff_manifest(missing_cases, "uat", evidence="e", signed_by="张三")
    assert "required_cases" in str(excinfo.value)

    missing_feature = tmp_path / "no-feature.yaml"
    missing_feature.write_text(yaml.safe_dump({"required_cases": ["c1"]}), encoding="utf-8")
    with pytest.raises(SignoffError) as excinfo:
        signoff_manifest(missing_feature, "uat", evidence="e", signed_by="张三")
    assert "feature_id" in str(excinfo.value)

    with pytest.raises(SignoffError) as excinfo:
        signoff_manifest(tmp_path / "absent.yaml", "uat", evidence="e", signed_by="张三")
    assert "不存在" in str(excinfo.value)


def test_signoff_script_main_json_and_errors(tmp_path, capsys):
    path = _manifest(tmp_path / "release-evidence.yaml")
    code = signoff_script.main(["--manifest", str(path), "--dimension", "uat",
                                "--evidence", "uat-report", "--signed-by", "张三"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dimension"] == "uat" and payload["status"] == "signed"
    assert payload["written"] is True
    assert _load(path)["dimensions"]["uat"]["evidence"] == "uat-report"

    code = signoff_script.main(["--manifest", str(path), "--dimension", "functional",
                                "--evidence", "e", "--signed-by", "张三"])
    assert code == 2
    assert "硬维度" in capsys.readouterr().err

    code = signoff_script.main(["--manifest", str(path), "--dimension", "uat",
                                "--evidence", "e", "--signed-by", "claude"])
    assert code == 2
    assert "AI" in capsys.readouterr().err


def test_cli_exposes_and_forwards_release_signoff(monkeypatch):
    parser = product_cli.build_parser()
    args = parser.parse_args([
        "release-signoff", "--manifest", "m.yaml", "--dimension", "uat",
        "--evidence", "uat-report", "--signed-by", "张三", "--note", "ok", "--dry-run"])
    assert args.command == "release-signoff"
    assert args.signed_by == "张三" and args.dry_run is True

    captured = {}

    def fake_run(script, arguments):
        captured["script"] = script
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(product_cli, "_run", fake_run)
    assert product_cli.main([
        "release-signoff", "--manifest", "m.yaml", "--dimension", "uat",
        "--status", "approved", "--evidence", "uat-report", "--signed-by", "张三",
        "--note", "ok", "--signed-at", "2026-12-25T00:00:00Z", "--dry-run"]) == 0
    assert captured["script"] == "scripts/release_signoff.py"
    argv = captured["arguments"]
    assert argv[:2] == ["--manifest", "m.yaml"]
    assert "--dry-run" in argv and "--note" in argv and "--signed-by" in argv
    for pair in ("--dimension", "uat"), ("--status", "approved"), ("--evidence", "uat-report"), \
            ("--signed-by", "张三"), ("--signed-at", "2026-12-25T00:00:00Z"):
        assert list(pair) == argv[argv.index(pair[0]):argv.index(pair[0]) + 2]
    assert set(SIGNOFF_STATUSES) == {"approved", "pass", "passed", "signed"}


def test_signed_manifest_satisfies_release_gate_conditional(tmp_path):
    workspace = tmp_path / "workspace"
    suite = workspace / "suites" / "demo"
    (suite / "cases").mkdir(parents=True)
    (suite / "suite.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "suite_id": "demo", "environment": "test"}),
        encoding="utf-8")
    path = _manifest(suite / "release-evidence.yaml")
    signoff_manifest(path, "uat", evidence="docs/uat/report.pdf", signed_by="张三")

    report = build_release_gate(
        suite, workspace, repo=str(ROOT), base_ref="main",
        policy_path=ROOT / "release-policy.yaml", reviewed_by="tester")

    dims = report["dimensions"]
    assert dims["uat"]["kind"] == "conditional"
    assert dims["uat"]["status"] == "pass"
    assert dims["uat"]["evidence"] == "docs/uat/report.pdf"
    assert dims["uat"]["declaration"]["signed_by"] == "张三"
    assert "uat" not in report["conditional_pending"]
    assert "non_functional" in report["conditional_pending"]
    assert report["components"]["manifest"]["errors"] == []
