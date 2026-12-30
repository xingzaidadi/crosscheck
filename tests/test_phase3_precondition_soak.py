"""Phase 3 三.2:20 条 L2/L3 用例自动准备前置 × 5 轮 soak + 失败定位到 capability + 多角色。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from core.capability_contract import validate_capability_pack  # noqa: E402
from core.fixture_registry import recipe_errors  # noqa: E402
from core.precondition_soak import (  # noqa: E402
    PRECONDITION_TABLE,
    assign_roles,
    build_seed_recipe,
    seed_capability_spec,
    select_l2l3_cases,
)
from core.arsenal import Capability, plan_dependencies  # noqa: E402

import phase3_precondition_soak  # noqa: E402


def _write_case(directory: Path, case_id: str, *, preconditions=None,
                capability: str = "case.action") -> None:
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 2,
        "case_id": case_id,
        "title": f"用例 {case_id}",
        "preconditions": list(preconditions or []),
        "action": {"capability": capability},
        "steps": [{"action": "page", "target": "/"}],
    }
    (directory / f"{case_id}.yaml").write_text(
        yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")


def _write_cases(directory: Path, count: int, prefix: str = "C") -> None:
    for index in range(1, count + 1):
        _write_case(directory, f"{prefix}-{index:02d}", preconditions=["存在待测数据"])


def test_select_l2l3_cases_filters_levels_and_dedupes(tmp_path):
    d1 = tmp_path / "suite_a"
    d2 = tmp_path / "suite_b"
    _write_case(d1, "C-01", preconditions=["存在待测数据"])
    _write_case(d1, "C-02", preconditions=[])  # L1: 无前置条件
    _write_case(d2, "C-01", preconditions=["重复 case_id"])
    _write_case(d2, "C-03", preconditions=["存在待测数据"])

    cases = select_l2l3_cases([d1, d2], limit=20)
    assert [c["case_id"] for c in cases] == ["C-01", "C-03"]
    assert all(c["level"] in ("L2", "L3") for c in cases)
    assert cases[0]["capability"] == "case.action"
    assert cases[0]["source"] == "suite_a"
    assert "待测数据" in cases[0]["precondition"]
    assert [c["case_id"] for c in select_l2l3_cases([d1, d2], limit=1)] == ["C-01"]
    assert select_l2l3_cases([tmp_path / "missing"], limit=20) == []


def test_assign_roles_rotates_roles_and_keeps_source_as_system():
    cases = [{"case_id": "A", "source": "s1"}, {"case_id": "B", "source": "s1"},
             {"case_id": "C", "source": "s1"}, {"case_id": "D", "source": "s2"}]
    out = assign_roles(cases)
    assert [c["role"] for c in out] == ["operator", "approver", "auditor", "operator"]
    assert out[0]["system"] == "s1" and out[3]["system"] == "s2"
    assert "role" not in cases[0]  # 不改原输入


def test_seed_recipe_and_capability_are_contract_valid():
    case = {"case_id": "C-01", "level": "L2", "role": "operator", "capability": "case.action"}
    recipe = build_seed_recipe(case)
    assert recipe["kind"] == "db_seed"
    assert recipe["table"] == PRECONDITION_TABLE
    assert recipe_errors({"recipes": {"r": recipe}}) == []

    spec = seed_capability_spec(case)
    assert spec["capability"].startswith("precondition.")
    assert [a["type"] for a in spec["actions"]] == ["db_write", "db_verify"]
    assert validate_capability_pack({"capabilities": [spec]}) == []
    assert validate_capability_pack({"capabilities": [spec, spec]}) != []  # 重名被拒


def test_run_offline_20_cases_5_rounds_residue_zero(tmp_path):
    cases_dir = tmp_path / "cases"
    _write_cases(cases_dir, 22)
    _write_case(cases_dir, "C-L1", preconditions=[])  # L1 不应入选
    report = phase3_precondition_soak.run_offline(
        "t-soak", case_dirs=[cases_dir], limit=20, rounds=5, workspace=tmp_path)
    assert report["passed"] is True
    assert report["selected"] == 20
    assert report["soak_runs"] == 5
    assert report["executions"] == 100
    assert report["distinct_markers"] == 100
    assert report["residue_total"] == 0
    assert [r["residue_count"] for r in report["rounds"]] == [0, 0, 0, 0, 0]
    assert sum(report["levels"].values()) == 20
    assert set(report["levels"]) <= {"L2", "L3"}
    assert set(report["roles"]) == {"operator", "approver", "auditor"}
    assert sum(report["roles"].values()) == 20
    for role, bucket in report["role_summary"].items():
        assert bucket["executions"] > 0 and bucket["passed"] == bucket["executions"], role
    assert report["drill_residue"] == 0
    assert report["mode"] == "offline_sqlite_harness"
    assert report["failures"] == []


def test_failure_drill_localizes_to_capability_and_action(tmp_path):
    cases_dir = tmp_path / "cases"
    _write_cases(cases_dir, 20)
    report = phase3_precondition_soak.run_offline(
        "t-drill", case_dirs=[cases_dir], limit=20, rounds=5, workspace=tmp_path)
    drill = report["failure_localization"]
    assert drill["localized"] is True
    assert drill["capability"].startswith("precondition.")
    write = drill["db_write_rejected"]
    assert write["ok"] is False and write["localized"] is True
    assert drill["capability"] in write["error"]
    assert write["failed_action"]["index"] == 0
    assert write["failed_action"]["type"] == "db_write"
    read = drill["readback_mismatch"]
    assert read["ok"] is False and read["localized"] is True
    assert drill["capability"] in read["error"]
    assert read["failed_action"]["type"] == "db_verify"
    assert read["failed_action"]["index"] == 1
    assert report["passed"] is True


def test_script_main_writes_report_and_rejects_empty_cases(tmp_path, capsys):
    cases_dir = tmp_path / "cases"
    _write_cases(cases_dir, 4)
    out = tmp_path / "report.json"
    code = phase3_precondition_soak.main([
        "--run-id", "t-cli", "--cases-dir", str(cases_dir), "--limit", "4",
        "--rounds", "2", "--out", str(out), "--json"])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["selected"] == 4
    assert report["executions"] == 8
    assert report["passed"] is True
    assert json.loads(capsys.readouterr().out)["passed"] is True

    code = phase3_precondition_soak.main([
        "--run-id", "t-empty", "--cases-dir", str(tmp_path / "missing"),
        "--out", str(tmp_path / "never.json")])
    assert code == 2
    assert not (tmp_path / "never.json").exists()
    assert "L2/L3" in capsys.readouterr().err


def test_plan_dependencies_ignores_text_preconditions():
    caps = [Capability(capability_id="object.verify", version="1.0", kind="verify",
                       environment="test", provides={"object": "item"},
                       execution={"mode": "api", "route_ref": "r"}, evidence=["e"])]
    plan = plan_dependencies(
        {"case_id": "c", "preconditions": ["存在待测数据"], "action": {"capability": "object.verify"}},
        caps, environment="test", run_id="r1")
    assert [step["capability"] for step in plan.steps] == ["object.verify@1.0"]
