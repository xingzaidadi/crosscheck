"""Phase 1 需求端 CLI 与脚本:requirement intake --llm --draft / clarification / scenario。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import crosscheck_app.cli as cli
from core import intent_planner as ip
from core import llm_requirement as lr
from core import requirement_model as rm
from core import scenario_taxonomy as st
from core.case_v2 import validate_v2
from core.clarification_loop import ClarificationLoop
from core.knowledge import KnowledgeBase
from scripts import clarification_loop as cli_clr
from scripts import requirement_intake as ri
from scripts import scenario_taxonomy as cli_sc

PRD = """# 订单管理

## 5.2 订单列表
- 角色：销售员，在「订单列表」页面中应展示订单编号
- 在「订单列表」页面中应展示订单金额
- 销售员可以查看自己的订单
- 订单状态：草稿，审批中，已完成
- 点击作废按钮后订单状态变更为已作废
- 若金额超过阈值则需要经理审批
- 订单编号必填，最大长度 20
- 优先级枚举值：普通、加急

## 7. 权限说明
- 审核员不能删除订单
"""

LLM_CANDIDATE = {
    "text": "角色：销售员，在「订单列表」页面中应展示订单编号",
    "kind": "rule",
    "source_quote": "角色：销售员，在「订单列表」页面中应展示订单编号",
    "entities": ["订单编号"],
    "rules": ["must_show"],
    "constraints": [],
    "confidence": 0.82,
}

LLM_NEW = {
    "text": "订单列表应支持按订单状态筛选",
    "kind": "rule",
    "source_quote": "订单状态：草稿，审批中，已完成",
    "entities": ["订单状态"],
    "rules": ["must_filter"],
    "constraints": [],
    "confidence": 0.71,
}


def _write_prd(tmp_path) -> str:
    path = tmp_path / "prd.md"
    path.write_text(PRD, encoding="utf-8")
    return str(path)


def _model():
    return rm.extract_items(PRD, source_type="prd", module="order")


def _write_model(tmp_path) -> str:
    target = rm.write_model(_model(), tmp_path / "model.json")
    return str(target)


def _write_cases(tmp_path) -> str:
    planned = ip.plan_cases(_model(), module="order")
    target = tmp_path / "cases" / "planned.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(planned["cases"], allow_unicode=True, sort_keys=False),
                      encoding="utf-8")
    return str(target)


# ───────────────────────── CLI 解析与转发 ─────────────────────────
def _capture(monkeypatch, argv):
    captured = {}

    def fake_run(script, arguments):
        captured["script"] = script
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    code = cli.dispatch(cli.build_parser().parse_args(argv))
    return code, captured


def test_cli_exposes_phase1_command_groups():
    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    assert {"requirement", "clarification", "scenario", "requirement-intake"} <= set(action.choices)
    req = next(a for a in action.choices["requirement"]._actions if a.dest == "requirement_command")
    assert set(req.choices) == {"intake"}
    clr = next(a for a in action.choices["clarification"]._actions
               if a.dest == "clarification_command")
    assert set(clr.choices) == {"detect", "list", "export", "answer", "accept", "reject"}
    sc = next(a for a in action.choices["scenario"]._actions if a.dest == "scenario_command")
    assert set(sc.choices) == {"plan", "matrix", "boundary", "select", "override", "schedule",
                               "compile", "state-model"}


def test_cli_requirement_intake_forwards_llm_draft_flags(monkeypatch):
    code, captured = _capture(monkeypatch, [
        "requirement-intake", "--prd", "p.md", "--llm", "--llm-config", "llm.yaml",
        "--draft", "--workspace", "ws", "--store", "st", "--knowledge-root", "kb",
        "--out", "od", "--json"])
    assert code == 0
    assert captured["script"] == "scripts/requirement_intake.py"
    args = captured["arguments"]
    for token in (["--prd", "p.md"], ["--llm"], ["--llm-config", "llm.yaml"], ["--draft"],
                  ["--workspace", "ws"], ["--store", "st"], ["--knowledge-root", "kb"],
                  ["--out", "od"], ["--json"]):
        assert token == args[args.index(token[0]):args.index(token[0]) + len(token)]


def test_cli_requirement_group_intake_dispatch(monkeypatch):
    code, captured = _capture(monkeypatch, [
        "requirement", "intake", "--prd", "p.md", "--llm", "--draft", "--out", "od"])
    assert code == 0
    assert captured["script"] == "scripts/requirement_intake.py"
    args = captured["arguments"]
    assert "--llm" in args and "--draft" in args and "intake" not in args
    assert args[args.index("--prd") + 1] == "p.md"


def test_cli_requirement_group_without_subcommand_returns_2(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "_run", lambda *a, **k: called.append(a) or 0)
    assert cli.dispatch(cli.build_parser().parse_args(["requirement"])) == 2
    assert called == []


@pytest.mark.parametrize("argv,expected", [
    (["clarification", "detect", "--prd", "p.md", "--store", "s", "--llm",
      "--llm-config", "c.yaml", "--workspace", "w", "--json"],
     ["detect", "--prd", "p.md", "--store", "s", "--llm", "--llm-config", "c.yaml",
      "--workspace", "w", "--json"]),
    (["clarification", "detect", "--model", "m.json", "--module", "order"],
     ["detect", "--model", "m.json", "--module", "order"]),
    (["clarification", "list", "--store", "s", "--status", "open", "--severity", "blocking",
      "--gate", "--json"],
     ["list", "--store", "s", "--status", "open", "--severity", "blocking", "--gate", "--json"]),
    (["clarification", "export", "--store", "s", "--format", "all", "--out", "o"],
     ["export", "--store", "s", "--format", "all", "--out", "o"]),
    (["clarification", "answer", "CLR-001", "--answer", "口径文本", "--by", "张三",
      "--evidence", "doc#1", "--store", "s", "--knowledge-root", "kb", "--json"],
     ["answer", "CLR-001", "--answer", "口径文本", "--by", "张三", "--evidence", "doc#1",
      "--store", "s", "--knowledge-root", "kb", "--json"]),
    (["clarification", "accept", "CLR-001", "--by", "李四", "--note", "确认", "--store", "s"],
     ["accept", "CLR-001", "--by", "李四", "--note", "确认", "--store", "s"]),
    (["clarification", "list", "--store", "s", "--status", "rejected", "--json"],
     ["list", "--store", "s", "--status", "rejected", "--json"]),
    (["clarification", "reject", "CLR-001", "--by", "张三", "--reason", "模板占位文字",
      "--evidence", "PRD §六", "--store", "s", "--knowledge-root", "kb", "--json"],
     ["reject", "CLR-001", "--by", "张三", "--reason", "模板占位文字", "--evidence",
      "PRD §六", "--store", "s", "--knowledge-root", "kb", "--json"]),
])
def test_cli_clarification_dispatch(monkeypatch, argv, expected):
    code, captured = _capture(monkeypatch, argv)
    assert code == 0
    assert captured["script"] == "scripts/clarification_loop.py"
    assert captured["arguments"] == expected


def test_cli_clarification_group_without_subcommand_returns_2(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "_run", lambda *a, **k: called.append(a) or 0)
    assert cli.dispatch(cli.build_parser().parse_args(["clarification"])) == 2
    assert called == []


@pytest.mark.parametrize("argv,expected", [
    (["scenario", "plan", "--cases", "c", "--model", "m.json", "--change-impact", "a,b",
      "--risk-config", "r.yaml", "--top", "3", "--min-priority", "P1", "--workers", "2",
      "--out", "o", "--json"],
     ["plan", "--cases", "c", "--model", "m.json", "--change-impact", "a,b",
      "--risk-config", "r.yaml", "--top", "3", "--min-priority", "P1", "--workers", "2",
      "--out", "o", "--json"]),
    (["scenario", "matrix", "--cases", "c", "--out", "m.md", "--json"],
     ["matrix", "--cases", "c", "--out", "m.md", "--json"]),
    (["scenario", "boundary", "--model", "m.json", "--module", "order", "--id-prefix", "BND",
      "--out", "b.yaml"],
     ["boundary", "--model", "m.json", "--module", "order", "--id-prefix", "BND",
      "--out", "b.yaml"]),
    (["scenario", "select", "--cases", "c", "--coverage", "m.json", "--change-impact", "x",
      "--top", "5", "--min-priority", "P0", "--out", "s.json"],
     ["select", "--cases", "c", "--coverage", "m.json", "--change-impact", "x",
      "--top", "5", "--min-priority", "P0", "--out", "s.json"]),
    (["scenario", "override", "--case-id", "C-1", "--level", "P0", "--reason", "资损",
      "--actor", "tester", "--cases", "c.yaml", "--out", "o.yaml", "--audit", "a.jsonl",
      "--json"],
     ["override", "--case-id", "C-1", "--level", "P0", "--reason", "资损",
      "--actor", "tester", "--cases", "c.yaml", "--out", "o.yaml", "--audit", "a.jsonl",
      "--json"]),
    (["scenario", "schedule", "--cases", "c", "--workers", "2", "--change-impact", "x",
      "--json"],
     ["schedule", "--cases", "c", "--workers", "2", "--change-impact", "x", "--json"]),
])
def test_cli_scenario_dispatch(monkeypatch, argv, expected):
    code, captured = _capture(monkeypatch, argv)
    assert code == 0
    assert captured["script"] == "scripts/scenario_taxonomy.py"
    assert captured["arguments"] == expected


def test_cli_scenario_group_without_subcommand_returns_2(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "_run", lambda *a, **k: called.append(a) or 0)
    assert cli.dispatch(cli.build_parser().parse_args(["scenario"])) == 2
    assert called == []


# ───────────────────────── requirement intake --llm --draft ─────────────────────────
def test_requirement_intake_llm_draft_end_to_end(tmp_path):
    prd = _write_prd(tmp_path)
    out, ws = tmp_path / "out", tmp_path / "ws"
    store, kb = tmp_path / "clar", tmp_path / "kb"
    calls = []

    def fake_llm(messages):
        calls.append(messages)
        return json.dumps([LLM_CANDIDATE, LLM_NEW], ensure_ascii=False)

    config = {"llm": {"enabled": True, "model": "claude-test",
                      "features": {"requirement_extract": True},
                      "audit": {"path": str(tmp_path / "unused.jsonl")},
                      "cache_dir": str(tmp_path / "unused_cache")}}
    result = ri.run(prd, module="order", out=out, draft=True, llm=True, llm_config=config,
                    workspace=ws, store=store, knowledge_root=kb, llm_callable=fake_llm,
                    env={}, now="2026-12-27T12:00:00")

    assert len(calls) == 1
    block = result["llm"]
    assert block["enabled"] is True
    assert block["accepted"] == 2 and block["merged"] == 1  # 与确定性条目重复的一条被去重
    assert block["model"] == "claude-test"
    audit = ws / ".crosscheck" / "llm_audit.jsonl"
    assert block["audit_path"] == str(audit) and audit.is_file()
    record = json.loads(audit.read_text(encoding="utf-8").splitlines()[0])
    assert record["purpose"] == "requirement_extract" and record["accepted"] == 2

    model = result["model"]
    llm_items = [item for item in model["items"]
                 if (item.get("provenance") or {}).get("generated_by") == "ai"]
    assert len(llm_items) == 1
    assert llm_items[0]["status"] == "draft"
    assert llm_items[0]["id"] == f"REQ-{model['total']:03d}"
    assert model["total"] == len(model["items"])
    assert rm.validate_item(llm_items[0]) == []
    assert rm.verify_item_quote(llm_items[0], PRD) is True
    assert model["needs_input"].count(llm_items[0]["id"]) == 1

    cases = result["cases_v2"]
    assert cases and all(case["status"] == "draft" for case in cases)
    assert all(case["scenario_type"] in st.SCENARIO_TYPES for case in cases)
    assert all(validate_v2(case) == [] for case in cases)
    assert result["boundary_cases"]
    assert result["requirement_coverage"]["total"] == model["total"]
    assert "passed" in result["gate"]
    assert result["remediation"]["task_count"] == len(result["remediation"]["tasks"])
    clar = result["clarifications"]
    assert clar["added"] >= 1 and clar["summary"]["blocking_open"] >= 1

    for name in ("intake.json", "coverage.json", "coverage.md", "drafts.yaml", "model.json",
                 "plan.json", "drafts_v2.yaml", "boundary.yaml", "requirement_coverage.json",
                 "coverage_gate.json", "remediation.json", "clarifications.md"):
        assert (out / name).is_file(), name
    written_cases = yaml.safe_load((out / "drafts_v2.yaml").read_text(encoding="utf-8"))
    assert len(written_cases) == len(cases)


def test_requirement_intake_llm_draft_degrades_without_llm(tmp_path, capsys, monkeypatch):
    prd = _write_prd(tmp_path)
    out, ws = tmp_path / "out", tmp_path / "ws"
    store = tmp_path / "clar"
    config = tmp_path / "llm.yaml"
    config.write_text(yaml.safe_dump({"llm": {"enabled": True,
                                              "features": {"requirement_extract": True}}}),
                      encoding="utf-8")
    # 隔离真实环境凭据:未配置 base_url/model 时不得发起任何 LLM 调用
    monkeypatch.setattr(lr, "resolve_llm_config", lambda *a, **k: {
        "configured": False, "base_url": "", "api_key": "", "auth_token": "",
        "model": "", "custom_headers": {}})
    code = ri.main(["--prd", prd, "--module", "order", "--llm", "--llm-config", str(config),
                    "--draft", "--workspace", str(ws), "--store", str(store),
                    "--knowledge-root", str(tmp_path / "kb"), "--out", str(out), "--json"])
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["llm"]["enabled"] is False and result["llm"]["merged"] == 0
    assert result["llm"]["reason"]
    assert result["cases_v2"] and all(c["status"] == "draft" for c in result["cases_v2"])
    assert (out / "model.json").is_file()
    assert not any((item.get("provenance") or {}).get("generated_by") == "ai"
                   for item in result["model"]["items"])
    # run(env={}) 同样降级
    degraded = ri.run(prd, module="order", draft=True, llm=True, llm_config=str(config),
                      workspace=ws, store=store, knowledge_root=tmp_path / "kb", env={})
    assert degraded["llm"]["enabled"] is False and degraded["llm"]["merged"] == 0


def test_requirement_intake_llm_draft_cases_out_writes_v2(tmp_path):
    prd = _write_prd(tmp_path)
    target = tmp_path / "drafts" / "v2.json"
    result = ri.run(prd, module="order", draft=True, cases_out=target,
                    store=tmp_path / "clar", knowledge_root=tmp_path / "kb",
                    now="2026-12-27T12:00:00")
    assert target.is_file()
    written = json.loads(target.read_text(encoding="utf-8"))
    assert len(written) == len(result["cases_v2"])
    assert all(case["schema_version"] == 2 and case["status"] == "draft" for case in written)
    assert result["written"]["cases_out"] == str(target)


# ───────────────────────── clarification 脚本 ─────────────────────────
def test_clarification_script_detect_list_export_answer_accept(tmp_path):
    prd = _write_prd(tmp_path)
    store, kb = tmp_path / "clar", tmp_path / "kb"
    detect = cli_clr.run_detect(prd=prd, module="order", store=store, knowledge_root=kb,
                                now="2026-12-27T12:00:00")
    assert detect["added_count"] >= 1
    assert detect["llm"] is None
    added = detect["added"]
    assert all(item["status"] == "open" and item["severity"] in ("blocking", "info")
               for item in added)
    assert all(item["source_quote"] and item["source_quote"] in PRD for item in added)
    assert detect["summary"]["blocking_open"] == sum(
        1 for item in added if item["severity"] == "blocking")
    again = cli_clr.run_detect(prd=prd, module="order", store=store, knowledge_root=kb)
    assert again["added_count"] == 0  # 重复检测不重复添加

    listed = cli_clr.run_list(store=store, status="open", severity="blocking")
    assert listed["blocked"] is True and listed["block_reason"]
    assert listed["items"] and all(item["severity"] == "blocking" for item in listed["items"])
    assert listed["summary"]["blocking_open"] == len(listed["items"])

    exported = cli_clr.run_export(store=store, fmt="all", out=tmp_path / "export")
    md = tmp_path / "export" / "clarifications.md"
    xlsx = tmp_path / "export" / "clarifications.xlsx"
    feishu = tmp_path / "export" / "clarifications.feishu.json"
    assert md.is_file() and xlsx.is_file() and feishu.is_file()
    assert exported["written"]["markdown"] == str(md)
    assert exported["markdown"].count("#") >= 1
    payload = exported["feishu"]
    assert payload["platform"] and payload["fields"] == list(cli_clr.ClarificationLoop.XLSX_COLUMNS) \
        if hasattr(cli_clr.ClarificationLoop, "XLSX_COLUMNS") else payload["fields"]
    assert len(payload["records"]) == detect["summary"]["total"]

    target = listed["items"][0]
    answered = cli_clr.run_answer(target["id"], "由销售员在订单列表页执行",
                                  answered_by="刘四星", evidence="PRD v2 §5.2",
                                  store=store, knowledge_root=kb, now="2026-12-27T12:10:00")
    item = answered["item"]
    assert item["status"] == "answered" and item["answered_by"] == "刘四星"
    assert item["answered_at"] == "2026-12-27T12:10:00" and item["evidence"] == "PRD v2 §5.2"
    assert answered["summary"]["blocking_open"] == listed["summary"]["blocking_open"] - 1
    pending = KnowledgeBase(kb).load().get(item["knowledge_id"])
    assert pending is not None and pending["governance"]["approval_status"] == "pending"

    accepted = cli_clr.run_accept(target["id"], accepted_by="刘四星", note="确认口径",
                                  store=store, knowledge_root=kb, now="2026-12-27T12:20:00")
    assert accepted["item"]["status"] == "accepted"
    assert accepted["item"]["accepted_at"] == "2026-12-27T12:20:00"
    approved = KnowledgeBase(kb).load().get(item["knowledge_id"])
    assert approved["governance"]["approval_status"] == "approved"
    entries = cli_clr._open_loop(store).audit_entries()
    assert [entry["action"] for entry in entries] == ["answered", "accepted"]
    assert entries[0]["by"] == "刘四星" and entries[1]["clarification_id"] == target["id"]
    audit_file = Path(store) / "clarification_audit.jsonl"
    assert audit_file.is_file() and len(audit_file.read_text(encoding="utf-8").splitlines()) == 2


def test_clarification_script_reject_and_list_rejected(tmp_path):
    prd = _write_prd(tmp_path)
    store, kb = tmp_path / "clar", tmp_path / "kb"
    detect = cli_clr.run_detect(prd=prd, module="order", store=store, knowledge_root=kb)
    target = next(item for item in detect["items"]
                  if item["severity"] == "blocking" and item["status"] == "open")
    rejected = cli_clr.run_reject(target["id"], rejected_by="刘四星", reason="模板占位文字",
                                  evidence="PRD §六", store=store, knowledge_root=kb,
                                  now="2026-12-28T03:30:00")
    assert rejected["item"]["status"] == "rejected"
    assert rejected["item"]["rejected_by"] == "刘四星"
    assert rejected["summary"]["rejected"] == 1
    assert rejected["summary"]["blocking_open"] == detect["summary"]["blocking_open"] - 1
    listed = cli_clr.run_list(store=store, status="rejected")
    assert [item["id"] for item in listed["items"]] == [target["id"]]
    assert listed["blocked"] == (rejected["summary"]["blocking_open"] > 0)
    assert cli_clr.main(["list", "--store", str(store), "--status", "rejected",
                         "--json"]) == 0
    # 终态重复驳回 → 退出码 2
    assert cli_clr.main(["reject", target["id"], "--by", "刘四星",
                         "--reason", "重复驳回", "--store", str(store)]) == 2


def test_clarification_script_detect_from_model_and_llm(tmp_path):
    model_file = _write_model(tmp_path)
    store = tmp_path / "clar"
    from_model = cli_clr.run_detect(model_path=model_file, module="order", store=store,
                                    knowledge_root=tmp_path / "kb")
    assert from_model["added_count"] >= 1

    calls = []

    def fake_llm(messages):
        calls.append(messages)
        return json.dumps([{"text": "谁负责审批？", "category": "missing_subject",
                            "source_quote": "若金额超过阈值则需要经理审批"}],
                          ensure_ascii=False)

    ws = tmp_path / "ws"
    config = {"llm": {"enabled": True, "model": "claude-test",
                      "features": {"clarification": True}}}
    store2 = tmp_path / "clar2"
    res = cli_clr.run_detect(prd=_write_prd(tmp_path), module="order", store=store2,
                             knowledge_root=tmp_path / "kb2", llm=True, llm_config=config,
                             workspace=ws, llm_callable=fake_llm, env={})
    assert res["llm"]["enabled"] is True and res["llm"]["accepted"] == 1
    assert res["llm"]["rejected"] == 0 and res["llm"]["model"] == "claude-test"
    assert res["llm"]["audit_path"] == str(ws / ".crosscheck" / "llm_audit.jsonl")
    assert (ws / ".crosscheck" / "llm_audit.jsonl").is_file()
    assert any(item["origin"] == "llm" and item["category"] == "missing_subject"
               for item in res["items"])
    assert len(calls) == 1


def test_clarification_script_main_exit_codes(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(lr, "resolve_llm_config", lambda *a, **k: {
        "configured": False, "base_url": "", "api_key": "", "auth_token": "",
        "model": "", "custom_headers": {}})
    prd = _write_prd(tmp_path)
    store, kb = tmp_path / "clar", tmp_path / "kb"
    assert cli_clr.main(["detect", "--prd", prd, "--module", "order", "--store", str(store),
                         "--knowledge-root", str(kb), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["added_count"] >= 1
    blocking = [item["id"] for item in result["added"] if item["severity"] == "blocking"]
    assert blocking

    assert cli_clr.main(["list", "--store", str(store), "--gate"]) == 2
    capsys.readouterr()
    assert cli_clr.main(["list", "--store", str(store)]) == 0
    assert cli_clr.main(["detect", "--store", str(store)]) == 2
    assert cli_clr.main(["detect", "--prd", str(tmp_path / "missing.md"),
                         "--store", str(store)]) == 2
    assert cli_clr.main(["answer", "CLR-999", "--answer", "x", "--by", "y",
                         "--store", str(store)]) == 2
    assert cli_clr.main(["accept", blocking[0], "--by", "y", "--store", str(store)]) == 2
    capsys.readouterr()

    for item_id in blocking:
        assert cli_clr.main(["answer", item_id, "--answer", "口径已确认", "--by", "刘四星",
                             "--store", str(store), "--knowledge-root", str(kb)]) == 0
        assert cli_clr.main(["accept", item_id, "--by", "刘四星",
                             "--store", str(store), "--knowledge-root", str(kb)]) == 0
    capsys.readouterr()
    assert cli_clr.main(["list", "--store", str(store), "--gate"]) == 0
    out = capsys.readouterr().out
    assert "blocking open 0" in out

    # --llm 未配置时降级,不阻断检测
    assert cli_clr.main(["detect", "--prd", prd, "--store", str(tmp_path / "clar2"),
                         "--llm", "--json"]) == 0
    degraded = json.loads(capsys.readouterr().out)
    assert degraded["llm"]["enabled"] is False and degraded["llm"]["reason"]


# ───────────────────────── scenario 脚本 ─────────────────────────
def test_scenario_script_matrix_boundary_select_schedule_plan(tmp_path):
    cases = _write_cases(tmp_path)
    model_file = _write_model(tmp_path)

    matrix = cli_sc.run_matrix(cases=cases, out=tmp_path / "matrix.md")
    data = matrix["matrix"]
    assert data["total_cases"] == data["valid_cases"] > 0
    assert data["invalid_cases"] == [] and 0 < data["overall_coverage"] <= 1.0
    assert matrix["gaps"] == data["gaps"]
    assert (tmp_path / "matrix.md").is_file()

    boundary = cli_sc.run_boundary(model_path=model_file, module="order",
                                   out=tmp_path / "boundary.yaml")
    assert boundary["total"] >= 1
    assert all(case["status"] == "draft" and case["scenario_type"] == "boundary"
               and validate_v2(case) == [] for case in boundary["cases"])
    assert yaml.safe_load((tmp_path / "boundary.yaml").read_text(encoding="utf-8"))

    selected = cli_sc.run_select(cases=cases, change_impact="order", top=2,
                                 out=tmp_path / "selection.json")
    selection = selected["selection"]
    assert selection["total"] > 2 and selection["selected_count"] == 2
    scores = [entry["score"] for entry in selection["selected"]]
    assert scores == sorted(scores, reverse=True)
    assert all(entry["change_factor"] == 1.3 for entry in selection["selected"])
    assert selection["gate"]["passed"] is False  # top=2 截断了 P0/P1 用例
    assert (tmp_path / "selection.json").is_file()

    scheduled = cli_sc.run_schedule(cases=cases, workers=2)
    plan = scheduled["schedule"]
    assert plan["order"] and plan["batches"]
    assert sorted(i for batch in plan["batches"] for i in batch) == sorted(plan["order"])

    planned = cli_sc.run_plan(cases=cases, model_path=model_file, change_impact="order",
                              workers=2, out=tmp_path / "plan")
    written = planned["written"]
    for key, name in (("matrix_json", "scenario_matrix.json"),
                      ("matrix_md", "scenario_matrix.md"),
                      ("selection", "selection.json"), ("schedule", "schedule.json"),
                      ("boundary", "boundary.yaml")):
        assert (tmp_path / "plan" / name).is_file(), key
        assert written[key].endswith(name)
    assert planned["boundary_cases"] and planned["gaps"] == planned["matrix"]["gaps"]


def test_scenario_script_override_requires_reason_actor_and_audits(tmp_path):
    cases = _write_cases(tmp_path)
    case_id = yaml.safe_load(Path(cases).read_text(encoding="utf-8"))[0]["case_id"]
    audit = tmp_path / "audit.jsonl"
    out = tmp_path / "cases" / "overridden.yaml"

    with pytest.raises(ValueError):
        cli_sc.run_override(case_id=case_id, level="P0", reason="  ", actor="tester",
                            audit=audit)
    with pytest.raises(ValueError):
        cli_sc.run_override(case_id=case_id, level="P0", reason="线上资损", actor="",
                            audit=audit)
    with pytest.raises(ValueError):
        cli_sc.run_override(case_id=case_id, level="P9", reason="线上资损", actor="tester",
                            audit=audit)
    with pytest.raises(ValueError):
        cli_sc.run_override(case_id="NOPE", level="P0", reason="线上资损", actor="tester",
                            cases=cases, audit=audit)
    assert not audit.exists()

    result = cli_sc.run_override(case_id=case_id, level="P0", reason="线上资损",
                                 actor="tester", cases=cases, out=out, audit=audit,
                                 now="2026-12-27T12:30:00")
    assert result["mode"] == "apply" and result["result"]["level"] == "P0"
    assert result["written"] == str(out)
    updated = yaml.safe_load(out.read_text(encoding="utf-8"))
    target = next(case for case in updated if case["case_id"] == case_id)
    assert target["level"] == "P0"
    assert target["level_override"]["actor"] == "tester"
    assert target["level_override"]["reason"] == "线上资损"
    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1
    assert lines[0]["action"] == "risk_override" and lines[0]["actor"] == "tester"
    assert lines[0]["reason"] == "线上资损" and lines[0]["ts"] == "2026-12-27T12:30:00"
    assert yaml.safe_load(Path(cases).read_text(encoding="utf-8"))[0].get("level") is None

    record_only = cli_sc.run_override(case_id="C-2", level="P1", reason="回归重点",
                                      actor="tester", audit=audit)
    assert record_only["mode"] == "record_only" and record_only["written"] is None


def test_scenario_script_main_exit_codes(tmp_path, capsys):
    cases = _write_cases(tmp_path)
    model_file = _write_model(tmp_path)
    audit = tmp_path / "audit.jsonl"
    assert cli_sc.main(["matrix", "--cases", cases, "--json"]) == 0
    matrix = json.loads(capsys.readouterr().out)
    assert matrix["matrix"]["total_cases"] > 0
    assert cli_sc.main(["boundary", "--model", model_file, "--module", "order", "--json"]) == 0
    boundary = json.loads(capsys.readouterr().out)
    assert boundary["total"] >= 1
    assert cli_sc.main(["select", "--cases", cases, "--min-priority", "P0", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["selection"]["selected_count"] >= 1
    assert cli_sc.main(["schedule", "--cases", cases, "--workers", "2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schedule"]["batches"]
    assert cli_sc.main(["plan", "--cases", cases, "--model", model_file, "--out",
                        str(tmp_path / "plan"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["written"]["matrix_md"]
    assert cli_sc.main(["override", "--case-id", "C-9", "--level", "P1", "--reason", "r",
                        "--actor", "a", "--audit", str(audit), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "record_only"
    out_file = tmp_path / "cases" / "override_out.yaml"
    case_id = yaml.safe_load(Path(cases).read_text(encoding="utf-8"))[0]["case_id"]
    assert cli_sc.main(["override", "--case-id", case_id, "--level", "P0",
                        "--reason", "线上资损", "--actor", "tester", "--cases", cases,
                        "--out", str(out_file), "--audit", str(audit)]) == 0
    printed = capsys.readouterr().out
    assert f"{case_id} → P0" in printed and str(out_file) in printed
    assert cli_sc.main(["matrix", "--cases", str(tmp_path / "missing")]) == 2
    assert cli_sc.main(["boundary"]) == 2
    with pytest.raises(SystemExit):
        cli_sc.main(["select", "--cases", cases, "--min-priority", "P9"])
    capsys.readouterr()

