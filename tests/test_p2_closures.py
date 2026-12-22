"""P1-8 金标回归集 / P2-9 一键闭环 / P2-10 失败归因回流。

覆盖:
1. case_feedback: 失败行 → step/selector/assertion 类 issue 回填用例 YAML(幂等、去重、不误伤 PASS、未匹配登记);
2. golden_regression: compiled + prose 两类金标集跑 case-audit + casegen + acceptance(读已记录 summary,不臆造),趋势写 history;
3. generate_and_run: 生成 → 审计 → 执行(只跑 executable)→ 失败归因回流 → report.json;无 executable 时不启动执行。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import case_feedback  # noqa: E402
from core import golden_regression  # noqa: E402
from core.case_v2 import validate_v2  # noqa: E402


def _run_script(script: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run([sys.executable, str(ROOT / script), *map(str, args)],
                          cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")


def _v2_case(case_id: str, *, operator: str = "equals", proof: str = "ui",
             issues: list | None = None, open_questions: list | None = None) -> dict:
    return {
        "schema_version": 2,
        "case_id": case_id,
        "title": f"{case_id} 列表展示",
        "traceability": {"requirements": ["REQ-1"], "rules": [], "risks": []},
        "intent": {"target_object": "列表页", "target_action": "view",
                   "scenario": "read_only", "under_test": f"{case_id} 验证列表"},
        "preconditions": [],
        "actors": ["tester"],
        "action": {"capability": "ui", "inputs": {}},
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": [{
            "id": "A-001", "subject": "列表", "operator": operator, "expected": True,
            "proof": proof, "strength": "L2", "kind": "page_health", "source": "列表展示",
            "exec": {"id": "A-001", "kind": "page_health", "value": "列表",
                     "expected": True, "source": "列表展示", "fields": []},
        }],
        "wait": {},
        "open_questions": list(open_questions or []),
        "issues": list(issues or []),
        "risk": "read_only",
    }


def _write_case_yaml(path: Path, case: dict) -> Path:
    path.write_text(yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _read_case_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ── P2-10 失败归因回流 ─────────────────────────────────────────────

def _failed_row(case_id: str, *, results=None, gate_rows=None, actions=None,
                reason: str = "", error: str = "") -> dict:
    return {
        "case_id": case_id, "verdict": "FAIL", "status": "FAILED", "reason": reason,
        "acceptance": {"gate": {"rows": list(gate_rows or [])},
                       "results": list(results or [])},
        "execution": {"technical_verdict": "FAIL", "error": error,
                      "actions_replayed": list(actions or [])},
    }


def test_feedback_maps_failed_assertion_and_locator_step_back_to_case_issues(tmp_path):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    _write_case_yaml(cases_dir / "TC-FB-01.yaml", _v2_case("TC-FB-01"))
    _write_case_yaml(cases_dir / "TC-FB-02.yaml", _v2_case("TC-FB-02"))
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "run_id": "run-fb-1",
        "cases": [
            {"case_id": "TC-FB-01", "verdict": "PASS", "status": "PASSED",
             "acceptance": {"gate": {"rows": [{"line": "列表展示", "status": "strict",
                                               "outcome": "passed"}]},
                            "results": [{"kind": "page_health", "source": "列表展示",
                                         "passed": True, "gating": True}]},
             "execution": {"actions_replayed": []}},
            _failed_row(
                "TC-FB-02",
                results=[{"kind": "page_size", "value": "10 条/页", "expected": True,
                          "source": "每页控件显示每页 10 条", "gating": True,
                          "v2_id": "A-005", "actual": False, "passed": False}],
                gate_rows=[{"line": "每页控件显示每页 10 条", "status": "strict",
                            "outcome": "failed"}],
                actions=[{"step": 1, "plan_kind": "act", "ok": False,
                          "action": {"action": "click", "target": "筛选按钮",
                                     "selector": "button.filter"},
                          "error": "元素不存在: button.filter"}],
            ),
            _failed_row("TC-FB-99", reason="no safe semantic path for 新建按钮"),
        ],
    }, ensure_ascii=False), encoding="utf-8")

    report = case_feedback.apply_feedback(cases_dir, summary)

    assert report["run_id"] == "run-fb-1"
    assert report["failed_rows"] == 2
    assert report["issues_added"] == 2
    assert report["updated_cases"] == ["TC-FB-02"]
    assert report["by_code"] == {"RUNTIME_ASSERTION_FAILED": 1, "RUNTIME_SELECTOR_FAILED": 1}
    assert [item["case_id"] for item in report["unmatched"]] == ["TC-FB-99"]

    # PASS 行不被动
    assert _read_case_yaml(cases_dir / "TC-FB-01.yaml")["issues"] == []

    failed = _read_case_yaml(cases_dir / "TC-FB-02.yaml")
    assert validate_v2(failed) == []
    codes = [item["code"] for item in failed["issues"]]
    assert codes == ["RUNTIME_ASSERTION_FAILED", "RUNTIME_SELECTOR_FAILED"]
    assertion, selector = failed["issues"]
    assert assertion["line"] == "每页控件显示每页 10 条"
    assert "run-fb-1" in assertion["message"]
    assert assertion["origin"] == "runtime_feedback"
    assert assertion["detail"]["v2_id"] == "A-005"
    assert assertion["detail"]["actual"] is False
    assert selector["detail"]["step"] == 1
    assert selector["detail"]["selector"] == "button.filter"
    assert selector["detail"]["bucket"] == "locator"
    assert "button.filter" in selector["message"]


def test_feedback_is_idempotent_and_deduplicates(tmp_path):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    _write_case_yaml(cases_dir / "TC-FB-02.yaml", _v2_case("TC-FB-02"))
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "run_id": "run-fb-2",
        "cases": [_failed_row("TC-FB-02", results=[{
            "kind": "page_size", "source": "每页控件显示每页 10 条", "expected": True,
            "actual": False, "passed": False, "gating": True}])],
    }, ensure_ascii=False), encoding="utf-8")

    first = case_feedback.apply_feedback(cases_dir, summary)
    second = case_feedback.apply_feedback(cases_dir, summary)

    assert first["issues_added"] == 1
    assert second["issues_added"] == 0
    assert second["skipped_existing"] == 1
    assert second["updated_cases"] == []
    assert len(_read_case_yaml(cases_dir / "TC-FB-02.yaml")["issues"]) == 1


def test_feedback_classifies_step_error_and_reason_only_failure(tmp_path):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    _write_case_yaml(cases_dir / "TC-A.yaml", _v2_case("TC-A"))
    _write_case_yaml(cases_dir / "TC-B.yaml", _v2_case("TC-B"))
    _write_case_yaml(cases_dir / "TC-C.yaml", _v2_case("TC-C"))
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({
        "run_id": "run-fb-3",
        "cases": [
            # 非定位类动作失败(超时/环境)→ step 类
            _failed_row("TC-A", actions=[{"step": 2, "ok": False,
                                          "action": {"action": "fill", "target": "搜索框"},
                                          "error": "Timeout 30000ms exceeded"}]),
            # 只有 reason 文本,且是定位类 → selector 类
            _failed_row("TC-B", reason="ASSET_MISSING: 找不到控件 新建按钮"),
            # 只有 verdict=FAIL,无任何细节 → 默认 assertion 类
            {"case_id": "TC-C", "verdict": "FAIL", "status": "FAILED", "reason": "",
             "acceptance": {"gate": {"rows": []}, "results": []},
             "execution": {"actions_replayed": []}},
        ],
    }, ensure_ascii=False), encoding="utf-8")

    report = case_feedback.apply_feedback(cases_dir, summary)

    by_case = {item["case_id"]: item["codes"] for item in report["rows"]}
    assert by_case["TC-A"] == ["RUNTIME_STEP_FAILED"]
    assert by_case["TC-B"] == ["RUNTIME_SELECTOR_FAILED"]
    assert by_case["TC-C"] == ["RUNTIME_ASSERTION_FAILED"]
    a_issue = _read_case_yaml(cases_dir / "TC-A.yaml")["issues"][0]
    assert a_issue["detail"]["step"] == 2
    assert a_issue["detail"]["action"] == "fill"


def test_feedback_accepts_report_directory_and_script_cli(tmp_path):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    _write_case_yaml(cases_dir / "TC-FB-02.yaml", _v2_case("TC-FB-02"))
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "run-dir-1",
        "cases": [_failed_row("TC-FB-02", gate_rows=[{
            "line": "每页控件显示每页 10 条", "status": "strict", "outcome": "failed"}])],
    }, ensure_ascii=False), encoding="utf-8")

    # --run 指向报告目录时自动取其中的 summary.json
    report = case_feedback.apply_feedback(cases_dir, run_dir)
    assert report["run_id"] == "run-dir-1"
    assert report["issues_added"] == 1

    # 脚本入口:新拷贝一份再走 CLI,--out 写报告文件
    cases_dir2 = tmp_path / "cases2"
    cases_dir2.mkdir()
    _write_case_yaml(cases_dir2 / "TC-FB-02.yaml", _v2_case("TC-FB-02"))
    out = tmp_path / "fb-report.json"
    done = _run_script("scripts/case_feedback.py", "--cases", str(cases_dir2),
                       "--run", str(run_dir), "--out", str(out))
    assert done.returncode == 0, done.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["issues_added"] == 1
    assert "RUNTIME_ASSERTION_FAILED" in payload["by_code"]

    missing = _run_script("scripts/case_feedback.py", "--cases", str(cases_dir2),
                          "--run", str(tmp_path / "nope.json"))
    assert missing.returncode == 2


# ── P1-8 金标回归集 ────────────────────────────────────────────────

PROFILE_DATA = {
    "site": "unit-cost-baseline",
    "base_url": "https://migou.test.mioffice.cn",
    "routes": [{"module_regex": "列表页", "page": "list",
                "url": "/purchase/cost/baseline?tab=waiting"}],
    "columns": ["成本测算编号", "状态", "报价模版", "测算对比报表", "操作", "需求单号", "车型"],
    "known_texts": ["保存", "确定", "提交", "新建", "查询"],
    "row_actions": ["查看", "编辑", "转办", "删除", "复制", "无需测算"],
    "controls": {
        "common": ["确定", "取消", "返回", "查询", "重置"],
        "list": ["新建", "复制", "查看", "编辑", "转办", "删除", "无需测算", "搜索"],
    },
    "status_text": {"DEPRECATED": "已废弃", "COMPLETED": "已完成"},
    "fixtures": {},
}


def _prose_fixture(tmp_path: Path, rows: list[tuple[str, str, str, str]]) -> tuple[Path, Path]:
    profile = tmp_path / "page.yaml"
    profile.write_text(yaml.safe_dump(PROFILE_DATA, allow_unicode=True), encoding="utf-8")
    cases = tmp_path / "cases.csv"
    lines = ["用例名称,所属模块,步骤描述,预期结果"]
    lines += [",".join(f'"{cell}"' for cell in row) for row in rows]
    cases.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return cases, profile


def test_golden_regression_scores_compiled_and_prose_sets_with_history(tmp_path):
    root = tmp_path
    workspace = root / "workspace"
    (workspace / "config").mkdir(parents=True)

    compiled = root / "compiled"
    compiled.mkdir()
    _write_case_yaml(compiled / "TC-G-01.yaml", _v2_case("TC-G-01"))
    _write_case_yaml(compiled / "TC-G-02.yaml", _v2_case("TC-G-02", operator="contains",
                                                         proof="ui"))
    recorded = root / "recorded"
    recorded.mkdir()
    (recorded / "summary.json").write_text(json.dumps({
        "run_id": "golden-rec-1", "total": 2, "pass": 1, "fail": 1, "status": "FAILED",
        "cases": [],
    }, ensure_ascii=False), encoding="utf-8")

    prose_cases, prose_profile = _prose_fixture(tmp_path, [
        ("TC-P-01 操作列", "列表页", "1. 查看待测算状态的单据操作列",
         "待测算单据显示：查看/编辑/转办/无需测算"),
    ])
    (workspace / "config" / "golden_sets.yaml").write_text(yaml.safe_dump({
        "sets": [
            {"id": "golden-compiled", "kind": "compiled", "cases": str(compiled),
             "run_report": str(recorded / "summary.json")},
            {"id": "golden-prose", "kind": "prose", "cases": str(prose_cases),
             "profile": str(prose_profile)},
        ],
    }, allow_unicode=True), encoding="utf-8")

    out = root / "out"
    history = root / "history.json"
    payload = golden_regression.run_golden(workspace=workspace, out=out, history=history)

    assert [entry["id"] for entry in payload["sets"]] == ["golden-compiled", "golden-prose"]
    by_id = {entry["id"]: entry for entry in payload["sets"]}
    assert by_id["golden-compiled"]["total"] == 2
    assert by_id["golden-compiled"]["audit"]["ready"] == 2
    assert by_id["golden-compiled"]["casegen"] is None
    assert by_id["golden-compiled"]["acceptance"]["pass_rate"] == 0.5
    assert by_id["golden-compiled"]["trend"]["strict_ratio"] == 0.5
    assert by_id["golden-compiled"]["trend"]["pass_rate"] == 0.5

    prose = by_id["golden-prose"]
    assert prose["total"] == 1
    assert prose["casegen"]["executable_rate"] == 1.0
    assert prose["casegen"]["strict_ratio"] > 0
    assert prose["acceptance"] is None
    assert prose["trend"]["pass_rate"] is None
    assert (out / "golden-regression.json").is_file()
    assert (out / "cases" / "golden-prose" / "_casegen-report.json").is_file()
    assert payload["history"]["runs"] == 1

    golden_regression.run_golden(workspace=workspace, out=out, history=history)
    runs = json.loads(history.read_text(encoding="utf-8"))["runs"]
    assert len(runs) == 2
    assert runs[-1]["trend"]["golden-compiled"]["pass_rate"] == 0.5


def test_golden_regression_default_specs_cover_two_golden_sets(tmp_path):
    if not (ROOT / "workspace" / "cases" / "成本测算·基线测算_测试用例.xlsx").is_file():
        pytest.skip("本机 workspace 缺少 cost-baseline 金标源文件")
    specs = golden_regression.load_specs(ROOT / "workspace", root=ROOT)
    by_id = {spec["id"]: spec for spec in specs}
    assert {"supplier-risk", "cost-baseline"} <= set(by_id)

    supplier = golden_regression.evaluate_set(by_id["supplier-risk"], root=ROOT)
    assert supplier["total"] == 46
    assert supplier["audit"]["total"] == 46
    # R2 口径对齐后 supplier-risk 46 条全部审计 ready(actors + 对象化 precondition 已补齐)
    assert supplier["audit"]["ready"] == 46
    assert supplier["audit"]["ready_ratio"] == 1.0
    # 已记录的真实验收 summary(45/45 PASS),不是臆造值
    assert supplier["acceptance"]["pass_rate"] == 1.0
    assert supplier["acceptance"]["total"] == 45

    cost = golden_regression.evaluate_set(by_id["cost-baseline"], root=ROOT,
                                          out_dir=tmp_path / "golden-out")
    assert cost["total"] == 68
    assert cost["casegen"]["by_status"]["executable"] >= 6
    assert cost["casegen"]["strict_ratio"] > 0
    # casegen 产出对象化 preconditions 后,precondition 审计错误归零
    assert cost["audit"]["issue_kinds"].get("precondition", 0) == 0
    assert cost["audit"]["blocked_by_open_question"] >= 1
    assert "ready_ratio_excluding_open_questions" in cost["audit"]
    assert cost["acceptance"] is None
    assert (tmp_path / "golden-out" / "cases" / "cost-baseline" / "_casegen-report.json").is_file()


def test_golden_regression_cli_filters_sets_for_ci(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "config").mkdir(parents=True)
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    _write_case_yaml(compiled / "TC-G-01.yaml", _v2_case("TC-G-01"))
    prose_cases, prose_profile = _prose_fixture(tmp_path, [
        ("TC-P-01 操作列", "列表页", "1. 查看待测算状态的单据操作列",
         "待测算单据显示：查看/编辑/转办/无需测算"),
    ])
    (workspace / "config" / "golden_sets.yaml").write_text(yaml.safe_dump({
        "sets": [
            {"id": "only-compiled", "kind": "compiled", "cases": str(compiled)},
            {"id": "only-prose", "kind": "prose", "cases": str(prose_cases),
             "profile": str(prose_profile)},
        ],
    }, allow_unicode=True), encoding="utf-8")

    out = tmp_path / "out"
    done = _run_script("scripts/golden_regression.py", "--workspace", str(workspace),
                       "--out", str(out), "--set", "only-compiled")
    assert done.returncode == 0, done.stderr
    payload = json.loads((out / "golden-regression.json").read_text(encoding="utf-8"))
    assert [entry["id"] for entry in payload["sets"]] == ["only-compiled"]
    assert payload["sets"][0]["audit"]["ready"] == 1

    unknown = _run_script("scripts/golden_regression.py", "--workspace", str(workspace),
                          "--out", str(out), "--set", "does-not-exist")
    assert unknown.returncode == 2


def test_golden_regression_ci_subset_runs_without_workspace(tmp_path):
    """CI 没有本机 workspace(被 gitignore):只跑仓库内 compiled 金标集也能出真实指标。"""
    out = tmp_path / "out"
    done = _run_script("scripts/golden_regression.py", "--workspace", str(tmp_path / "no-ws"),
                       "--out", str(out), "--set", "supplier-risk")
    assert done.returncode == 0, done.stderr
    payload = json.loads((out / "golden-regression.json").read_text(encoding="utf-8"))
    assert [entry["id"] for entry in payload["sets"]] == ["supplier-risk"]
    entry = payload["sets"][0]
    assert entry["total"] == 46
    assert entry["audit"]["total"] == 46
    # 本机有已记录的真实 summary 时读它(不臆造);CI 无该文件时保持 None
    if entry["acceptance"] is not None:
        assert entry["acceptance"]["source"].endswith("summary.json")


def test_golden_regression_cli_script_writes_report(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "config").mkdir(parents=True)
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    _write_case_yaml(compiled / "TC-G-01.yaml", _v2_case("TC-G-01"))
    (workspace / "config" / "golden_sets.yaml").write_text(yaml.safe_dump({
        "sets": [{"id": "only-compiled", "kind": "compiled", "cases": str(compiled)}],
    }, allow_unicode=True), encoding="utf-8")

    out = tmp_path / "out"
    history = tmp_path / "history.json"
    done = _run_script("scripts/golden_regression.py", "--workspace", str(workspace),
                       "--out", str(out), "--history", str(history))
    assert done.returncode == 0, done.stderr
    payload = json.loads((out / "golden-regression.json").read_text(encoding="utf-8"))
    assert payload["sets"][0]["id"] == "only-compiled"
    assert payload["sets"][0]["audit"]["ready"] == 1
    assert len(json.loads(history.read_text(encoding="utf-8"))["runs"]) == 1


# ── P2-9 一键闭环 ─────────────────────────────────────────────────

def test_generate_and_run_orchestrates_generate_audit_execute_feedback(tmp_path):
    from scripts import generate_and_run

    cases_file, profile_file = _prose_fixture(tmp_path, [
        ("TC-GR-01 操作列", "列表页", "1. 查看待测算状态的单据操作列",
         "待测算单据显示：查看/编辑/转办/无需测算"),
        ("TC-GR-02 模糊预期", "列表页", "1. 查看列表", "页面正常显示"),
    ])
    workspace = tmp_path / "ws"
    out = tmp_path / "out"
    seen: dict = {}

    def fake_runner(ns):
        seen["ns"] = ns
        report_dir = Path(ns.workspace) / "reports" / "case-runs" / ns.run_id
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "summary.json").write_text(json.dumps({
            "run_id": ns.run_id, "status": "FAILED", "total": 1, "pass": 0, "fail": 1,
            "cases": [_failed_row(
                "TC-GR-01",
                results=[{"kind": "visibility", "value": "查看", "expected": True,
                          "source": "待测算单据显示：查看/编辑/转办/无需测算",
                          "gating": True, "v2_id": "A-001", "actual": False, "passed": False}],
                gate_rows=[{"line": "待测算单据显示：查看/编辑/转办/无需测算",
                            "status": "strict", "outcome": "failed"}],
            )],
        }, ensure_ascii=False), encoding="utf-8")
        return {"verdict": "FAIL", "report_dir": str(report_dir), "execution_status": "FAILED"}

    args = SimpleNamespace(
        url="https://migou.test.mioffice.cn", cases=str(cases_file), profile=str(profile_file),
        workspace=str(workspace), source=[], out=str(out), run_id="gr-1", only=None,
        allow_write=True, read_only=True, min_strict_ratio=None, repeat=None, headed=False)
    payload = generate_and_run.run(args, runner=fake_runner)

    # 生成 + 审计
    assert payload["generation"]["total"] == 2
    assert payload["generation"]["by_status"] == {"executable": 1, "needs_review": 1}
    assert payload["audit"]["total"] == 2
    assert payload["audit"]["ready"] == 0  # open_questions 计 error,如实反映
    # 执行只传 executable 用例,且写开关被归一化成 read_only
    ns = seen["ns"]
    assert ns.compiled is True
    assert ns.only == "TC-GR-01"
    assert ns.cases == str(out / "cases")
    assert ns.risk_policy == "read_only" and ns.allow_write is False
    assert payload["execution"]["verdict"] == "FAIL"
    assert payload["execution"]["total"] == 1
    assert payload["execution"]["pass_rate"] == 0.0
    # 失败归因回流写回生成用例
    assert payload["feedback"]["issues_added"] == 1
    assert payload["feedback"]["updated_cases"] == ["TC-GR-01"]
    updated = _read_case_yaml(out / "cases" / "TC-GR-01.yaml")
    # 生成期 issues(受限断言等)保留,回流条目追加在末尾
    assert updated["issues"][-1]["code"] == "RUNTIME_ASSERTION_FAILED"
    assert updated["issues"][-1]["origin"] == "runtime_feedback"
    assert any(item["code"] == "RESTRICTED_ORACLE" for item in updated["issues"])
    # 产物落盘
    for name in ("casegen-report.json", "audit-report.json", "feedback-report.json", "report.json"):
        assert (out / name).is_file(), name
    assert json.loads((out / "report.json").read_text(encoding="utf-8"))["run_id"] == "gr-1"


def test_generate_and_run_cli_skips_execution_without_executable_cases(tmp_path):
    cases_file, profile_file = _prose_fixture(tmp_path, [
        ("TC-GR-03 模糊预期", "列表页", "1. 查看列表", "页面正常显示"),
    ])
    out = tmp_path / "out-skip"
    done = _run_script("scripts/generate_and_run.py", "--url", "https://migou.test.mioffice.cn",
                       "--cases", str(cases_file), "--profile", str(profile_file),
                       "--workspace", str(tmp_path / "ws"), "--out", str(out),
                       "--run-id", "gr-skip", "--read-only")
    assert done.returncode == 0, done.stderr
    payload = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert payload["generation"]["total"] == 1
    assert payload["generation"]["by_status"] == {"needs_review": 1}
    assert payload["execution"]["status"] == "SKIPPED"
    assert payload["feedback"] is None
    assert (out / "cases" / "TC-GR-03.yaml").is_file()


def main() -> None:
    """脚本入口(acceptance_matrix 以 `python tests/test_p2_closures.py` 作为证据运行)。"""
    import tempfile

    tests = [
        test_feedback_maps_failed_assertion_and_locator_step_back_to_case_issues,
        test_feedback_is_idempotent_and_deduplicates,
        test_feedback_classifies_step_error_and_reason_only_failure,
        test_feedback_accepts_report_directory_and_script_cli,
        test_golden_regression_scores_compiled_and_prose_sets_with_history,
        test_golden_regression_cli_filters_sets_for_ci,
        test_golden_regression_ci_subset_runs_without_workspace,
        test_golden_regression_cli_script_writes_report,
        test_generate_and_run_orchestrates_generate_audit_execute_feedback,
        test_generate_and_run_cli_skips_execution_without_executable_cases,
    ]
    if (ROOT / "workspace" / "cases" / "成本测算·基线测算_测试用例.xlsx").is_file():
        tests.append(test_golden_regression_default_specs_cover_two_golden_sets)
    for test in tests:
        with tempfile.TemporaryDirectory() as directory:
            test(Path(directory))
    print("p1-8 golden regression / p2-9 generate-and-run / p2-10 feedback passed")


if __name__ == "__main__":
    main()
