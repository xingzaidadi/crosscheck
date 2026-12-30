"""acceptance_run:一次调用完成"执行 + 自验收",并写出可复核的判定文件。"""
from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from scripts import acceptance_run


def _args(tmp_path: Path) -> Namespace:
    return Namespace(
        url="https://example.test/list",
        cases=str(tmp_path / "cases"),
        source=[],
        workspace=str(tmp_path / "workspace"),
        session="",
        run_id="acceptance-unit",
        role="default",
        risk_policy="read_only",
        allow_write=False,
        write_scope="",
        allow_destructive=False,
        only=None,
        max_steps=10,
        headed=False,
        no_persist=True,
        no_session_refresh=True,
        interactive_login=False,
        plan_only=False,
        confirmations=None,
        allow_unresolved=False,
        min_quality=90.0,
    )


def _summary(passed: bool = True) -> dict:
    return {
        "status": "PASSED" if passed else "FAILED",
        "total": 2,
        "pass": 2 if passed else 1,
        "fail": 0 if passed else 1,
        "needs_input": 0,
        "skip": 0,
        "coverage": {
            "strict_oracles": 4, "weak_oracles": 0, "strict_ratio": 1.0,
            "expectations": {"total": 6, "judgeable": 6, "unresolved": 0,
                             "coverage": 1.0},
        },
        "run_quality": {"score": 96.0, "grade": "A",
                        "facts": {"cross_layer_requested": 0, "executed_layers": 0}},
        "results": [
            {"case_id": "A", "status": "PASSED"},
            {"case_id": "B", "status": "PASSED" if passed else "FAILED"},
        ],
    }


def test_run_acceptance_writes_verdict_and_passes(tmp_path, monkeypatch):
    report_dir = tmp_path / "reports" / "acceptance-unit"
    report_dir.mkdir(parents=True)

    def fake_execute(args):
        (report_dir / "summary.json").write_text(
            json.dumps(_summary(True), ensure_ascii=False), encoding="utf-8")
        return {"status": "PASSED", "report_dir": str(report_dir)}

    monkeypatch.setattr(acceptance_run, "execute", fake_execute)
    result = acceptance_run.run_acceptance(_args(tmp_path))
    assert result["verdict"] == "PASS"
    verdict_file = report_dir / "acceptance_verdict.json"
    assert verdict_file.is_file()
    saved = json.loads(verdict_file.read_text(encoding="utf-8"))
    assert saved["verdict"] == "PASS"
    assert saved["report_dir"] == str(report_dir)


def test_run_acceptance_rejects_failed_case(tmp_path, monkeypatch):
    report_dir = tmp_path / "reports" / "acceptance-unit"
    report_dir.mkdir(parents=True)

    def fake_execute(args):
        (report_dir / "summary.json").write_text(
            json.dumps(_summary(False), ensure_ascii=False), encoding="utf-8")
        return {"status": "FAILED", "report_dir": str(report_dir)}

    monkeypatch.setattr(acceptance_run, "execute", fake_execute)
    result = acceptance_run.run_acceptance(_args(tmp_path))
    assert result["verdict"] == "FAIL"


def test_missing_summary_is_inconclusive(tmp_path, monkeypatch):
    report_dir = tmp_path / "reports" / "acceptance-unit"
    report_dir.mkdir(parents=True)

    def fake_execute(args):
        return {"status": "NEEDS_INPUT", "report_dir": str(report_dir)}

    monkeypatch.setattr(acceptance_run, "execute", fake_execute)
    result = acceptance_run.run_acceptance(_args(tmp_path))
    assert result["verdict"] == "INCONCLUSIVE"


def test_exit_codes_follow_verdict():
    assert acceptance_run.exit_code("PASS") == 0
    assert acceptance_run.exit_code("FAIL") == 1
    assert acceptance_run.exit_code("INCONCLUSIVE") == 4


def test_parser_exposes_workers_for_readonly_parallelism():
    """--workers 透传给 case_run 的只读并发批次(写用例仍串行);默认 1 = 全串行。"""
    parser = acceptance_run._parser()
    assert parser.parse_args(["--cases", "x"]).workers == 1
    assert parser.parse_args(["--cases", "x", "--workers", "3"]).workers == 3


def test_main_forwards_workers_and_keeps_compiled_flags(monkeypatch):
    seen = {}

    def fake_run_acceptance(args):
        seen["workers"] = args.workers
        seen["compiled"] = args.compiled
        seen["ui_only"] = args.ui_only
        return {"verdict": "PASS"}

    monkeypatch.setattr(acceptance_run, "run_acceptance", fake_run_acceptance)
    assert acceptance_run.main(["--cases", "x", "--workers", "4"]) == 0
    assert seen == {"workers": 4, "compiled": True, "ui_only": False}
