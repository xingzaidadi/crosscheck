"""P0/P1 接线回归:新 CLI、故障层归因、每步 checkpoint、报告/回流渲染。

覆盖:
  * crosscheck case-export / requirement-intake 的解析与分发(param 转发);
  * scripts/requirement_intake.py::run/main:产物落盘、候选拒绝、--cases、--json、缺文件退出码 2;
  * scripts/case_export.py::run/main:md/xlsx/both、xlsx 读回、缺路径报错;
  * steps_to_actions 只给含 checkpoint 的 step 打 step_index;
  * to_report_case:FAIL/INCONCLUSIVE/ENV_ERROR 才给 fault_layer,PASS/DEFERRED 为 None;
  * 跨层失败不把 fail 记到 ui 层;ENV_ERROR 归环境层;
  * to_report_case:step_checkpoints PASSED / FAILED→gate FAIL / INCONCLUSIVE→gate 降级;
  * plan_report_case(散文链路)也带 fault_layer;
  * ui_report 渲染「故障层归因」「步骤检查点」两层;
  * case_feedback 每条 issue detail 带 fault_layer 三元组(优先已写入,缺失按证据懒算);
  * AgentRuntime 把 checkpoint_step 打到步后观察与结尾 observe 的 final observation。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import crosscheck_app.cli as cli  # noqa: E402
from core.case_execution import (  # noqa: E402
    attach_step_checkpoints,
    fault_layer_evidence,
    steps_to_actions,
    to_report_case,
)
from core.case_feedback import feedback_issues  # noqa: E402
from core.case_orchestration import plan_report_case  # noqa: E402
from core.case_source import RawCase  # noqa: E402
from core.case_orchestration import build_case_plans  # noqa: E402


# ───────────────────────── CLI 解析/分发 ─────────────────────────


def test_cli_exposes_case_export_and_requirement_intake():
    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    assert {"case-export", "requirement-intake"} <= set(action.choices)


def test_cli_dispatch_forwards_case_export_and_requirement_intake(monkeypatch):
    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    parser = cli.build_parser()
    assert cli.dispatch(parser.parse_args([
        "case-export", "--cases", "c.yaml", "--out", "out-dir", "--format", "both",
        "--stem", "review", "--sheet-name", "复核"])) == 0
    assert captured["script"] == "scripts/case_export.py"
    args = captured["arguments"]
    assert args[args.index("--cases") + 1] == "c.yaml"
    assert args[args.index("--out") + 1] == "out-dir"
    assert args[args.index("--format") + 1] == "both"
    assert args[args.index("--stem") + 1] == "review"
    assert args[args.index("--sheet-name") + 1] == "复核"

    assert cli.dispatch(parser.parse_args([
        "requirement-intake", "--prd", "prd.md", "--out", "odir",
        "--cases-out", "drafts.json", "--module", "订单", "--json"])) == 0
    assert captured["script"] == "scripts/requirement_intake.py"
    args = captured["arguments"]
    assert args[args.index("--prd") + 1] == "prd.md"
    assert args[args.index("--out") + 1] == "odir"
    assert args[args.index("--cases-out") + 1] == "drafts.json"
    assert args[args.index("--module") + 1] == "订单"
    assert "--json" in args


# ───────────────────────── requirement-intake ─────────────────────────

PRD_TEXT = "\n".join([
    "# 示例条目说明",
    "- 角色：运营人员 在「订单列表」页面应显示订单编号",
    "- 角色：运营人员 在「审批详情」页面应显示审批意见（必须完整展示）",
    "1. 在「审批详情」页面禁止修改已通过的记录 角色：审核人员",
    "- 角色：运营人员 在「审批详情」页面仅审批通过后方可显示导出按钮",
    "- 角色：运营人员 若草稿为空，则在「草稿列表」页面显示提示条",
    "- 作为测试人员 在「草稿列表」页面不允许提交 前置：已有草稿",
])


def _write_prd(tmp_path: Path) -> Path:
    prd = tmp_path / "prd.md"
    prd.write_text(PRD_TEXT, encoding="utf-8")
    return prd


def test_requirement_intake_run_writes_artifacts(tmp_path):
    from scripts import requirement_intake as ri

    prd = _write_prd(tmp_path)
    out = tmp_path / "out"
    result = ri.run(prd, out=out)
    assert result["schema_version"] == 1
    assert result["intake"]["total"] == 6
    assert result["rejected"] == []
    for name in ("intake.json", "coverage.json", "coverage.md", "drafts.yaml"):
        assert (out / name).is_file(), name
    assert result["written"]["intake"] == str(out / "intake.json")
    assert json.loads((out / "intake.json").read_text(encoding="utf-8"))["total"] == 6
    coverage = json.loads((out / "coverage.json").read_text(encoding="utf-8"))
    assert coverage["total"] == 6


def test_requirement_intake_candidates_accept_and_reject(tmp_path):
    from scripts import requirement_intake as ri

    prd = _write_prd(tmp_path)
    candidates = [
        {"text": "角色：运营人员 在「订单列表」页面应显示订单编号", "rule": "must_show",
         "source_quote": "- 角色：运营人员 在「订单列表」页面应显示订单编号",
         "role": "运营人员", "page_facts": ["订单列表"], "priority": "P0"},
        {"text": "PRD 里没有这句话", "rule": "must_show",
         "source_quote": "这句话不在 PRD 里"},
    ]
    cand = tmp_path / "candidates.json"
    cand.write_text(json.dumps(candidates, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    result = ri.run(prd, candidates=cand, out=out, module="订单")
    assert len(result["intake"]["items"]) == 1
    item = result["intake"]["items"][0]
    assert item["req_id"] == "REQ-001"
    assert item["module"] == "订单"
    assert item["status"] == "ready"
    assert len(result["rejected"]) == 1
    assert "not found" in result["rejected"][0]["reason"]
    assert len(result["drafts"]) == 1
    assert result["coverage"]["ready"] == 1


def test_requirement_intake_cases_arg_overrides_draft_coverage(tmp_path):
    from scripts import requirement_intake as ri

    prd = _write_prd(tmp_path)
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(json.dumps([
        {"schema_version": 2, "case_id": "TC-001", "title": "订单列表展示",
         "requirements": ["REQ-001"], "steps": [{"action": "page", "target": "/list"}],
         "oracles": []},
    ], ensure_ascii=False), encoding="utf-8")
    result = ri.run(prd, cases=cases_file)
    assert result["coverage"]["p0_total"] + result["coverage"]["p1_total"] >= 1
    assert "REQ-001" in result["coverage"]["by_requirement"]


def test_requirement_intake_main_json_and_errors(tmp_path, capsys):
    from scripts import requirement_intake as ri

    prd = _write_prd(tmp_path)
    out = tmp_path / "out"
    assert ri.main(["--prd", str(prd), "--out", str(out), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["intake"]["total"] == 6
    assert (out / "intake.json").is_file()

    assert ri.main(["--prd", str(tmp_path / "missing.md")]) == 2
    assert "不存在" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"candidates": 5}), encoding="utf-8")
    assert ri.main(["--prd", str(prd), "--candidates", str(bad)]) == 2
    assert capsys.readouterr().err.strip()


# ───────────────────────── case-export ─────────────────────────


def _export_case(case_id: str = "TC-EXP-1") -> dict:
    return {
        "schema_version": 2, "case_id": case_id, "title": f"{case_id} 列表默认展示",
        "risk": "read_only",
        "traceability": {"requirements": ["REQ-1"], "rules": [], "risks": []},
        "intent": {"under_test": "列表默认展示"},
        "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {}},
        "steps": [
            {"action": "page", "target": "https://example.test/list"},
            {"action": "click", "target": "查询按钮", "selector": "button.query"},
        ],
        "oracles": [
            {"id": "A-001", "subject": "列表表头", "operator": "equals",
             "expected": True, "proof": "ui", "source": "列表展示 3 列"},
        ],
        "source": {"steps": "打开列表页\n点击查询按钮", "expected": "列表展示 3 列"},
        "open_questions": [],
        "issues": [],
    }


def test_case_export_run_both_and_roundtrip(tmp_path):
    from core.reporting.case_exporter import import_exported_xlsx
    from scripts import case_export as ce

    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    import yaml
    (cases_dir / "a.yaml").write_text(
        yaml.safe_dump([_export_case("TC-EXP-1")], allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    (cases_dir / "b.json").write_text(
        json.dumps(_export_case("TC-EXP-2"), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "exports"
    result = ce.run(cases_dir, out=out, fmt="both", stem="review", sheet_name="复核")
    assert result["count"] == 2
    assert set(result["written"]) == {"markdown", "xlsx"}
    markdown = out / "review.md"
    xlsx = out / "review.xlsx"
    assert markdown.is_file() and xlsx.is_file()
    text = markdown.read_text(encoding="utf-8")
    assert "TC-EXP-1" in text and "TC-EXP-2" in text
    rows = import_exported_xlsx(xlsx)
    assert {row["case_id"] for row in rows} == {"TC-EXP-1", "TC-EXP-2"}


def test_case_export_run_md_only_and_errors(tmp_path):
    from scripts import case_export as ce

    case_file = tmp_path / "case.json"
    case_file.write_text(json.dumps(_export_case(), ensure_ascii=False), encoding="utf-8")
    result = ce.run(case_file, out=tmp_path / "out", fmt="md", stem="one")
    assert set(result["written"]) == {"markdown"}
    assert (tmp_path / "out" / "one.md").is_file()

    with pytest.raises(ValueError):
        ce.run(case_file, out=tmp_path / "out", fmt="pdf")
    with pytest.raises(FileNotFoundError):
        ce.run(tmp_path / "missing.yaml")

    assert ce.main(["--cases", str(tmp_path / "missing.yaml")]) == 2
    assert ce.main(["--cases", str(case_file), "--out", str(tmp_path / "out2"),
                    "--format", "both", "--stem", "two"]) == 0
    assert (tmp_path / "out2" / "two.xlsx").is_file()


# ───────────────────────── steps_to_actions checkpoint 下标 ─────────────────────────


def test_steps_to_actions_tags_only_checkpoint_steps():
    steps = [
        {"action": "page", "target": "https://x.test/list"},
        {"action": "click", "target": "查询", "checkpoint": {"checks": ["url"]}},
        {"action": "prepare_filter"},
        {"action": "click", "target": "导出", "checkpoint": {"checks": ["dialog"]}},
    ]
    actions = steps_to_actions(steps)
    # 第 1 步(page)没有 checkpoint → 不打标;第 1、3 步(click)保序且打上原下标。
    assert actions[0] == {"action": "goto", "url": "https://x.test/list"}
    assert "step_index" not in actions[0]
    assert actions[1]["action"] == "click" and actions[1]["step_index"] == 1
    assert actions[2] == {"action": "observe", "target": "current_page"}
    assert "step_index" not in actions[2]
    assert actions[3]["step_index"] == 3


# ───────────────────────── 报告行:故障层归因 ─────────────────────────


def _report_case(*, steps=None, oracles=None, expected="列表至少一行") -> dict:
    case = {
        "schema_version": 2, "case_id": "TC-FL-1", "title": "故障层归因",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "TC-FL-1"},
        "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {"url": "https://x.test/list"}},
        "oracles": oracles if oracles is not None else [
            {"id": "O-1", "subject": "ui.rows", "operator": "gte", "expected": 1,
             "proof": "ui", "source": "列表至少一行"},
        ],
        "steps": steps if steps is not None else [
            {"action": "page", "target": "https://x.test/list"},
        ],
        "source": {"expected": expected, "steps": "打开列表页"},
    }
    return case


def _assertion(v2_id="O-1", passed=True, expected=1, actual=3) -> dict:
    return {"kind": "gte", "v2_id": v2_id, "source": "列表至少一行", "gating": True,
            "passed": passed, "expected": expected, "actual": actual}


def test_report_case_fail_gets_ui_fault_layer():
    case = _report_case()
    result = {
        "status": "FAILED",
        "execution": {
            "status": "FAILED",
            "actions": [{"action": {"action": "click", "target": "查询"}, "ok": False,
                         "error": "locator not found for 查询"}],
            "assertions": [_assertion(passed=False, actual=0)],
            "quality": {"console_errors": [{"type": "error", "text": "TypeError: x"}],
                        "page_errors": [], "failed_requests": []},
        },
    }
    row = to_report_case(case, result)
    assert row["verdict"] == "FAIL"
    fault = row["fault_layer"]
    assert fault is not None
    assert fault["primary_layer"] == "ui"
    assert fault["confidence"] > 0
    signals = {entry["signal"] for entry in fault["chain"]}
    assert "action_failed" in signals and "console_error" in signals
    assert fault["layers"]["ui"] > 0


def test_report_case_pass_and_deferred_have_no_fault_layer():
    case = _report_case()
    passed = to_report_case(case, {
        "status": "PASSED",
        "execution": {"status": "PASSED", "actions": [{"action": {"action": "page"}, "ok": True}],
                      "assertions": [_assertion()]},
    })
    assert passed["verdict"] == "PASS"
    assert passed["fault_layer"] is None
    assert passed["step_checkpoints"] is None

    deferred = to_report_case(case, {"status": "NEEDS_INPUT", "execution": {}})
    assert deferred["verdict"] == "DEFERRED"
    assert deferred["fault_layer"] is None


def test_report_case_cross_layer_failure_is_not_blamed_on_ui():
    case = _report_case()
    result = {
        "status": "FAILED",
        "execution": {"status": "FAILED", "actions": [], "assertions": []},
        "layers": {
            "ui": {"status": "FAILED"},
            "api": {"status": "FAILED", "results": [
                {"id": "A-API-1", "status": "FAILED", "expected": "2026-01-01",
                 "actual": "2026-01-02"},
            ]},
        },
    }
    row = to_report_case(case, result)
    assert row["verdict"] == "FAIL"
    fault = row["fault_layer"]
    assert fault is not None
    assert fault["primary_layer"] == "api"
    assert fault["layers"]["ui"] == 0.0
    assert "api_diff" in {entry["signal"] for entry in fault["chain"]}
    evidence = fault_layer_evidence(result)
    assert evidence["layers"] == {"api": "FAILED"}
    assert evidence["api_diff"][0]["path"] == "A-API-1"


def test_report_case_env_error_is_blamed_on_env():
    case = _report_case()
    row = to_report_case(case, {"status": "ENV_ERROR", "execution": {"status": "ENV_ERROR"}})
    assert row["verdict"] == "ENV_ERROR"
    assert row["fault_layer"] is not None
    assert row["fault_layer"]["primary_layer"] == "env"
    assert row["fault_layer"]["layers"]["env"] > 0


# ───────────────────────── 报告行:每步 checkpoint ─────────────────────────


def _checkpoint_case() -> dict:
    return _report_case(steps=[
        {"action": "page", "target": "https://x.test/list"},
        {"action": "click", "target": "查询", "checkpoint": {
            "oracles": ["O-1"], "checks": ["page_health", "url"],
            "url": {"contains": "/list"},
        }},
    ])


def _checkpoint_result(*, observation_url="https://x.test/list", observations=True) -> dict:
    execution = {
        "status": "PASSED",
        "actions": [{"action": {"action": "click", "target": "查询"}, "ok": True}],
        "assertions": [_assertion()],
    }
    if observations:
        execution["observations"] = [
            {"checkpoint_step": 1, "url": observation_url, "body_text": "列表 订单1",
             "dialogs": 0},
        ]
    return {"status": "PASSED", "execution": execution}


def test_report_case_step_checkpoint_passed():
    row = to_report_case(_checkpoint_case(), _checkpoint_result())
    assert row["verdict"] == "PASS"
    summary = row["step_checkpoints"]
    assert summary["status"] == "PASSED"
    assert summary["evaluated"] == 1 and summary["passed"] is True
    assert summary["steps"][0]["step_index"] == 1
    assert summary["failed"] == [] and summary["inconclusive"] == []
    assert row["fault_layer"] is None


def test_report_case_step_checkpoint_failed_overrides_gate():
    row = to_report_case(_checkpoint_case(),
                         _checkpoint_result(observation_url="https://x.test/other"))
    assert row["step_checkpoints"]["status"] == "FAILED"
    assert row["step_checkpoints"]["failed"] == [1]
    assert row["verdict"] == "FAIL"
    assert "步骤检查点未通过" in row["acceptance"]["gate"]["reason"]
    assert row["fault_layer"] is not None


def test_report_case_step_checkpoint_inconclusive_downgrades_pass():
    row = to_report_case(_checkpoint_case(), _checkpoint_result(observations=False))
    assert row["step_checkpoints"]["status"] == "INCONCLUSIVE"
    assert row["step_checkpoints"]["inconclusive"] == [1]
    assert row["verdict"] == "INCONCLUSIVE"
    assert "步骤检查点证据不足" in row["acceptance"]["gate"]["reason"]


def test_attach_step_checkpoints_returns_none_without_checkpoint():
    assert attach_step_checkpoints(_report_case(), _checkpoint_result()) is None


# ───────────────────────── 散文链路 plan_report_case ─────────────────────────


def test_plan_report_case_carries_fault_layer():
    raw = RawCase(name="TC01 查询", steps_text="查询订单", expected_text="显示查询按钮")
    plan = build_case_plans([raw], "https://example.test")[0]
    failed = plan_report_case(plan, raw, {
        "status": "FAILED",
        "execution": {"status": "FAILED", "actions": [], "assertions": [],
                      "quality": {"page_errors": [{"text": "Uncaught Error"}]}},
    })
    assert failed["verdict"] == "FAIL"
    assert failed["fault_layer"]["primary_layer"] == "ui"
    assert "pageerror" in {entry["signal"] for entry in failed["fault_layer"]["chain"]}
    assert failed["step_checkpoints"] is None

    passed = plan_report_case(plan, raw, {
        "status": "PASSED",
        "execution": {"status": "PASSED", "actions": [],
                      "assertions": [{"passed": True, "gating": True}]},
    })
    assert passed["fault_layer"] is None


# ───────────────────────── ui_report 渲染 ─────────────────────────


def test_ui_report_renders_fault_layer_and_step_checkpoint_layers(tmp_path):
    from scripts.render_ui_report import render_summary

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    summary = {"run_id": "wiring-report", "cases": [{
        "case_id": "TC-W1", "title": "故障归因渲染", "verdict": "FAIL",
        "reason": "步骤检查点未通过",
        "execution": {"technical_verdict": "FAIL", "actions_replayed": []},
        "acceptance": {"verdict": "FAIL", "coverage": 1.0, "results": [],
                       "unresolved": []},
        "evidence": {},
        "fault_layer": {
            "schema_version": 1, "primary_layer": "ui", "confidence": 0.86,
            "chain": [{"signal": "action_failed", "layer": "ui",
                       "detail": "点击 查询 失败", "weight": 2.5}],
            "layers": {"env": 0.0, "ui": 2.5, "api": 0.0, "data": 0.0, "visual": 0.0},
            "summary": "主故障层 ui（置信度 0.86）",
        },
        "step_checkpoints": {
            "schema_version": 1, "evaluated": 1, "status": "FAILED", "passed": False,
            "failed": [1], "inconclusive": [],
            "steps": [{"step_index": 1, "action": "click", "status": "FAILED",
                       "checks": [{"kind": "oracle", "id": "O-1", "status": "FAILED",
                                   "detail": "ui.rows 期望 1, 实际 0"}],
                       "timed_out": False}],
        },
    }]}
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False),
                                          encoding="utf-8")
    report = render_summary(run_dir).read_text(encoding="utf-8")
    assert "故障层归因" in report
    assert "主故障层 ui" in report and "置信度 0.86" in report
    assert "action_failed" in report and "主故障层 ui（置信度 0.86）" in report
    assert "步骤检查点" in report
    assert "FAILED · 评估 1 步 · 未通过 step [1]" in report
    assert "oracle:FAILED" in report


# ───────────────────────── case_feedback detail 注入 ─────────────────────────


def _feedback_row(**extra) -> dict:
    row = {
        "case_id": "TC-FB-1", "verdict": "FAIL", "status": "FAILED",
        "acceptance": {"results": [{
            "kind": "equals", "v2_id": "O-1", "source": "列表展示", "expected": True,
            "actual": False, "passed": False, "gating": True,
        }], "gate": {"rows": []}},
        "execution": {"actions_replayed": [{
            "step": 1, "action": {"action": "click", "target": "查询", "selector": "button"},
            "ok": False, "error": "locator not found",
        }]},
    }
    row.update(extra)
    return row


def test_feedback_issues_attach_lazy_fault_layer_to_detail():
    issues = feedback_issues(_feedback_row(), "run-fb-1")
    assert issues, "失败行必须产出归因 issue"
    assert any(item["code"] == "RUNTIME_ASSERTION_FAILED" for item in issues)
    assert any(item["code"] == "RUNTIME_SELECTOR_FAILED" for item in issues)
    for issue in issues:
        triple = issue["detail"]["fault_layer"]
        assert triple["primary_layer"] == "ui"
        assert triple["confidence"] > 0
        assert triple["summary"]


def test_feedback_issues_prefer_precomputed_fault_layer_and_cover_fallback():
    precomputed = {"primary_layer": "env", "confidence": 0.9, "summary": "主故障层 env",
                   "chain": [], "layers": {}}
    issues = feedback_issues(_feedback_row(fault_layer=precomputed), "run-fb-2")
    for issue in issues:
        assert issue["detail"]["fault_layer"] == {
            "primary_layer": "env", "confidence": 0.9, "summary": "主故障层 env"}

    fallback = feedback_issues({
        "case_id": "TC-FB-2", "verdict": "FAIL", "status": "FAILED",
        "reason": "no safe semantic path for 新建按钮",
        "acceptance": {"results": [], "gate": {"rows": []}},
        "execution": {"actions_replayed": []},
        "layers": {"api": {"status": "FAILED", "results": [
            {"id": "A-1", "status": "FAILED", "expected": 1, "actual": 0}]}},
    }, "run-fb-3")
    assert len(fallback) == 1
    assert fallback[0]["detail"]["fault_layer"]["primary_layer"] == "api"

    passing = feedback_issues({"case_id": "TC-FB-3", "verdict": "PASS",
                               "status": "PASSED"}, "run-fb-4")
    assert passing == []


# ───────────────────────── runtime checkpoint_step 打标 ─────────────────────────


def test_runtime_tags_checkpoint_step_on_step_and_final_observations(tmp_path):
    from core.agent_test_intake import AgentTestPlan
    from core.ui_agent.runtime import AgentRuntime
    from playwright.sync_api import sync_playwright

    html = tmp_path / "cp.html"
    html.write_text("<button>查询</button><h1>列表</h1><p>订单 1</p>", encoding="utf-8")
    plan = AgentTestPlan(
        plan_id="cp", title="checkpoint 打标", url=html.as_uri(), role="default",
        risk_policy="read_only",
        actions=[
            {"action": "click", "text": "查询", "step_index": 1},
            {"action": "observe", "target": "current_page", "step_index": 2},
        ],
        oracles=[], source_instruction="查询订单",
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            result = AgentRuntime(max_steps=4).run(page, plan, tmp_path / "evidence")
        finally:
            browser.close()
    marked = [item.get("checkpoint_step") for item in result.observations
              if "checkpoint_step" in item]
    assert 1 in marked, result.observations
    assert 2 in marked, marked
    # 首个 before 观察不属于任何步骤,不应被打标
    assert "checkpoint_step" not in result.observations[0]
