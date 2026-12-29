"""Phase 3 三.2:soak 模板脚本(离线 sqlite 全链路)端到端冒烟。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import soak_template  # noqa: E402


def test_soak_template_script_outputs_report_and_passes(tmp_path, capsys):
    out = tmp_path / "soak.json"
    code = soak_template.main([
        "--run-id", "t-smoke", "--cases-per-system", "2", "--rounds", "2",
        "--out", str(out), "--json",
    ])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["soak_runs"] == 2
    assert report["executions"] == 12
    assert report["distinct_markers"] == 12
    assert report["residue_total"] == 0
    assert report["mode"] == "offline_sqlite_harness"
    assert [r["residue_count"] for r in report["rounds"]] == [0, 0]
    assert json.loads(capsys.readouterr().out)["passed"] is True


def test_soak_template_script_rejects_wrong_system_count(tmp_path, capsys):
    out = tmp_path / "never.json"
    code = soak_template.main([
        "--run-id", "t-bad", "--systems", "only_one", "--out", str(out),
    ])
    assert code == 2
    assert not out.exists()
    assert "3" in capsys.readouterr().err
