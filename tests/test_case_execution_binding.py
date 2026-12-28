"""v2 用例执行绑定:通用生成器 + 校验链(mock suite)+ CLI 入口。"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crosscheck_app.cli as cli  # noqa: E402
from core import case_execution_binding as ceb  # noqa: E402
from core.case_review import review_case  # noqa: E402
from core.case_v2 import content_hash, content_hash_matches  # noqa: E402
from core.suite_compiler import compile_case  # noqa: E402
from core.suite_dsl import score_case, source_hash  # noqa: E402
from scripts import case_bind as case_bind_script  # noqa: E402


SUITE_ID = "mock-suite-001"


# ───────────────────────── 测试夹具(mock suite) ─────────────────────────

def _write_yaml(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _mock_workspace(tmp_path: Path, connector: dict | None = None):
    workspace = tmp_path / "workspace"
    suite_dir = workspace / "suites" / SUITE_ID
    suite_dir.mkdir(parents=True, exist_ok=True)
    suite = {"schema_version": 1, "suite_id": SUITE_ID, "environment": "test"}
    if connector is not None:
        _write_yaml(suite_dir / "connector.yaml", connector)
        suite["connector"] = "connector.yaml"
    _write_yaml(suite_dir / "suite.yaml", suite)
    return workspace, suite_dir


def _oracle(proof: str = "api", oid: str = "O-001", **overrides) -> dict:
    oracle = {"id": oid, "subject": f"{proof}.value", "operator": "equals", "expected": 0,
              "proof": proof, "source": "接口返回 code=0"}
    oracle.update(overrides)
    return oracle


def _v2_draft(oracles: list[dict] | None = None, **overrides) -> dict:
    """requirement-intake 产出形态的 v2 草稿:无 suite_id / execution / cleanup。"""
    case = {
        "schema_version": 2,
        "case_id": "MOCK-CASE-001",
        "title": "mock 列表查询返回成功",
        "module": "mock",
        "risk": "read_only",
        "status": "draft",
        "traceability": {"requirements": ["REQ-001"], "rules": ["query"]},
        "intent": {"under_test": "mock 列表查询", "scenario": "positive",
                   "target_object": "mock", "target_action": "list"},
        "preconditions": [],
        "action": {"capability": "boundary_probe",
                   "inputs": {"capability": "boundary_probe", "target": "mock"}},
        "steps": [],
        "oracles": oracles if oracles is not None else [_oracle("api")],
        "business_oracles": [{
            "id": "BO-MOCK-001", "type": "object_state", "target": "${api.body.code}",
            "expect": 0, "authority": "api", "corroborate": ["db"], "strict": True,
            "status": "draft", "source": "接口返回 code=0",
            "provenance": {"generated_by": "casegen", "model": "",
                           "source_file": "intent:INT-900", "source_row": 0, "commit": "",
                           "generated_at": "2026-12-28T09:41:58", "page_profile": ""},
        }],
        "issues": [],
        "open_questions": [],
        "wait": {},
        "requirement_ref": "REQ-001",
        "origin": {"planner": "intent_planner", "intent_id": "INT-900",
                   "requirement_kind": "rule", "confidence": 0.9},
        "generator": {"name": "intent_planner", "version": 1, "status": "draft"},
        "source": {"expected": "接口返回 code=0", "requirement_ref": "REQ-001"},
        "approval": {"status": "needs_reapproval", "content_hash": "0123456789abcdef",
                     "current_hash": "stale-hash", "stale": True},
    }
    case.update(overrides)
    return case


def _bind(case: dict, tmp_path: Path, connector: dict | None = None) -> tuple[dict, dict]:
    workspace, suite_dir = _mock_workspace(tmp_path, connector)
    bundle = ceb.load_suite_bundle(suite_dir, workspace)
    return bundle, ceb.bind_case(case, bundle=bundle)


# ───────────────────────── 生成器: 原生 proof ─────────────────────────

def test_binds_api_oracle_draft_against_mock_suite_and_compiles(tmp_path):
    case = _v2_draft()
    original = copy.deepcopy(case)
    bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    assert result["errors"] == []
    bound = result["bound_case"]
    assert bound["suite_id"] == SUITE_ID
    assert bound["execution"]["mode"] == "reconcile"
    assert bound["execution"]["assertion_bindings"]["O-001"] == {
        "layer": "api", "proof": "v2_oracle", "ref": "oracle_results.O-001",
    }
    assert bound["cleanup"] == {"strategy": "none", "targets": []}
    assert bound["status"] == "ready"
    assert result["compile"]["ok"] is True
    assert result["compile"]["mode"] == "reconcile"
    assert result["compile"]["kind"] == "query"
    assert result["compile"]["required_layers"] == ["api"]
    # 入参不被修改
    assert case == original
    # 绑定后的用例可直接通过真实编译器(经人工复核后)
    accepted = review_case(bound, decision="accept", reviewer="tester")
    spec = compile_case(accepted, bundle["suite"], bundle["context"])
    assert spec.mode == "reconcile"
    assert spec.raw["assertion_ids"] == ["O-001"]
    assert spec.raw["assertion_bindings"]["O-001"]["proof"] == "v2_oracle"


def test_ui_oracle_without_steps_infers_ui_mode(tmp_path):
    case = _v2_draft(oracles=[_oracle("ui", subject="ui.text")])
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    bound = result["bound_case"]
    assert bound["execution"]["mode"] == "ui"
    assert bound["execution"]["assertion_bindings"]["O-001"] == {
        "layer": "ui", "proof": "v2_oracle", "ref": "oracle_results.O-001",
    }
    assert result["compile"]["mode"] == "ui"
    assert result["compile"]["kind"] == "query"


def test_ui_oracle_with_steps_keeps_ui_mode_and_steps(tmp_path):
    steps = [{"action": "page", "value": "/mock/list"},
             {"action": "click", "target": "查询"}]
    case = _v2_draft(oracles=[_oracle("ui", subject="ui.rows")], steps=steps)
    bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    bound = result["bound_case"]
    assert bound["steps"] == steps  # 步骤保留在 v2 顶层,由 to_legacy_execution 投影
    assert bound["execution"]["mode"] == "ui"
    assert result["compile"]["mode"] == "ui"
    accepted = review_case(bound, decision="accept", reviewer="tester")
    spec = compile_case(accepted, bundle["suite"], bundle["context"])
    assert spec.steps == steps
    assert spec.ui["page_url"] == "/mock/list"


def test_manual_oracle_binds_with_default_cleanup(tmp_path):
    case = _v2_draft(oracles=[_oracle("manual", subject="manual.review")])
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    bound = result["bound_case"]
    # manual 层不在 score_case 的 cleanup 要求内:不造空 cleanup 声明,也不应报缺口
    assert "cleanup" not in bound
    assert result["compile"]["mode"] == "ui"
    assert bound["execution"]["assertion_bindings"]["O-001"] == {
        "layer": "manual", "proof": "v2_oracle", "ref": "oracle_results.O-001",
    }
    assert result["compile"]["ok"] is True


def test_explicit_mode_is_respected(tmp_path):
    case = _v2_draft(execution={"mode": "ui"})
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    assert result["bound_case"]["execution"]["mode"] == "ui"
    assert result["compile"]["mode"] == "ui"


def test_intake_contract_keys_are_allowed_by_suite_dsl(tmp_path):
    """requirement-intake 产出的 v2 合同字段不能触发 unknown key。"""
    case = _v2_draft(
        write_risk=False, destructive_risk=False,
        data_requirements=[{"kind": "none"}],
        conditional_oracles=[{"id": "CO-001", "when": "字段存在"}],
        api_calls=[{"method": "GET", "url": "/api/mock/list"}],
        provenance={"generated_by": "casegen", "source_file": "intent:INT-900"},
        pass_policy={"type": "weighted"},
    )
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    assert not any("unknown key" in error for error in result["errors"])


def test_unknown_non_contract_keys_are_still_rejected(tmp_path):
    case = _v2_draft(x_custom_unknown_field="boom")
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is False
    assert "unknown key: x_custom_unknown_field" in " ".join(result["errors"])
    assert result["bound_case"]["status"] == "draft"


# ───────────────────────── 校验链: 输入错误 ─────────────────────────

def test_suite_id_mismatch_reports_error(tmp_path):
    case = _v2_draft(suite_id="other-suite")
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is False
    assert any("suite_id mismatch" in error for error in result["errors"])
    assert result["bound_case"]["status"] == "draft"
    assert result["bound_case"]["suite_id"] == "other-suite"


def test_matching_suite_id_is_kept(tmp_path):
    case = _v2_draft(suite_id=SUITE_ID)
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    assert result["bound_case"]["suite_id"] == SUITE_ID


def test_invalid_v2_case_reports_validation_errors(tmp_path):
    bad = _oracle("api")
    bad.pop("operator")
    case = _v2_draft(oracles=[bad])
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is False
    assert any("unsupported oracle operator" in error for error in result["errors"])
    assert result["bound_case"]["status"] == "draft"


def test_non_v2_case_is_rejected(tmp_path):
    case = {"schema_version": 1, "case_id": "legacy-1", "title": "旧格式",
            "suite_id": SUITE_ID, "status": "draft", "layers": {"required": ["api"]},
            "assertions": {"api": []}}
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is False
    assert any("not a v2 case" in error for error in result["errors"])


def test_load_suite_bundle_requires_suite_layout(tmp_path):
    loose = tmp_path / "loose-suite"
    loose.mkdir()
    _write_yaml(loose / "suite.yaml", {"schema_version": 1, "suite_id": SUITE_ID})
    with pytest.raises(ValueError, match="suites"):
        ceb.load_suite_bundle(loose)


def test_load_suite_bundle_reads_connector_hash(tmp_path):
    connector = {"schema_version": 1, "suite_id": SUITE_ID, "db": "mock_readonly"}
    workspace, suite_dir = _mock_workspace(tmp_path, connector)
    bundle = ceb.load_suite_bundle(suite_dir, workspace)
    assert bundle["suite_id"] == SUITE_ID
    assert bundle["connector_hash"] == source_hash(connector)

    workspace2, suite_dir2 = _mock_workspace(tmp_path / "plain", None)
    bundle2 = ceb.load_suite_bundle(suite_dir2, workspace2)
    assert bundle2["connector"] is None
    assert bundle2["connector_hash"] == ""


# ───────────────────────── db / connector 绑定 ─────────────────────────

def test_db_oracle_without_connector_reports_unresolved(tmp_path):
    case = _v2_draft(oracles=[_oracle("db", subject="db.demand.status")])
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is False
    joined = " ".join(result["errors"])
    assert "O-001" in joined and "db" in joined and "connector" in joined
    assert result["bound_case"]["status"] == "draft"
    # 未解析的 db oracle 不能悄悄绑定成 db/db(会被编译器拒绝的中间态)
    assert "O-001" not in result["bound_case"]["execution"].get("assertion_bindings", {})


def test_db_oracle_binds_by_index_when_connector_action_defines_db_assertions(tmp_path):
    connector = {
        "schema_version": 1,
        "suite_id": SUITE_ID,
        "db": "mock_readonly",
        "actions": {
            "boundary_probe": {
                "mode": "reconcile",
                "engine_assertions": {
                    "db": [{"id": "db-1", "sql": "select status from mock_demand where id = 1",
                            "expect": {"column": "status", "equals": "草稿"}}],
                },
            },
        },
    }
    case = _v2_draft(oracles=[_oracle("db", subject="db.demand.status")])
    _bundle, result = _bind(case, tmp_path, connector)

    assert result["ready"] is True, result["errors"]
    bound = result["bound_case"]
    assert bound["execution"]["action_ref"] == "boundary_probe"
    assert bound["execution"]["assertion_bindings"]["O-001"] == {
        "layer": "db", "proof": "db_assertion", "ref": "engine_assertions.db[0]",
    }
    assert bound["execution"]["engine_assertions"]["db"][0]["id"] == "db-1"
    assert result["compile"]["mode"] == "reconcile"
    assert result["compile"]["required_layers"] == ["db"]


def test_db_oracle_with_connector_oracle_definition_binding(tmp_path):
    connector = {
        "schema_version": 1,
        "suite_id": SUITE_ID,
        "db": "mock_readonly",
        "oracles": {
            "demand_state": {
                "engine_assertions": {
                    "db": [{"id": "db-9", "sql": "select status from mock_demand where id = 1"}],
                },
                "assertion_bindings": {
                    "O-001": {"layer": "db", "proof": "db_assertion",
                              "ref": "engine_assertions.db[0]"},
                },
            },
        },
    }
    case = _v2_draft(oracles=[_oracle("db", subject="db.demand.status")])
    _bundle, result = _bind(case, tmp_path, connector)

    assert result["ready"] is True, result["errors"]
    bound = result["bound_case"]
    assert bound["execution"]["assertion_bindings"]["O-001"]["proof"] == "db_assertion"
    assert bound["execution"]["engine_assertions"]["db"][0]["id"] == "db-9"


def test_connector_without_matching_action_clears_action_ref(tmp_path):
    connector = {
        "schema_version": 1,
        "suite_id": SUITE_ID,
        "db": "mock_readonly",
        "actions": {"some_other_action": {"mode": "reconcile",
                                          "request": {"method": "GET", "url": "/api/x"}}},
    }
    case = _v2_draft()
    _bundle, result = _bind(case, tmp_path, connector)

    assert result["ready"] is True, result["errors"]
    assert result["bound_case"]["execution"]["action_ref"] == ""


def test_connector_action_with_matching_capability_is_referenced(tmp_path):
    connector = {
        "schema_version": 1,
        "suite_id": SUITE_ID,
        "db": "mock_readonly",
        "actions": {
            "boundary_probe": {
                "mode": "reconcile",
                "request": {"method": "GET", "url": "/api/mock/list"},
            },
        },
    }
    case = _v2_draft()
    bundle, result = _bind(case, tmp_path, connector)

    assert result["ready"] is True, result["errors"]
    assert result["bound_case"]["execution"]["action_ref"] == "boundary_probe"
    assert result["bound_case"]["approval"]["connector_hash"] == bundle["connector_hash"]
    accepted = review_case(result["bound_case"], decision="accept", reviewer="tester")
    spec = compile_case(accepted, bundle["suite"], bundle["context"])
    assert spec.request == {"method": "GET", "url": "/api/mock/list"}
    assert spec.db == "mock_readonly"


def test_event_oracle_reports_unresolved_executor(tmp_path):
    case = _v2_draft(oracles=[_oracle("event", subject="event.published")])
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is False
    assert any("proof=event" in error for error in result["errors"])


# ───────────────────────── 审批失效与幂等 ─────────────────────────

def test_approval_marked_needs_reapproval_after_binding(tmp_path):
    """原审批是 human_verified 且哈希匹配原内容;绑定改了内容 → 失效可追溯。"""
    draft = _v2_draft()
    draft["approval"] = {"status": "human_verified", "reviewer": "reviewer-1",
                         "content_hash": content_hash(draft)}
    old_hash = draft["approval"]["content_hash"]
    _bundle, result = _bind(draft, tmp_path)

    assert result["ready"] is True, result["errors"]
    approval = result["bound_case"]["approval"]
    assert approval["status"] == "needs_reapproval"
    assert approval["previous_status"] == "human_verified"
    assert approval["content_hash"] == old_hash
    assert content_hash_matches(old_hash, draft) is True
    assert content_hash_matches(approval["content_hash"], result["bound_case"]) is False
    assert approval["current_hash"] != old_hash
    assert approval["stale"] is True
    assert approval["reviewer"] == "reviewer-1"
    assert result["approval"]["status"] == "needs_reapproval"
    assert result["approval"]["content_hash_matches"] is False


def test_needs_reapproval_input_gets_current_hash_refreshed(tmp_path):
    case = _v2_draft()  # approval.status == needs_reapproval, current_hash == "stale-hash"
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    approval = result["bound_case"]["approval"]
    assert approval["status"] == "needs_reapproval"
    assert approval["current_hash"] != "stale-hash"
    assert approval["content_hash"] == "0123456789abcdef"


def test_draft_approval_is_left_untouched(tmp_path):
    case = _v2_draft()
    case["approval"] = {"status": "draft"}
    _bundle, result = _bind(case, tmp_path)

    assert result["ready"] is True, result["errors"]
    assert result["bound_case"]["approval"] == {"status": "draft"}


def test_bind_is_idempotent(tmp_path):
    workspace, suite_dir = _mock_workspace(tmp_path)
    bundle = ceb.load_suite_bundle(suite_dir, workspace)
    first = ceb.bind_case(_v2_draft(), bundle=bundle)
    second = ceb.bind_case(first["bound_case"], bundle=bundle)

    assert first["ready"] is True and second["ready"] is True
    assert second["bound_case"] == first["bound_case"]

    accepted = review_case(first["bound_case"], decision="accept", reviewer="tester")
    third = ceb.bind_case(accepted, bundle=bundle)
    assert third["ready"] is True
    assert third["bound_case"] == accepted
    assert third["approval"]["content_hash_matches"] is True


# ───────────────────────── CLI: 解析与分发 ─────────────────────────

def test_cli_exposes_case_bind_and_forwards_flags(monkeypatch):
    captured = {}

    def fake_run(script, arguments):
        captured["script"] = script
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    argv = ["case-bind", "--cases", "cases-dir", "--suite", "ws/suites/s1",
            "--out-dir", "bound-dir", "--output", "report.json"]
    assert cli.dispatch(cli.build_parser().parse_args(argv)) == 0
    assert captured["script"] == "scripts/case_bind.py"
    args = captured["arguments"]
    assert args[args.index("--cases") + 1] == "cases-dir"
    assert args[args.index("--suite") + 1] == "ws/suites/s1"
    assert args[args.index("--out-dir") + 1] == "bound-dir"
    assert args[args.index("--output") + 1] == "report.json"
    assert "--write" not in args

    captured.clear()
    argv = ["case-bind", "--cases", "c.yaml", "--suite", "ws/suites/s1", "--write"]
    assert cli.dispatch(cli.build_parser().parse_args(argv)) == 0
    assert "--write" in captured["arguments"]


# ───────────────────────── CLI 脚本: 端到端 ─────────────────────────

def _write_cases_dir(tmp_path: Path, *cases: dict) -> Path:
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    for case in cases:
        _write_yaml(cases_dir / f"{case['case_id']}.yaml", case)
    return cases_dir


def test_case_bind_cli_out_dir_then_review_accept_then_compile(tmp_path, capsys):
    workspace, suite_dir = _mock_workspace(tmp_path)
    draft = _v2_draft()
    cases_dir = _write_cases_dir(tmp_path, draft)
    source_path = cases_dir / "MOCK-CASE-001.yaml"
    out_dir = tmp_path / "cases-bound"

    code = case_bind_script.main([
        "--cases", str(cases_dir), "--suite", str(suite_dir),
        "--out-dir", str(out_dir), "--json",
    ])
    assert code == 0, capsys.readouterr().err
    payload = json.loads(capsys.readouterr().out)
    assert payload["total"] == 1
    assert payload["ready"] == 1
    assert payload["cases"][0]["case_id"] == "MOCK-CASE-001"
    assert payload["cases"][0]["ready"] is True
    assert payload["written"] == [str(out_dir / "MOCK-CASE-001.yaml")]

    bound = yaml.safe_load((out_dir / "MOCK-CASE-001.yaml").read_text(encoding="utf-8"))
    assert bound["status"] == "ready"
    assert bound["suite_id"] == SUITE_ID
    # 原草稿文件保持未改动
    assert yaml.safe_load(source_path.read_text(encoding="utf-8")) == draft

    accepted = review_case(bound, decision="accept", reviewer="tester")
    bundle = ceb.load_suite_bundle(suite_dir, workspace)
    spec = compile_case(accepted, bundle["suite"], bundle["context"])
    assert spec.mode == "reconcile"
    assert spec.raw["assertion_bindings"]["O-001"]["ref"] == "oracle_results.O-001"


def test_case_bind_cli_reports_unresolved_and_exits_2(tmp_path, capsys):
    connector = {"schema_version": 1, "suite_id": SUITE_ID, "db": "mock_readonly"}
    _workspace, suite_dir = _mock_workspace(tmp_path, connector)
    cases_dir = _write_cases_dir(
        tmp_path,
        _v2_draft(),
        _v2_draft(case_id="MOCK-CASE-002",
                  oracles=[_oracle("db", oid="O-002", subject="db.demand.status")]),
    )
    out_dir = tmp_path / "cases-bound"

    code = case_bind_script.main([
        "--cases", str(cases_dir), "--suite", str(suite_dir),
        "--out-dir", str(out_dir), "--json",
    ])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["total"] == 2
    assert payload["ready"] == 1
    assert payload["failed"] == ["MOCK-CASE-002"]
    assert (out_dir / "MOCK-CASE-001.yaml").is_file()
    assert not (out_dir / "MOCK-CASE-002.yaml").exists()
    failed = next(item for item in payload["cases"] if item["case_id"] == "MOCK-CASE-002")
    assert any("db" in error for error in failed["errors"])


def test_case_bind_cli_write_updates_source_files(tmp_path, capsys):
    _workspace, suite_dir = _mock_workspace(tmp_path)
    draft = _v2_draft()
    cases_dir = _write_cases_dir(tmp_path, draft)
    source_path = cases_dir / "MOCK-CASE-001.yaml"

    code = case_bind_script.main([
        "--cases", str(source_path), "--suite", str(suite_dir), "--write", "--json",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["written"] == [str(source_path)]
    updated = yaml.safe_load(source_path.read_text(encoding="utf-8"))
    assert updated["status"] == "ready"
    assert updated["execution"]["mode"] == "reconcile"


def test_case_bind_cli_rejects_write_with_out_dir(tmp_path, capsys):
    _workspace, suite_dir = _mock_workspace(tmp_path)
    cases_dir = _write_cases_dir(tmp_path, _v2_draft())

    code = case_bind_script.main([
        "--cases", str(cases_dir), "--suite", str(suite_dir),
        "--write", "--out-dir", str(tmp_path / "out"),
    ])
    assert code == 2
    assert "不能同时" in capsys.readouterr().err


def test_case_bind_cli_missing_suite_exits_2(tmp_path, capsys):
    cases_dir = _write_cases_dir(tmp_path, _v2_draft())
    code = case_bind_script.main([
        "--cases", str(cases_dir), "--suite", str(tmp_path / "no-such-suite"),
    ])
    assert code == 2
    assert capsys.readouterr().err.strip()


def test_case_bind_cli_writes_report_file(tmp_path, capsys):
    _workspace, suite_dir = _mock_workspace(tmp_path)
    cases_dir = _write_cases_dir(tmp_path, _v2_draft())
    report_path = tmp_path / "bind-report.json"

    code = case_bind_script.main([
        "--cases", str(cases_dir), "--suite", str(suite_dir),
        "--output", str(report_path),
    ])
    assert code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["suite_id"] == SUITE_ID
    assert report["ready"] == 1
    assert report["cases"][0]["case_id"] == "MOCK-CASE-001"
    assert "bound_case" not in report["cases"][0]
    printed = capsys.readouterr().out
    assert "MOCK-CASE-001" in printed
