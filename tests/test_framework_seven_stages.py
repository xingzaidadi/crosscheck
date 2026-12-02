from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

from scripts.framework_score import score_onboarding


ROOT = Path(__file__).resolve().parent.parent


def _write_dataset(root: Path, name: str, table: str, endpoint: str) -> tuple[Path, Path]:
    cases = root / f"{name}.csv"
    cases.write_text("case_id,name,preconditions,steps,expected,level\n"
                     f"C1,{name} query,existing data,call {endpoint},row in {table},P1\n", encoding="utf-8")
    profile = root / f"{name}.yaml"
    profile.write_text(yaml.safe_dump({
        "suite_id": name,
        "base_url": "https://example.invalid",
        "db": {"readonly": f"{name}-db"},
        "bindings": {"api": [endpoint], "db": [table]},
        "oracles": {"api": "response", "db": "row"},
        "fixture_recipes": {"existing data": "database_seed"},
    }), encoding="utf-8")
    return cases, profile


def _run(root: Path, name: str, table: str, endpoint: str) -> Path:
    cases, profile = _write_dataset(root, name, table, endpoint)
    workspace = root / f"ws-{name}"
    result = subprocess.run([sys.executable, str(ROOT / "run_onboard.py"), "onboard", "--cases", str(cases),
                             "--profile", str(profile), "--workspace", str(workspace)],
                            cwd=ROOT, capture_output=True, text=True, check=True)
    payload = json.loads(result.stdout)
    return Path(payload["output"])


def test_two_systems_share_output_schema_and_dual_score(tmp_path: Path):
    first = _run(tmp_path, "alpha", "record_a", "/api/a")
    second = _run(tmp_path, "beta", "record_b", "/api/b")
    names_a = sorted(path.relative_to(first).as_posix() for path in first.rglob("*") if path.is_file())
    names_b = sorted(path.relative_to(second).as_posix() for path in second.rglob("*") if path.is_file())
    assert names_a == names_b
    assert score_onboarding(first)["framework_score"] == score_onboarding(second)["framework_score"]


def test_boundary_audit_derives_terms_from_workspace(tmp_path: Path):
    from scripts.framework_boundary_audit import audit as boundary_audit, derive_terms
    ws = tmp_path / "workspace"
    (ws / "profiles").mkdir(parents=True)
    (ws / "knowledge_base" / "contracts").mkdir(parents=True)
    (ws / "profiles" / "shop.yaml").write_text(yaml.safe_dump({
        "site": "acmeshop", "base_url": "https://acmehost.test.example.cn",
        "db": {"readonly": "acme_orders"}, "defaults": {"table": "order_line", "feature": "订单中心"}}),
        encoding="utf-8")
    (ws / "knowledge_base" / "contracts" / "c.json").write_text(
        json.dumps([{"path": "/ordersvc/api/v1/list"}]), encoding="utf-8")
    terms = derive_terms(ws)
    assert {"acmeshop", "acmehost", "acme_orders", "order_line", "订单中心", "ordersvc"} <= set(terms)
    assert "api" not in terms and "test" not in terms
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "clean.py").write_text("x = 1\n", encoding="utf-8")
    clean = boundary_audit(tmp_path, workspace="workspace")
    assert clean["passed"] and clean["terms"]["derived"] >= 6
    # 换一套 workspace 就能抓到新业务词,无需改静态词表
    (tmp_path / "core" / "leak.py").write_text("URL = '/ordersvc/api/v1/list'\n", encoding="utf-8")
    leaked = boundary_audit(tmp_path, workspace="workspace")
    assert not leaked["passed"]
    assert leaked["business_word_hits"][0]["source"] == "contracts/c.json"
    # 通用类别词可经豁免清单放行,且豁免可审计
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    (tmp_path / "tests" / "fixtures" / "generic_terms.txt").write_text("ordersvc\t测试豁免\n", encoding="utf-8")
    exempt = boundary_audit(tmp_path, workspace="workspace")
    assert exempt["passed"] and exempt["exempted"] == {"ordersvc": "测试豁免"}


def test_framework_score_dimensions_are_measured_and_falsifiable(tmp_path: Path):
    from scripts.cross_system_onboarding import compare
    from scripts.framework_boundary_audit import audit as boundary_audit
    first = _run(tmp_path, "alpha", "record_a", "/api/a")
    second = _run(tmp_path, "beta", "record_b", "/api/b")
    base = score_onboarding(first)
    assert set(base["framework_dimensions"]) == {"completeness", "gap_closure", "migration",
                                                 "determinism", "boundary"}
    # 未实测的迁移/边界不给分,并显式列出
    assert base["framework_dimensions"]["migration"] == 0.0
    assert set(base["unmeasured"]) >= {"migration"}
    assert 0.0 <= base["gap_closure"]["rate"] <= 1.0 and base["gap_closure"]["planned"] > 0
    # 实测迁移通过后该项得分
    compare(first, second)
    (first / "framework_boundary_audit.json").write_text(
        json.dumps({**boundary_audit(ROOT), "passed": True}), encoding="utf-8")
    measured = score_onboarding(first)
    assert measured["framework_dimensions"]["migration"] == 1.0
    assert measured["framework_dimensions"]["boundary"] == 1.0
    assert measured["unmeasured"] == []
    # 每一项都能被证伪
    audit_path = first / "audit.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    audit_path.write_text(json.dumps({**audit, "deterministic": False}), encoding="utf-8")
    assert score_onboarding(first)["framework_dimensions"]["determinism"] == 0.0
    (first / "framework_boundary_audit.json").write_text(json.dumps({"passed": False, "checked": []}), encoding="utf-8")
    assert score_onboarding(first)["framework_dimensions"]["boundary"] == 0.0
    oracle_path = first / "oracle_plan.json"
    oracles = json.loads(oracle_path.read_text(encoding="utf-8"))
    oracle_path.write_text(json.dumps([{**o, "status": "REVIEW_REQUIRED"} for o in oracles]), encoding="utf-8")
    assert score_onboarding(first)["gap_closure"]["closed"] < measured["gap_closure"]["closed"]
    oracle_path.write_text("[]", encoding="utf-8")
    assert score_onboarding(first)["framework_dimensions"]["completeness"] < 1.0


def test_same_input_has_same_onboarding_id(tmp_path: Path):
    cases, profile = _write_dataset(tmp_path, "stable", "records", "/api/records")
    command = [sys.executable, str(ROOT / "run_onboard.py"), "onboard", "--cases", str(cases),
               "--profile", str(profile), "--workspace", str(tmp_path / "workspace")]
    first = json.loads(subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout)
    second = json.loads(subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout)
    assert first["onboarding_id"] == second["onboarding_id"]


def test_cross_system_compare_is_measured(tmp_path: Path):
    from scripts.cross_system_onboarding import compare
    first = _run(tmp_path, "alpha", "record_a", "/api/a")
    second = _run(tmp_path, "beta", "record_b", "/api/b")
    pending = json.loads((first / "cross_system_report.json").read_text(encoding="utf-8"))
    assert pending["status"] == "PENDING_COMPARE" and pending["passed"] is False
    result = compare(first, second)
    assert result["status"] == "COMPARED"
    assert result["passed"] is True
    assert result["checks"]["same_core"] and result["checks"]["systems_distinct"]
    assert len(result["systems"]) == 2 and "gap_types" in result["systems"][0]
    again = compare(first, first)
    assert again["checks"]["systems_distinct"] is False
    assert again["passed"] is False


def test_scan_writes_evidence_consumed_by_onboard(tmp_path: Path, monkeypatch):
    import run_onboard
    from argparse import Namespace
    ws = tmp_path / "ws"
    ws.mkdir()
    fake = {"known": {"site": "demo", "probe": {"rows": [{"endpoint": "/demo/api/items/list", "reachable": True}],
                                                 "reachable": ["/demo/api/items/list"], "host": "https://demo.invalid"}}}
    monkeypatch.setattr(run_onboard, "scan_all", lambda *a, **k: fake)
    args = Namespace(url="https://demo.invalid", site="demo", code_path=None, db=None, context="",
                     session=None, workspace=str(ws), no_write=True, cases=None, readiness_out=None,
                     evidence_out=None)
    run_onboard.cmd_scan(args)
    evidence = ws / "evidence-demo.json"
    assert evidence.exists()
    payload = json.loads(evidence.read_text(encoding="utf-8"))
    assert payload["reachable"] == ["/demo/api/items/list"]

    # onboard consumes that evidence file and closes the binding gap
    cases, profile = _write_dataset(tmp_path, "demo", "items", "/demo/api/items/list")
    cases.write_text("case_id,name,preconditions,steps,expected,level\n"
                     "C1,demo query,none,call GET /demo/api/items/list,row,P1\n", encoding="utf-8")
    result = subprocess.run([sys.executable, str(ROOT / "run_onboard.py"), "onboard", "--cases", str(cases),
                             "--profile", str(profile), "--workspace", str(tmp_path / "ob"),
                             "--evidence", str(evidence)], cwd=ROOT, capture_output=True, text=True, check=True)
    out = Path(json.loads(result.stdout)["output"])
    gaps = json.loads((out / "gap_report.json").read_text(encoding="utf-8"))
    assert not any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in gaps["gaps"])
