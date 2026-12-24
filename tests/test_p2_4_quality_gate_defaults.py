"""P2-4: quality_gate 默认阈值跑通——阈值从 release-policy.yaml 投影，采集流水线按默认阈值出分。

锁死四件事:
  1. ``release_policy.quality_gate_defaults`` 的默认值 == ``release-policy.yaml`` 投影;
     缺失/非法 policy 文件时回退内置默认(== 现有 evaluate_quality_gate 签名默认)。
  2. ``scripts/quality_gate.py`` 与 ``crosscheck_app.cli`` 的 quality-gate 参数默认值
     来自同一投影,显式参数仍可覆盖;默认 mode 仍为 enforce(observe 必须显式传)。
  3. 自定义 ``--policy`` 文件时,默认阈值跟着 policy 走。
  4. 采集/执行流水线(run_suite)结束后按默认阈值自动出分落盘(observe, 不阻断)。
"""
from __future__ import annotations

import inspect
import json
import subprocess
import sys
from pathlib import Path

import yaml

from core import quality_gate, release_policy
from crosscheck_app import cli as product_cli
import run_suite
import scripts.quality_gate as quality_gate_script

ROOT = Path(__file__).resolve().parent.parent

THRESHOLD_KEYS = ("min_score", "min_maturity", "min_preparation", "min_oracle",
                  "max_inconclusive", "max_degraded_assets", "max_unhealthy_assets",
                  "max_open_handoffs")


def _minimal_suite(root: Path, suite_id: str = "demo") -> Path:
    workspace = root / "workspace"
    suite = workspace / "suites" / suite_id
    (suite / "cases").mkdir(parents=True, exist_ok=True)
    (suite / "suite.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "suite_id": suite_id, "environment": "test"}),
        encoding="utf-8")
    return suite


def _policy_with(tmp_path: Path, **thresholds) -> Path:
    policy = release_policy.load_release_policy(ROOT / release_policy.POLICY_FILENAME)
    policy["thresholds"].update(thresholds)
    path = tmp_path / "release-policy.yaml"
    path.write_text(yaml.safe_dump(policy, allow_unicode=True), encoding="utf-8")
    return path


# ── 默认阈值投影 ────────────────────────────────────────────────


def test_quality_gate_defaults_project_release_policy():
    policy = release_policy.load_release_policy(ROOT / release_policy.POLICY_FILENAME)
    mapped = release_policy.quality_gate_thresholds(policy)
    defaults = release_policy.quality_gate_defaults()
    assert defaults == mapped
    assert set(defaults) == set(THRESHOLD_KEYS)


def test_quality_gate_defaults_match_evaluate_signature():
    signature = inspect.signature(quality_gate.evaluate_quality_gate)
    defaults = release_policy.quality_gate_defaults()
    for key in THRESHOLD_KEYS:
        assert signature.parameters[key].default == defaults[key], key
    assert signature.parameters["mode"].default == "enforce"


def test_quality_gate_defaults_follow_custom_policy_file(tmp_path):
    path = _policy_with(tmp_path, min_score=88, inconclusive_max={"release": 0.0, "merge": 0.2})
    defaults = release_policy.quality_gate_defaults(path)
    assert defaults["min_score"] == 88.0
    assert defaults["max_inconclusive"] == 0.2
    release_defaults = release_policy.quality_gate_defaults(path, scope="release")
    assert release_defaults["max_inconclusive"] == 0.0


def test_quality_gate_defaults_fallback_when_policy_missing(tmp_path):
    missing = tmp_path / "no-such-policy.yaml"
    assert release_policy.quality_gate_defaults(missing) == \
        release_policy.FALLBACK_QUALITY_GATE_THRESHOLDS
    assert release_policy.quality_gate_defaults_source(missing) == "fallback"


def test_quality_gate_defaults_fallback_when_policy_invalid(tmp_path):
    path = tmp_path / "broken-policy.yaml"
    path.write_text("version: 1\nthresholds: {min_score: 0}\n", encoding="utf-8")
    assert release_policy.quality_gate_defaults(path) == \
        release_policy.FALLBACK_QUALITY_GATE_THRESHOLDS
    assert release_policy.quality_gate_defaults_source(path) == "fallback"


def test_quality_gate_defaults_source_points_to_policy_file():
    source = release_policy.quality_gate_defaults_source()
    assert source.endswith(release_policy.POLICY_FILENAME)
    assert source != "fallback"


# ── 脚本与 CLI 默认值对齐 ───────────────────────────────────────


def test_quality_gate_script_parser_uses_policy_defaults():
    args = quality_gate_script.build_parser().parse_args(["--suite", "suite"])
    defaults = release_policy.quality_gate_defaults()
    for key in THRESHOLD_KEYS:
        assert getattr(args, key) == defaults[key], key
    assert args.mode == "enforce"
    assert args.policy is None


def test_quality_gate_script_parser_aligns_with_custom_policy(tmp_path):
    path = _policy_with(tmp_path, min_score=88)
    args = quality_gate_script.build_parser(policy_path=path).parse_args(["--suite", "suite"])
    assert args.min_score == 88.0


def test_quality_gate_script_explicit_flags_override_defaults():
    args = quality_gate_script.build_parser().parse_args(
        ["--suite", "suite", "--min-score", "50", "--mode", "observe"])
    assert args.min_score == 50.0
    assert args.mode == "observe"


def test_quality_gate_cli_parser_uses_policy_defaults():
    args = product_cli.build_parser().parse_args(["quality-gate", "--suite", "suite"])
    defaults = release_policy.quality_gate_defaults()
    for key in THRESHOLD_KEYS:
        assert getattr(args, key) == defaults[key], key
    assert args.mode == "enforce"
    assert args.policy is None


def test_quality_gate_cli_forwards_policy_flag():
    args = product_cli.build_parser().parse_args(
        ["quality-gate", "--suite", "suite", "--policy", "custom-policy.yaml"])
    forwarded = product_cli._forward(args, ["policy"])
    assert forwarded == ["--policy", "custom-policy.yaml"]


# ── 端到端：默认阈值出分 ────────────────────────────────────────


def test_quality_gate_script_runs_with_default_thresholds(tmp_path):
    suite = _minimal_suite(tmp_path)
    output = tmp_path / "gate.json"
    result = subprocess.run(
        [sys.executable, "scripts/quality_gate.py", "--suite", str(suite),
         "--workspace", str(tmp_path / "workspace"), "--allow-no-run",
         "--allow-missing-capability-pack", "--output", str(output)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 2, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    defaults = release_policy.quality_gate_defaults()
    for key in THRESHOLD_KEYS:
        assert report["policy"][key] == defaults[key], key
    assert report["mode"] == "enforce"
    assert report["verification_stamp"]["verified_via"] == ["quality-gate"]


def test_quality_gate_script_policy_flag_changes_defaults(tmp_path):
    suite = _minimal_suite(tmp_path)
    path = _policy_with(tmp_path, min_score=10, max_inconclusive=1.0,
                        min_preparation=0.0, min_oracle=0.0)
    output = tmp_path / "gate.json"
    result = subprocess.run(
        [sys.executable, "scripts/quality_gate.py", "--suite", str(suite),
         "--workspace", str(tmp_path / "workspace"), "--allow-no-run",
         "--allow-missing-capability-pack", "--policy", str(path), "--mode", "observe",
         "--output", str(output)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["policy"]["min_score"] == 10.0
    assert report["mode"] == "observe"


def test_run_suite_writes_default_threshold_quality_gate(tmp_path):
    suite = _minimal_suite(tmp_path)
    workspace = tmp_path / "workspace"
    report = run_suite._write_default_quality_gate(suite, workspace)
    assert report is not None
    output = suite / "reports" / "quality_gate.json"
    assert output.is_file()
    saved = json.loads(output.read_text(encoding="utf-8"))
    defaults = release_policy.quality_gate_defaults()
    for key in THRESHOLD_KEYS:
        assert saved["policy"][key] == defaults[key], key
    assert saved["mode"] == "observe"
    assert saved["passed"] is True
    assert saved["verification_stamp"]["verified_via"] == ["run-suite"]
    assert report["suite_id"] == "demo"


def test_run_suite_default_quality_gate_never_breaks_pipeline(tmp_path):
    """缺 suite 目录等异常时返回 None,不抛异常、不影响 run_suite 退出码。"""
    report = run_suite._write_default_quality_gate(tmp_path / "missing-suite", tmp_path / "ws")
    assert report is None
