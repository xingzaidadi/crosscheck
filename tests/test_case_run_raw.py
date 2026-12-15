"""case-run 散文用例路径:必须真执行、落 summary cases、出 HTML 报告。

这一层专门守住"68 条用例执行数量为 0"的回归:每条可执行用例都要进 summary,
未执行的用例要如实标 DEFERRED,而不是从报告里消失或被当成 PASS。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def _args(tmp_path: Path, **overrides) -> argparse.Namespace:
    base = dict(
        cases=str(tmp_path / "cases.csv"), url="https://example.test/list",
        workspace=str(tmp_path / "ws"), compiled=False, source=None, only=None,
        role="default", risk_policy="read_only", allow_write=False, write_scope="",
        allow_destructive=False, run_id="r1", max_steps=10, headed=False,
        no_persist=True, no_session_refresh=True, interactive_login=True,
        plan_only=False, confirmations=None, session=None, ui_only=True,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _fake_pass(req):
    return {
        "status": "PASSED",
        "run_id": req.run_id,
        "execution": {
            "status": "PASSED",
            "actions": [{"action": {"action": "reach", "target": "订单列表"}, "ok": True}],
            "assertions": [{"kind": "visibility", "value": "A001", "passed": True,
                            "gating": True, "source": "“A001”显示"}],
            "duration_s": 0.1,
        },
        "report_dir": "",
    }


def test_case_run_raw_executes_every_case_and_renders_report(monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run

    cases = tmp_path / "cases.csv"
    cases.write_text(
        "name,steps_text,expected_text\n"
        "TC01 查询订单,打开订单列表页面,页面显示 A001\n"
        "TC-E1 查看详情,打开订单详情,显示“订单编号”\n", encoding="utf-8")
    seen = []

    def fake(req):
        seen.append(req)
        return _fake_pass(req)

    monkeypatch.setattr(case_run, "run_agent_test", fake)

    out = case_run.execute(_args(tmp_path))

    assert out["status"] == "PASSED", out
    assert len(seen) == 2
    assert "“A001”显示" in seen[0].instruction
    assert "“页面”显示" not in seen[0].instruction
    report_dir = Path(out["report_dir"])
    summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    assert [row["case_id"] for row in summary["cases"]] == ["TC01", "TC-E1"]
    assert summary["counts"] == {"PASS": 2}
    assert summary["total"] == 2 and summary["pass"] == 2
    assert (report_dir / "report.html").is_file()
    assert not summary.get("report_error")
    assert out["report"].endswith("report.html")


def test_case_run_ui_only_marks_non_ui_cases_deferred_without_running(
        monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run

    cases = tmp_path / "cases.csv"
    cases.write_text(
        "name,steps_text,expected_text\n"
        "TC01 查询订单,打开订单列表页面,显示“订单列表”\n"
        "TC02 查询接口,调用 GET /api/orders 接口,返回 200\n", encoding="utf-8")
    seen = []

    def fake(req):
        seen.append(req)
        return _fake_pass(req)

    monkeypatch.setattr(case_run, "run_agent_test", fake)

    out = case_run.execute(_args(tmp_path))

    assert len(seen) == 1, "非 UI 用例不能进入浏览器执行"
    summary = json.loads((Path(out["report_dir"]) / "summary.json").read_text(encoding="utf-8"))
    by_id = {row["case_id"]: row for row in summary["cases"]}
    assert by_id["TC01"]["verdict"] == "PASS"
    assert by_id["TC02"]["verdict"] == "DEFERRED"
    assert summary["counts"] == {"PASS": 1, "DEFERRED": 1}
    assert summary["total"] == 2


def test_case_run_still_renders_when_agent_returns_inconclusive(monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run

    cases = tmp_path / "cases.csv"
    cases.write_text("name,steps_text,expected_text\nTC01 查询,查询订单,显示查不到\n",
                     encoding="utf-8")

    def fake(req):
        return {"status": "INCONCLUSIVE", "run_id": req.run_id,
                "execution": {"status": "INCONCLUSIVE", "actions": [], "assertions": [],
                              "error": "no objective UI assertions were executed"},
                "report_dir": ""}

    monkeypatch.setattr(case_run, "run_agent_test", fake)

    out = case_run.execute(_args(tmp_path))

    summary = json.loads((Path(out["report_dir"]) / "summary.json").read_text(encoding="utf-8"))
    row = summary["cases"][0]
    assert row["verdict"] == "INCONCLUSIVE"
    assert row["acceptance"]["coverage"] == 0.0
    assert "no objective UI assertions" in row["reason"]
    assert (Path(out["report_dir"]) / "report.html").is_file()
