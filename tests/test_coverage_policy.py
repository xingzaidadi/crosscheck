"""按模块覆盖率分线:全局 70% 不能掩盖高风险模块或新模块的低覆盖。"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.coverage_policy import evaluate, load_policy  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cov(files):
    return {"files": {name: {"summary": {"num_statements": total, "covered_lines": covered}}
                      for name, (total, covered) in files.items()}}


POLICY = {
    "schema_version": 1,
    "default_min": 70,
    "modules": {"core/": 80, "core/sqlsafe.py": 100},
}


def test_passes_when_every_module_meets_its_line():
    report = evaluate(_cov({"core/a.py": (100, 85), "core/sqlsafe.py": (1, 1), "db/b.py": (10, 10)}),
                      POLICY)
    assert report["passed"] is True
    by_name = {item["name"]: item for item in report["modules"]}
    assert by_name["core/"]["min"] == 80
    assert by_name[""]["min"] == 70  # 未命名模块走默认线
    assert report["failures"] == []


def test_fails_when_module_is_below_its_line():
    report = evaluate(_cov({"core/a.py": (100, 75), "core/sqlsafe.py": (1, 1)}), POLICY)
    assert report["passed"] is False
    assert report["failures"] == [
        {"name": "core/", "actual": 75.0, "min": 80, "reason": "below_min"}
    ]


def test_longest_prefix_wins_and_is_not_double_counted():
    # sqlsafe 单独 100 线,不能被 core/ 的 80 线平均掉
    report = evaluate(_cov({"core/sqlsafe.py": (10, 9), "core/a.py": (100, 85)}), POLICY)
    by_name = {item["name"]: item for item in report["modules"]}
    assert by_name["core/sqlsafe.py"]["actual"] == 90.0
    assert by_name["core/sqlsafe.py"]["passed"] is False
    assert by_name["core/"]["statements"] == 100  # 只统计 core/a.py
    assert report["passed"] is False


def test_unmatched_module_uses_default_line_and_backslashes_are_normalized():
    report = evaluate(_cov({"new_mod\\c.py": (10, 6)}), POLICY)
    assert report["passed"] is False
    assert report["failures"][0]["name"] == ""
    assert report["failures"][0]["min"] == 70
    assert report["failures"][0]["actual"] == 60.0


def test_policy_entry_without_coverage_data_fails():
    report = evaluate(_cov({"db/b.py": (10, 10)}), POLICY)
    failures = {item["name"]: item for item in report["failures"]}
    assert failures["core/"]["reason"] == "no_coverage_data"
    assert failures["core/sqlsafe.py"]["reason"] == "no_coverage_data"


def test_zero_statement_module_is_full():
    report = evaluate(_cov({"core/__init__.py": (0, 0)}), POLICY)
    by_name = {item["name"]: item for item in report["modules"]}
    assert by_name["core/"]["actual"] == 100.0
    assert report["passed"] is False  # sqlsafe 仍无数据


def test_policy_validation_rejects_bad_values():
    with pytest.raises(ValueError):
        load_policy_from({"schema_version": 2, "default_min": 70, "modules": {}})
    with pytest.raises(ValueError):
        load_policy_from({"schema_version": 1, "default_min": 101, "modules": {}})
    with pytest.raises(ValueError):
        load_policy_from({"schema_version": 1, "default_min": 70, "modules": {"core\\": 80}})
    with pytest.raises(ValueError):
        load_policy_from({"schema_version": 1, "default_min": 70, "modules": {"$": 80}})


def test_shipped_policy_is_valid_and_covers_every_measured_package():
    policy = load_policy(os.path.join(ROOT, "tests", "fixtures", "coverage_policy.json"))
    prefixes = policy["modules"]
    for package in ("core", "adapters", "db", "scripts", "crosscheck_app"):
        assert f"{package}/" in prefixes, f"{package} 必须有独立覆盖线"
    assert policy["default_min"] >= 50


def test_cli_writes_report_and_sets_exit_code(tmp_path):
    cov_path = tmp_path / "coverage.json"
    out = tmp_path / "report.json"
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(POLICY), encoding="utf-8")
    cov_path.write_text(json.dumps(_cov({"core/a.py": (100, 75)})), encoding="utf-8")
    script = os.path.join(ROOT, "scripts", "coverage_gate.py")

    failed = subprocess.run([sys.executable, script, "--json", str(cov_path),
                             "--policy", str(policy_path), "--output", str(out)],
                            capture_output=True, text=True, encoding="utf-8")
    assert failed.returncode == 2, failed.stderr
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["passed"] is False

    cov_path.write_text(json.dumps(_cov({"core/a.py": (100, 85), "core/sqlsafe.py": (1, 1)})),
                        encoding="utf-8")
    passed = subprocess.run([sys.executable, script, "--json", str(cov_path),
                             "--policy", str(policy_path)],
                            capture_output=True, text=True, encoding="utf-8")
    assert passed.returncode == 0, passed.stdout + passed.stderr
    assert json.loads(passed.stdout)["passed"] is True


def test_cli_missing_data_file_reports_error(tmp_path):
    script = os.path.join(ROOT, "scripts", "coverage_gate.py")
    result = subprocess.run([sys.executable, script, "--json", str(tmp_path / "nope.json")],
                            capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 2
    assert "error" in json.loads(result.stdout)


def load_policy_from(data):
    from core.coverage_policy import validate_policy
    return validate_policy(data)
