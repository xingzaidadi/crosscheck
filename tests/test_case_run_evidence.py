"""A3 报告证据串联:执行证据复制进报告目录、路径全相对、缺失显式告警。"""
from __future__ import annotations

from pathlib import Path

import pytest

from core.run_report import _evidence_html
from scripts.case_run import _stash_evidence, _trace_rel


def _fake_agent_run(tmp_path: Path) -> Path:
    agent = tmp_path / "agent-run"
    evidence = agent / "evidence"
    evidence.mkdir(parents=True)
    (evidence / "before.png").write_bytes(b"png-before")
    (evidence / "after.png").write_bytes(b"png-after")
    (evidence / "step-01.png").write_bytes(b"png-step-1")
    (evidence / "step-02.png").write_bytes(b"png-step-2")
    (evidence / "after.html").write_text("<html>after</html>", encoding="utf-8")
    (evidence / "trace.json").write_text('{"status": "PASSED"}', encoding="utf-8")
    (evidence / "api-events.json").write_text("[]", encoding="utf-8")
    (evidence / "planner-decisions.json").write_text("[]", encoding="utf-8")
    (evidence / "api-bodies").mkdir()
    (evidence / "api-bodies" / "req-1.json").write_text("{}", encoding="utf-8")
    (evidence / "downloads").mkdir()
    (evidence / "downloads" / "导出.xlsx").write_bytes(b"xlsx")
    return agent


def test_stash_evidence_copies_everything_with_relative_paths(tmp_path):
    agent = _fake_agent_run(tmp_path)
    report = tmp_path / "report"
    report.mkdir()
    evidence = _stash_evidence({"report_dir": str(agent)}, report, "TC01")

    assert evidence["missing"] == []
    assert evidence["screenshots"] == [
        "cases/TC01/before.png", "cases/TC01/after.png",
        "cases/TC01/step-01.png", "cases/TC01/step-02.png",
    ]
    assert evidence["html"] == "cases/TC01/after.html"
    assert "cases/TC01/trace.json" in evidence["data"]
    assert "cases/TC01/api-bodies/req-1.json" in evidence["data"]
    assert "cases/TC01/downloads/导出.xlsx" in evidence["data"]
    for rel in evidence["screenshots"] + evidence["data"] + [evidence["html"]]:
        assert not Path(rel).is_absolute()
        assert (report / rel).is_file(), rel
    assert _trace_rel(evidence) == "cases/TC01/trace.json"


def test_rendered_evidence_has_clickable_screenshots_and_no_missing(tmp_path):
    agent = _fake_agent_run(tmp_path)
    report = tmp_path / "report"
    report.mkdir()
    evidence = _stash_evidence({"report_dir": str(agent)}, report, "TC01")
    html = _evidence_html(evidence, report)
    assert html.count("<img") == 4
    assert "缺失证据" not in html
    assert str(tmp_path).replace("\\", "/") not in html  # 不泄露绝对路径


def test_missing_agent_dir_is_reported_not_silent(tmp_path):
    report = tmp_path / "report"
    report.mkdir()
    evidence = _stash_evidence({"report_dir": str(tmp_path / "nope")}, report, "TC02")
    assert evidence["screenshots"] == [] and evidence["data"] == []
    assert evidence["missing"] and "运行目录" in evidence["missing"][0]
    assert "缺失证据" in _evidence_html(evidence, report)


def test_executed_case_without_screenshot_flags_it(tmp_path):
    agent = tmp_path / "agent-run"
    (agent / "evidence").mkdir(parents=True)
    (agent / "evidence" / "trace.json").write_text("{}", encoding="utf-8")
    report = tmp_path / "report"
    report.mkdir()
    evidence = _stash_evidence({"report_dir": str(agent)}, report, "TC03")
    assert "无截图" in evidence["missing"]


def test_report_case_keeps_trace_and_full_evidence():
    from core.case_execution import to_report_case

    evidence = {"screenshots": ["cases/TC01/after.png"],
                "data": ["cases/TC01/trace.json"], "missing": []}
    row = to_report_case({"case_id": "TC01", "title": "t"},
                         {"status": "PASSED", "execution": {"assertions": []}},
                         evidence=evidence)
    assert row["evidence"]["trace"] == "cases/TC01/trace.json"
    assert row["evidence"]["screenshots"] == ["cases/TC01/after.png"]

    legacy = to_report_case({"case_id": "TC01", "title": "t"},
                            {"status": "PASSED", "execution": {"assertions": []}},
                            trace_rel="cases/TC01/trace.json")
    assert legacy["evidence"] == {"trace": "cases/TC01/trace.json"}