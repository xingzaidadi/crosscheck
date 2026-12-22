"""P1-3 严格断言占比执行期门禁 + P2-2 多轮重复执行 flaky 检测。

锁死三件事:
  1. ``evaluate_strict_gate``:阈值 0~1、无断言不放行、优先用声明的 oracle 口径;
  2. ``case-run --min-strict-ratio`` 在散文与 --compiled 两条执行链都把整轮判 FAILED,
     并在 summary.quality_gate 留档(用例本身 verdict 不被篡改);
  3. ``case-run --repeat N``:每轮独立 run_id 与证据子目录,跨轮 verdict 不一致的
     用例进 summary.stability.flaky,并在 run_quality 里扣分。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import scripts.case_run as case_run


# ── evaluate_strict_gate 纯函数 ────────────────────────────────────


def test_gate_is_disabled_without_threshold():
    assert case_run.evaluate_strict_gate([{"strict_oracles": 1}], None) is None


def test_gate_passes_when_strict_ratio_meets_threshold():
    gate = case_run.evaluate_strict_gate(
        [{"strict_oracles": 2, "weak_oracles": 0}], 1.0)
    assert gate["status"] == "PASSED", gate
    assert gate["ratio"] == 1.0 and gate["strict"] == 2 and gate["weak"] == 0
    assert gate["threshold"] == 1.0 and gate["name"] == "min_strict_ratio"
    assert gate["message"] == ""


def test_gate_fails_when_weak_oracles_dilute_ratio():
    gate = case_run.evaluate_strict_gate(
        [{"strict_oracles": 1, "weak_oracles": 3}], 0.5)
    assert gate["status"] == "FAILED"
    assert gate["ratio"] == 0.25
    assert "低于阈值" in gate["message"] and "25%" in gate["message"]
    assert "50%" in gate["message"]


def test_gate_boundary_ratio_equal_to_threshold_passes():
    gate = case_run.evaluate_strict_gate(
        [{"strict_oracles": 1, "weak_oracles": 3}], 0.25)
    assert gate["status"] == "PASSED", gate


def test_gate_falls_back_to_executed_assertions_without_oracle_counts():
    """散文用例行没有 strict_oracles/weak_oracles,按 acceptance.results 的 gating 行统计。"""
    rows = [{"acceptance": {"results": [{"gating": True}, {"gating": False}]}}]
    gate = case_run.evaluate_strict_gate(rows, 0.5)
    assert gate["status"] == "PASSED" and gate["ratio"] == 0.5
    weak_only = [{"acceptance": {"results": [{"gating": False}, {"gating": False}]}}]
    gate = case_run.evaluate_strict_gate(weak_only, 0.5)
    assert gate["status"] == "FAILED" and gate["ratio"] == 0.0


def test_gate_without_any_assertion_never_passes():
    gate = case_run.evaluate_strict_gate([], 0.5)
    assert gate["status"] == "FAILED"
    assert gate["ratio"] is None
    assert "没有任何可统计的断言" in gate["message"]


def test_gate_rejects_out_of_range_threshold():
    for bad in (-0.01, 1.01, 2):
        with pytest.raises(ValueError, match="0 到 1"):
            case_run.evaluate_strict_gate([{"strict_oracles": 1}], bad)


def _cli_rejects(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["case_run.py", "--cases", "x", *argv])
    with pytest.raises(SystemExit) as exc:
        case_run.main()
    assert exc.value.code == 2


def test_cli_validates_new_arguments(monkeypatch):
    _cli_rejects(monkeypatch, "--min-strict-ratio", "1.5")
    _cli_rejects(monkeypatch, "--min-strict-ratio", "-0.1")
    _cli_rejects(monkeypatch, "--repeat", "0")
    _cli_rejects(monkeypatch, "--repeat", "21")


# ── 散文执行链 ────────────────────────────────────────────────────

def _prose_args(tmp_path: Path, **overrides) -> argparse.Namespace:
    base = dict(
        cases=str(tmp_path / "cases.csv"), url="https://example.test/list",
        workspace=str(tmp_path / "ws"), compiled=False, source=None, only=None,
        role="default", risk_policy="read_only", allow_write=False, write_scope="",
        allow_destructive=False, run_id="r1", max_steps=10, headed=False,
        no_persist=True, no_session_refresh=True, interactive_login=True,
        plan_only=False, confirmations=None, session=None, ui_only=True,
        min_strict_ratio=None, repeat=1,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _agent_report(req, *, assertions: list[dict]) -> dict:
    """在 workspace 下造一份 agent 运行目录(含 trace.json),让证据落盘可核对。"""
    agent_dir = Path(req.workspace) / "agent-runs" / str(req.run_id)
    evidence = agent_dir / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "trace.json").write_text("{}", encoding="utf-8")
    status = "PASSED" if all(row.get("passed") for row in assertions) else "FAILED"
    return {"status": status, "run_id": req.run_id, "report_dir": str(agent_dir),
            "execution": {"status": status, "actions": [], "assertions": assertions,
                          "duration_s": 0.1}}


def _pass_assertions(weak: int = 0) -> list[dict]:
    rows = [{"kind": "text_equals", "value": "A001", "passed": True,
             "gating": True, "source": "“A001”显示"}]
    rows += [{"kind": "text_contains", "value": "订单", "passed": True,
              "gating": False, "source": "弱·辅助"} for _ in range(weak)]
    return rows


def test_prose_min_strict_ratio_fails_run_but_keeps_case_verdict(monkeypatch, tmp_path: Path):
    cases = tmp_path / "cases.csv"
    cases.write_text(
        "name,steps_text,expected_text\n"
        "TC01 查询订单,打开订单列表页面,页面显示 A001\n"
        "TC02 查看标题,打开订单列表页面,显示“订单”\n", encoding="utf-8")
    calls = []

    def fake(req):
        calls.append(req)
        weak = 1 if "订单”" in req.instruction else 0
        return _agent_report(req, assertions=_pass_assertions(weak=weak))

    monkeypatch.setattr(case_run, "run_agent_test", fake)

    out = case_run.execute(_prose_args(tmp_path, min_strict_ratio=0.8))

    # 严格 2 / 弱 1 → 0.667 < 0.8:整轮 FAILED,但每条用例本身仍是 PASS(不篡改 verdict)。
    assert out["status"] == "FAILED", out
    assert out["quality_gate"]["status"] == "FAILED"
    assert out["quality_gate"]["ratio"] == pytest.approx(0.6667)
    assert out["quality_gate"]["strict"] == 2 and out["quality_gate"]["weak"] == 1
    assert out["counts"] == {"PASS": 2}
    report_dir = Path(out["report_dir"])
    summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "FAILED"
    assert summary["quality_gate"]["status"] == "FAILED"
    assert [row["verdict"] for row in summary["cases"]] == ["PASS", "PASS"]


def test_prose_min_strict_ratio_passes_when_threshold_met(monkeypatch, tmp_path: Path):
    cases = tmp_path / "cases.csv"
    cases.write_text("name,steps_text,expected_text\n"
                     "TC01 查询订单,打开订单列表页面,页面显示 A001\n", encoding="utf-8")

    def fake(req):
        return _agent_report(req, assertions=_pass_assertions(weak=1))

    monkeypatch.setattr(case_run, "run_agent_test", fake)

    out = case_run.execute(_prose_args(tmp_path, min_strict_ratio=0.5))
    assert out["status"] == "PASSED", out
    assert out["quality_gate"]["status"] == "PASSED"
    assert out["quality_gate"]["ratio"] == 0.5


# ── --compiled 执行链 ─────────────────────────────────────────────

def _v2_case(case_id: str, *, oracles: list[dict], requirements: list[str] | None = None,
             issues: list[dict] | None = None) -> dict:
    case = {
        "schema_version": 2,
        "case_id": case_id,
        "title": case_id,
        "traceability": {"requirements": list(requirements or []), "rules": [], "risks": []},
        "intent": {"under_test": case_id},
        "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {"url": "https://x.test/list"}},
        "oracles": oracles,
        "steps": [{"action": "page", "target": "https://x.test/list"}],
    }
    if issues:
        case["issues"] = issues
    return case


_STRICT_ORACLE = {
    "id": "A-STRICT", "proof": "ui", "operator": "equals", "kind": "text_equals",
    "subject": "标题", "expected": "订单列表", "source": "标题为订单列表",
    "exec": {"kind": "text_equals", "value": "订单列表", "expected": "订单列表",
             "source": "标题为订单列表"},
}
_WEAK_ORACLE = {
    "id": "A-WEAK", "proof": "ui", "operator": "contains", "kind": "text_contains",
    "subject": "标题", "expected": "订单", "source": "标题包含订单",
    "exec": {"kind": "text_contains", "value": "订单", "expected": "订单",
             "source": "标题包含订单"},
}


def _compiled_args(tmp_path: Path, compiled: Path, **overrides) -> SimpleNamespace:
    base = dict(
        cases=str(compiled), url="", workspace=str(tmp_path / "ws"), compiled=True,
        only=None, role="default", risk_policy="read_only", allow_write=False,
        write_scope="", run_id="gate-run", max_steps=10, headed=False, no_persist=True,
        no_session_refresh=True, session=None, plan_only=False, source=None,
        min_strict_ratio=None, repeat=1,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _write_compiled(root: Path, cases: list[dict]) -> Path:
    compiled = root / "compiled"
    compiled.mkdir()
    for case in cases:
        (compiled / f"{case['case_id']}.yaml").write_text(
            yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return compiled


def _compiled_fake(seen: list):
    def fake(req):
        seen.append(req)
        assertions = [{"v2_id": item.get("v2_id"), "source": item.get("source"),
                       "gating": item.get("gating", False), "passed": True}
                      for item in req.plan.oracles if item.get("proof", "ui") == "ui"]
        return _agent_report(req, assertions=assertions)
    return fake


def test_compiled_min_strict_ratio_gate_and_requirement_traceability(tmp_path, monkeypatch):
    cases = [
        _v2_case("TC-STRICT", oracles=[_STRICT_ORACLE], requirements=["PRD-1"]),
        _v2_case("TC-WEAK", oracles=[_WEAK_ORACLE], requirements=["PRD-2"]),
        # 带阻断诊断的用例不执行 → 它的需求条目不能被算作已覆盖。
        _v2_case("TC-BLOCKED", oracles=[_STRICT_ORACLE], requirements=["PRD-3"],
                 issues=[{"code": "NEEDS_VALUE", "message": "缺少输入值"}]),
    ]
    compiled = _write_compiled(tmp_path, cases)
    seen: list = []
    monkeypatch.setattr(case_run, "run_agent_test", _compiled_fake(seen))

    out = case_run.execute(_compiled_args(tmp_path, compiled, min_strict_ratio=0.8))

    # 声明的严格 2 / 弱 1 → 0.667 < 0.8
    assert out["status"] == "FAILED", out
    gate = out["quality_gate"]
    assert gate["status"] == "FAILED"
    assert gate["strict"] == 2 and gate["weak"] == 1
    assert gate["ratio"] == pytest.approx(0.6667)
    summary = json.loads((Path(out["report_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "FAILED" and summary["quality_gate"]["status"] == "FAILED"
    by_id = {row["case_id"]: row for row in summary["cases"]}
    assert by_id["TC-STRICT"]["requirements"] == ["PRD-1"]
    assert by_id["TC-WEAK"]["requirements"] == ["PRD-2"]
    assert by_id["TC-STRICT"]["verdict"] == "PASS"
    req = summary["run_quality"]["facts"]["coverage"]["requirements"]
    assert req["total"] == 3
    # 只有严格断言且可判定的 TC-STRICT 覆盖 PRD-1;弱断言用例(INCONCLUSIVE)
    # 与未执行的阻断用例都不能算覆盖。
    assert req["covered"] == 1, req
    assert req["uncovered"] == ["PRD-2", "PRD-3"], req
    assert req["rate"] == pytest.approx(round(1 / 3, 4))
    assert any("PRD-3" in item for item in summary["run_quality"]["findings"])
    assert (Path(out["report_dir"]) / "run_quality.json").is_file()


def test_compiled_without_threshold_has_no_quality_gate(tmp_path, monkeypatch):
    compiled = _write_compiled(
        tmp_path, [_v2_case("TC-STRICT", oracles=[_STRICT_ORACLE])])
    seen: list = []
    monkeypatch.setattr(case_run, "run_agent_test", _compiled_fake(seen))
    out = case_run.execute(_compiled_args(tmp_path, compiled))
    assert out["status"] == "PASSED", out
    assert "quality_gate" not in out
    summary = json.loads((Path(out["report_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert "quality_gate" not in summary


# ── --repeat 多轮 / flaky ─────────────────────────────────────────

def test_prose_repeat_marks_inconsistent_verdicts_flaky(monkeypatch, tmp_path: Path):
    cases = tmp_path / "cases.csv"
    cases.write_text("name,steps_text,expected_text\n"
                     "TC01 查询订单,打开订单列表页面,页面显示 A001\n", encoding="utf-8")
    seen = []

    def fake(req):
        seen.append(req.run_id)
        if str(req.run_id).endswith("-r2"):
            return _agent_report(req, assertions=[{
                "kind": "text_equals", "value": "A001", "passed": False,
                "gating": True, "source": "“A001”显示"}])
        return _agent_report(req, assertions=_pass_assertions())

    monkeypatch.setattr(case_run, "run_agent_test", fake)

    out = case_run.execute(_prose_args(tmp_path, repeat=2))

    assert len(seen) == 2 and seen[0] != seen[1]
    assert seen[1].endswith("-r2")
    stability = out["stability"]
    assert stability["repeat"] == 2
    assert stability["flaky_count"] == 1
    assert stability["flaky"] == [{"case_id": "TC01", "verdicts": ["PASS", "FAIL"]}]
    report_dir = Path(out["report_dir"])
    assert (report_dir / "cases" / "001-TC01" / "trace.json").is_file()
    assert (report_dir / "cases" / "001-TC01" / "round-2" / "trace.json").is_file()
    summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["stability"]["flaky_count"] == 1
    penalties = {item["kind"]: item for item in summary["run_quality"]["penalties"]}
    assert penalties["flaky"]["count"] == 1 and penalties["flaky"]["points"] == 3
    assert summary["run_quality"]["facts"]["flaky_cases"] == 1


def test_compiled_repeat_stable_run_has_no_flaky(tmp_path, monkeypatch):
    compiled = _write_compiled(
        tmp_path, [_v2_case("TC-STRICT", oracles=[_STRICT_ORACLE])])
    seen: list = []
    monkeypatch.setattr(case_run, "run_agent_test", _compiled_fake(seen))

    out = case_run.execute(_compiled_args(tmp_path, compiled, repeat=2))

    assert len(seen) == 2
    assert seen[1].run_id.endswith("-r2")
    assert out["stability"] == {"repeat": 2, "flaky": [], "flaky_count": 0}
    assert out["status"] == "PASSED", out
    report_dir = Path(out["report_dir"])
    assert (report_dir / "cases" / "TC-STRICT" / "round-2" / "trace.json").is_file()
    assert not any(item["kind"] == "flaky"
                   for item in out["run_quality"]["penalties"])


def test_repeat_count_bounds():
    assert case_run._repeat_count(SimpleNamespace(repeat=20)) == 20
    for bad in (0, 21):
        with pytest.raises(ValueError, match="1 到 20"):
            case_run._repeat_count(SimpleNamespace(repeat=bad))
