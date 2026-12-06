from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from scripts.framework_score import score_onboarding


ROOT = Path(__file__).resolve().parent.parent
# workspace/plugins/*.py 默认不执行;插件相关用例显式放行(与生产语义一致)。
_PLUGIN_ENV = {**os.environ, "VTA_ALLOW_WORKSPACE_SCRIPTS": "1"}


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
                            cwd=ROOT, env=_PLUGIN_ENV, capture_output=True, text=True, check=True)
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
    first = json.loads(subprocess.run(command, cwd=ROOT, env=_PLUGIN_ENV, capture_output=True, text=True, check=True).stdout)
    second = json.loads(subprocess.run(command, cwd=ROOT, env=_PLUGIN_ENV, capture_output=True, text=True, check=True).stdout)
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
                             "--evidence", str(evidence)], cwd=ROOT, env=_PLUGIN_ENV, capture_output=True, text=True, check=True)
    out = Path(json.loads(result.stdout)["output"])
    gaps = json.loads((out / "gap_report.json").read_text(encoding="utf-8"))
    assert not any(g["type"] == "BINDING_REVIEW_REQUIRED" for g in gaps["gaps"])


_WS_PLUGIN = '''
from core.registry import register
from core.onboard_plugins import GapDrafter

register("evidence_reader", "zz_table_list", lambda ctx: {"schema_tables": {"record_t": ["id", "amount"]}})
register("evidence_reader", "zz_broken", lambda ctx: 1 / 0)
register("gap_drafter", "zz_echo", GapDrafter(
    inputs=lambda ctx: {"seen": "v1"},
    draft=lambda ctx, inputs, gaps, cases: {"drafts": {g["gap_id"]: [{"key": "echo", "from": inputs["seen"]}]
                                                      for g in gaps}, "note": "ok"}))
'''


def test_workspace_plugins_add_evidence_and_drafts_without_touching_runner(tmp_path: Path):
    cases = tmp_path / "c.csv"
    cases.write_text("case_id,name,preconditions,steps,expected,level\n"
                     "C1,q,none,query record_t,数据库 record_t 新增一行,P1\n", encoding="utf-8")
    profile = tmp_path / "p.yaml"
    profile.write_text(yaml.safe_dump({"suite_id": "s", "db": {"readonly": "x-db"}}), encoding="utf-8")

    def onboard(workspace: Path) -> Path:
        command = [sys.executable, str(ROOT / "run_onboard.py"), "onboard", "--cases", str(cases),
                   "--profile", str(profile), "--workspace", str(workspace)]
        return Path(json.loads(subprocess.run(command, cwd=ROOT, env=_PLUGIN_ENV, capture_output=True, text=True,
                                              check=True).stdout)["output"])

    def db_binding(out: Path) -> str:
        rows = json.loads((out / "binding_candidates" / "all.json").read_text(encoding="utf-8"))
        return next(r["status"] for r in rows if r["layer"] == "db")

    plain = onboard(tmp_path / "plain")
    ws = tmp_path / "plugged"
    (ws / "plugins").mkdir(parents=True)
    (ws / "plugins" / "extra.py").write_text(_WS_PLUGIN, encoding="utf-8")
    plugged = onboard(ws)
    # 证据读取器:插件给的库表结构闭合了 db 绑定,坏插件只记报告不拖垮
    assert db_binding(plain) != "SCHEMA" and db_binding(plugged) == "SCHEMA"
    report = json.loads((plugged / "onboard_plugins.json").read_text(encoding="utf-8"))
    readers = {r["key"]: r for r in report["evidence_reader"]}
    assert readers["zz_table_list"]["contributed"] == ["schema_tables"] and "error" in readers["zz_broken"]
    # 草稿生成器:候选进模板 + 自己的产物文件,素材进输入指纹;缺口仍 pending
    artifact = json.loads((plugged / "zz_echo_drafts.json").read_text(encoding="utf-8"))
    assert artifact["status"] == "DRAFT_REQUIRES_REVIEW" and artifact["note"] == "ok" and artifact["gaps"] >= 1
    rows = yaml.safe_load((plugged / "gap_resolutions.template.yaml").read_text(encoding="utf-8"))["resolutions"]
    assert all(r["status"] == "pending" for r in rows)
    assert any(c["key"] == "echo" for r in rows for c in (r["value"] or {}).get("drafted_candidates", []))
    assert plugged.name != plain.name and onboard(ws).name == plugged.name


_NEW_EVIDENCE_PLUGIN = '''
from core.registry import register
from core.gap_rules import GapRule

# 新证据类型 "view_catalog":读取器 + 判定规则一起放进插件
register("evidence_reader", "view_catalog", lambda ctx: {"view_catalog": ["v_record_daily"]})
register("gap_rule", "db.view_catalog", GapRule(
    "binding", "db", 5, lambda ev: set(ev.get("view_catalog") or ()),
    lambda case, views: sorted(v for v in views if v in case.expected), "VIEW", 0.75))
register("gap_rule", "oracle.view_catalog", GapRule(
    "oracle", "db", 5, lambda ev: set(ev.get("view_catalog") or ()),
    lambda case, views, layer: any(v in case.expected for v in views), "VIEW"))
'''


def test_new_evidence_type_with_its_gap_rule_ships_as_one_plugin(tmp_path: Path):
    from core import registry
    from core.gap_rules import GapRule, active_rules
    # 内置规则覆盖全部现有证据类型,且按优先级排好
    assert {k for k in registry.keys("gap_rule")} >= {
        "api.probed", "api.spec", "api.contract", "ui.spec", "ui.page_model", "db.schema",
        "oracle.spec", "fixture.spec", "fixture.state_recipe"}
    assert all(isinstance(registry.resolve("gap_rule", k), GapRule) for k in registry.keys("gap_rule"))
    keys = [r.status for r, _ in active_rules("binding", {"reachable": ["/a"], "contract_endpoints": ["/a"],
                                                          "spec_endpoints": {"c": ["/a"]}})]
    assert keys == ["PROBED", "SPEC", "CONTRACT"]
    assert active_rules("binding", {}) == []

    cases = tmp_path / "c.csv"
    cases.write_text("case_id,name,preconditions,steps,expected,level\n"
                     "C1,q,none,query,数据库 v_record_daily 新增一行,P1\n", encoding="utf-8")
    profile = tmp_path / "p.yaml"
    profile.write_text(yaml.safe_dump({"suite_id": "s", "db": {"readonly": "x-db"}}), encoding="utf-8")

    def onboard(workspace: Path) -> Path:
        command = [sys.executable, str(ROOT / "run_onboard.py"), "onboard", "--cases", str(cases),
                   "--profile", str(profile), "--workspace", str(workspace)]
        return Path(json.loads(subprocess.run(command, cwd=ROOT, env=_PLUGIN_ENV, capture_output=True, text=True,
                                              check=True).stdout)["output"])

    def db_gaps(out: Path) -> list[str]:
        report = json.loads((out / "gap_report.json").read_text(encoding="utf-8"))
        return sorted(g["type"] for g in report["gaps"] if g["layer"] == "db")

    plain = onboard(tmp_path / "plain")
    assert db_gaps(plain) == ["BINDING_REVIEW_REQUIRED", "ORACLE_REVIEW_REQUIRED"]
    ws = tmp_path / "plugged"
    (ws / "plugins").mkdir(parents=True)
    (ws / "plugins" / "views.py").write_text(_NEW_EVIDENCE_PLUGIN, encoding="utf-8")
    plugged = onboard(ws)
    assert db_gaps(plugged) == []
    binding = next(r for r in json.loads((plugged / "binding_candidates" / "all.json").read_text(encoding="utf-8"))
                   if r["layer"] == "db")
    assert (binding["status"], binding["target"], binding["confidence"]) == ("VIEW", "v_record_daily", 0.75)
    oracle = next(r for r in json.loads((plugged / "oracle_plan.json").read_text(encoding="utf-8")) if r["layer"] == "db")
    assert oracle["status"] == "VIEW"
    rules = {r["key"]: r for r in json.loads((plugged / "onboard_plugins.json").read_text(encoding="utf-8"))["gap_rule"]}
    assert (rules["db.view_catalog"]["hits"], rules["oracle.view_catalog"]["hits"]) == (1, 1)
    assert onboard(ws).name == plugged.name


_BROKEN_RULE_PLUGIN = '''
from core.registry import register
from core.gap_rules import GapRule

register("gap_rule", "db.bad_prepare", GapRule("binding", "db", 1, lambda ev: 1 / 0, lambda case, p: ["x"], "BAD"))
register("gap_rule", "db.bad_match", GapRule("binding", "db", 2, lambda ev: {"on": 1},
                                             lambda case, p: [][0], "BAD"))
register("gap_rule", "oracle.bad_match", GapRule("oracle", "*", 1, lambda ev: {"on": 1},
                                                 lambda case, p, layer: {}["k"], "BAD"))
register("gap_rule", "fixture.bad_match", GapRule("fixture", "fixture", 1, lambda ev: {"on": 1},
                                                  lambda condition, consumers, p: 1 / 0))
register("gap_rule", "zz.not_a_rule", object())
'''


def test_broken_gap_rules_are_isolated_and_reported(tmp_path: Path):
    cases, profile = _write_dataset(tmp_path, "rules", "records", "/api/records")
    cases.write_text("case_id,name,preconditions,steps,expected,level\n"
                     "C1,q,existing data,call /api/records,数据库 records 新增一行,P1\n", encoding="utf-8")
    profile.write_text(yaml.safe_dump({"suite_id": "rules", "base_url": "https://example.invalid",
                                       "db": {"readonly": "rules-db"}}), encoding="utf-8")

    def onboard(workspace: Path) -> Path:
        command = [sys.executable, str(ROOT / "run_onboard.py"), "onboard", "--cases", str(cases),
                   "--profile", str(profile), "--workspace", str(workspace)]
        return Path(json.loads(subprocess.run(command, cwd=ROOT, env=_PLUGIN_ENV, capture_output=True, text=True,
                                              check=True).stdout)["output"])

    plain = onboard(tmp_path / "plain")
    ws = tmp_path / "broken"
    (ws / "plugins").mkdir(parents=True)
    (ws / "plugins" / "bad.py").write_text(_BROKEN_RULE_PLUGIN, encoding="utf-8")
    (ws / "plugins" / "syntax.py").write_text("def broken(:\n", encoding="utf-8")
    (ws / "plugins" / "half.py").write_text("from core.registry import register\n"
                                            "register('evidence_reader', 'zz_half', lambda ctx: {})\n"
                                            "raise RuntimeError('boom')\n", encoding="utf-8")
    broken = onboard(ws)
    # 坏规则当作未命中:缺口与不装插件完全一致
    for name in ("gap_report.json", "binding_candidates/all.json", "oracle_plan.json", "fixture_requirements.json"):
        assert (plain / name).read_text(encoding="utf-8") == (broken / name).read_text(encoding="utf-8"), name
    report = {r["key"]: r for r in json.loads((broken / "onboard_plugins.json").read_text(encoding="utf-8"))["gap_rule"]}
    assert report["db.bad_prepare"]["active"] is False and report["db.bad_prepare"]["errors"][0].startswith("prepare:")
    for key in ("db.bad_match", "oracle.bad_match", "fixture.bad_match"):
        assert report[key]["active"] is True and report[key]["hits"] == 0
        assert report[key]["errors"] and report[key]["errors"][0].startswith("match:"), key
    assert report["zz.not_a_rule"]["errors"] == ["not a GapRule: object"]
    # 内置规则也在报告里,无证据时不活跃
    assert report["db.schema"]["active"] is False and report["db.schema"]["errors"] == []
    # 插件文件逐个记账:加载失败的留痕,加载成功的列出登记了哪些实现
    plugins = {r["file"]: r for r in json.loads((broken / "onboard_plugins.json").read_text(encoding="utf-8"))["plugin_file"]}
    assert plugins["syntax.py"]["error"].startswith("SyntaxError") and plugins["syntax.py"]["registered"] == []
    assert "error" not in plugins["bad.py"]
    assert {"gap_rule:db.bad_prepare", "gap_rule:db.bad_match", "gap_rule:zz.not_a_rule"} <= set(plugins["bad.py"]["registered"])
    # 出错前已登记的实现照样生效,也照样列出
    assert plugins["half.py"] == {"file": "half.py", "error": "RuntimeError: boom",
                                  "registered": ["evidence_reader:zz_half"]}


def test_gap_closure_does_not_count_unreviewed_candidates():
    from scripts.framework_score import _closure
    bindings = [{"layer": "api", "status": s} for s in ("CANDIDATE", "REVIEW_REQUIRED", "CONTRACT", "REVIEWED")]
    assert _closure(bindings, [], []) == {"planned": 4, "closed": 2, "rate": 0.5}
