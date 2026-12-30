"""pilot run_report 聚合器(core.pilot_report + scripts.pilot_report)。

把多轮真机 case-run summary.json 汇总成 core.pilot_acceptance 门禁可读的
单系统证据报告:total / pass / failed / blocked / inconclusive / soak_runs /
layers / verification_level;证据不足时保持 external_ready 并在 gaps 里逐条写明。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from core import pilot_report
from scripts import pilot_report as pilot_report_cli

IDS20 = [f"C{i:02d}" for i in range(1, 21)]


def _summary(case_ids, *, run_id="r1", statuses=None, layers=("ui", "api", "db"), layer_fail=()):
    """构造一份 case-run summary.json 形态的字典。"""
    statuses = statuses or {}
    results = []
    n_pass = n_fail = 0
    for cid in case_ids:
        st = statuses.get(cid, "PASSED")
        n_pass += st == "PASSED"
        n_fail += st == "FAILED"
        layer_map = {}
        for layer in layers:
            lst = "FAILED" if ((cid, layer) in layer_fail or st != "PASSED") else "PASSED"
            layer_map[layer] = {"status": lst}
        results.append({"case_id": cid, "status": st, "layers": layer_map})
    return {
        "run_id": run_id,
        "status": "PASSED" if n_pass == len(case_ids) else "FAILED",
        "total": len(case_ids),
        "pass": n_pass,
        "fail": n_fail,
        "results": results,
    }


def _rounds(n=5, case_ids=IDS20, **kw):
    return [pilot_report.summarize_round(_summary(case_ids, run_id=f"r{i}", **kw))
            for i in range(1, n + 1)]


# ── summarize_round ──

def test_summarize_round_counts_cases_and_passed_layers():
    out = pilot_report.summarize_round(_summary(["C1", "C2"], statuses={"C2": "FAILED"}))
    assert out["total"] == 2 and out["pass"] == 1 and out["fail"] == 1
    assert out["status"] == "FAILED"
    assert out["cases"] == {"C1": "PASSED", "C2": "FAILED"}
    # 层覆盖只统计 PASSED 的那一层,FAILED 层不算证据
    assert out["layer_cases"]["ui"] == ["C1"]
    assert out["layer_cases"]["db"] == ["C1"]


# ── build_report ──

def test_build_report_pilot_when_five_rounds_20_cases_all_layers():
    rep = pilot_report.build_report("migou-purchase-demand", _rounds(), generated_at="2026-12-30T18:00:00")
    assert rep["verification_level"] == "pilot"
    assert rep["gaps"] == []
    assert rep["total"] == 20 and rep["pass"] == 20 and rep["passed"] is True
    assert rep["failed"] == 0 and rep["blocked"] == 0 and rep["inconclusive"] == 0
    assert rep["soak_runs"] == 5
    assert rep["layers"]["ui"] == {"cases": 20, "rounds": 5}
    assert rep["layers"]["db"]["cases"] == 20
    assert [r["run_id"] for r in rep["rounds"]] == ["r1", "r2", "r3", "r4", "r5"]
    assert rep["generated_at"] == "2026-12-30T18:00:00"


def test_build_report_without_rounds_is_external_ready():
    rep = pilot_report.build_report("scm-purchase-query", [], generated_at="2026-12-30T18:00:00")
    assert rep["verification_level"] == "external_ready"
    assert rep["total"] == 0 and rep["passed"] is False
    assert "no evidence rounds" in rep["gaps"]
    assert any("total 0 < 20" in g for g in rep["gaps"])
    assert any("soak_runs 0 < 5" in g for g in rep["gaps"])


def test_failed_case_blocks_pilot_and_soak_counts_only_clean_rounds():
    rounds = [pilot_report.summarize_round(
        _summary(IDS20, run_id=f"r{i}", statuses={"C05": "FAILED"} if i == 3 else None))
        for i in range(1, 6)]
    rep = pilot_report.build_report("x", rounds)
    assert rep["failed"] == 1 and rep["pass"] == 19 and rep["passed"] is False
    assert rep["soak_runs"] == 4
    assert rep["verification_level"] == "external_ready"
    assert any("failed 1" in g for g in rep["gaps"])
    assert any("soak_runs 4 < 5" in g for g in rep["gaps"])


def test_inconclusive_case_is_counted_and_blocks_pilot():
    rounds = [pilot_report.summarize_round(
        _summary(IDS20, run_id=f"r{i}", statuses={"C03": "INCONCLUSIVE"} if i == 2 else None))
        for i in range(1, 6)]
    rep = pilot_report.build_report("x", rounds)
    assert rep["inconclusive"] == 1 and rep["failed"] == 0 and rep["blocked"] == 0
    assert rep["pass"] == 19
    assert rep["verification_level"] == "external_ready"
    assert any("inconclusive 1" in g for g in rep["gaps"])


def test_missing_db_layer_is_gap_unless_db_soak_passed():
    rounds = _rounds(layers=("ui", "api"))
    rep = pilot_report.build_report("migou-supplier-risk", rounds)
    assert "db" not in rep["layers"]
    assert any(g.startswith("layer db") for g in rep["gaps"])
    assert rep["verification_level"] == "external_ready"

    soak = {"system_key": "ebuy", "run_id": "p5", "cases": 20, "rounds": 5,
            "executions": 100, "passed": True, "residue": 0}
    rep2 = pilot_report.build_report("migou-supplier-risk", rounds, db_soak=soak)
    assert rep2["layers"]["db"] == {"cases": 20, "rounds": 5, "source": "db_soak"}
    assert rep2["verification_level"] == "pilot"
    assert rep2["db_soak"]["system_key"] == "ebuy"


def test_failed_db_soak_does_not_cover_db_layer():
    rounds = _rounds(layers=("ui", "api"))
    soak = {"system_key": "ebuy", "run_id": "p5", "cases": 20, "rounds": 5,
            "executions": 100, "passed": False, "residue": 3}
    rep = pilot_report.build_report("x", rounds, db_soak=soak)
    assert "db" not in rep["layers"]
    assert rep["verification_level"] == "external_ready"


def test_case_set_mismatch_across_rounds_is_gap():
    rounds = _rounds(n=4)
    rounds.append(pilot_report.summarize_round(_summary(IDS20[:19] + ["C99"], run_id="r5")))
    rep = pilot_report.build_report("x", rounds)
    assert rep["total"] == 19
    assert "case sets differ across rounds" in rep["gaps"]
    assert rep["verification_level"] == "external_ready"


def test_duplicate_round_is_gap():
    rounds = _rounds(n=3)
    rounds.append(rounds[0])
    rep = pilot_report.build_report("x", rounds)
    assert any("duplicate round" in g for g in rep["gaps"])
    assert rep["verification_level"] == "external_ready"


def test_note_is_kept_in_report():
    rep = pilot_report.build_report("x", _rounds(), note="fixture 修订后 5 轮")
    assert rep["note"] == "fixture 修订后 5 轮"


# ── load_round ──

def test_load_round_reads_summary_with_bom_and_hashes(tmp_path):
    d = tmp_path / "runs" / "run-1"
    d.mkdir(parents=True)
    raw = json.dumps(_summary(IDS20, run_id="run-1"), ensure_ascii=False).encode("utf-8-sig")
    (d / "summary.json").write_bytes(raw)

    out = pilot_report.load_round(tmp_path / "runs", "run-1", base=tmp_path)
    assert out["run_id"] == "run-1"
    assert out["sha256"] == hashlib.sha256(raw).hexdigest()
    assert out["source"] == "runs/run-1/summary.json"
    assert out["total"] == 20
    rep = pilot_report.build_report("x", [out] * 5)
    assert rep["rounds"][0]["sha256"] == hashlib.sha256(raw).hexdigest()


def test_load_round_missing_file_raises(tmp_path):
    try:
        pilot_report.load_round(tmp_path / "runs", "nope")
    except FileNotFoundError as exc:
        assert "summary.json" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected FileNotFoundError")


# ── db_soak_entry ──

def test_db_soak_entry_from_live_soak_report():
    cases = [{"system": "ebuy", "case_id": f"ebuy-C{i:02d}", "passed": True} for i in range(1, 21)]
    cases.append({"system": "p2p", "case_id": "p2p-C01", "passed": True})
    soak = {
        "run_id": "p5", "soak_runs": 5, "passed": True,
        "system_summary": {"ebuy": {"executions": 100, "passed": 100,
                                    "distinct_markers": 100, "residue": 0}},
        "rounds": [{"cases": cases} for _ in range(5)],
    }
    entry = pilot_report.db_soak_entry(soak, "ebuy")
    assert entry["cases"] == 20 and entry["rounds"] == 5
    assert entry["executions"] == 100 and entry["passed"] is True and entry["residue"] == 0
    assert pilot_report.db_soak_entry(soak, "nope") is None

    soak["system_summary"]["ebuy"]["residue"] = 2
    assert pilot_report.db_soak_entry(soak, "ebuy")["passed"] is False


# ── CLI ──

def _cli_fixture(tmp_path, spec_systems):
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(yaml.safe_dump({"systems": [
        {"id": sid, "run_report": f"evidence/{sid}.json"} for sid in spec_systems
    ]}, allow_unicode=True), encoding="utf-8")
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.safe_dump({"systems": spec_systems}, allow_unicode=True), encoding="utf-8")
    runs = tmp_path / "runs"
    return manifest, spec, runs


def _write_run(runs: Path, run_id: str, **kw):
    d = runs / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "summary.json").write_text(
        json.dumps(_summary(IDS20, run_id=run_id, **kw), ensure_ascii=False), encoding="utf-8-sig")


def test_cli_writes_pilot_report_and_prints_sha(tmp_path, capsys):
    manifest, spec, runs = _cli_fixture(tmp_path, {"sys-a": {"rounds": [f"r{i}" for i in range(1, 6)]}})
    for i in range(1, 6):
        _write_run(runs, f"r{i}")
    code = pilot_report_cli.main(["--manifest", str(manifest), "--spec", str(spec),
                                  "--runs-dir", str(runs), "--write"])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is True
    row = out["systems"][0]
    assert row["id"] == "sys-a" and row["verification_level"] == "pilot"
    report_file = tmp_path / "evidence" / "sys-a.json"
    assert report_file.is_file()
    assert row["sha256"] == hashlib.sha256(report_file.read_bytes()).hexdigest()
    saved = json.loads(report_file.read_text(encoding="utf-8"))
    assert saved["verification_level"] == "pilot" and saved["soak_runs"] == 5


def test_cli_reports_gaps_and_exits_1_when_not_pilot(tmp_path, capsys):
    manifest, spec, runs = _cli_fixture(tmp_path, {"sys-b": {"rounds": []}})
    runs.mkdir()
    code = pilot_report_cli.main(["--manifest", str(manifest), "--spec", str(spec),
                                  "--runs-dir", str(runs), "--write"])
    assert code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is False
    row = out["systems"][0]
    assert row["verification_level"] == "external_ready" and row["gaps"]
    saved = json.loads((tmp_path / "evidence" / "sys-b.json").read_text(encoding="utf-8"))
    assert saved["verification_level"] == "external_ready"


def test_cli_missing_round_dir_exits_2(tmp_path, capsys):
    manifest, spec, runs = _cli_fixture(tmp_path, {"sys-a": {"rounds": ["does-not-exist"]}})
    runs.mkdir()
    code = pilot_report_cli.main(["--manifest", str(manifest), "--spec", str(spec),
                                  "--runs-dir", str(runs), "--write"])
    assert code == 2
    captured = capsys.readouterr()
    assert "does-not-exist" in captured.err


def test_cli_unknown_system_in_spec_exits_2(tmp_path, capsys):
    manifest, spec, runs = _cli_fixture(tmp_path, {"sys-a": {"rounds": []}})
    spec.write_text(yaml.safe_dump({"systems": {"ghost": {"rounds": []}}}), encoding="utf-8")
    runs.mkdir()
    code = pilot_report_cli.main(["--manifest", str(manifest), "--spec", str(spec),
                                  "--runs-dir", str(runs)])
    assert code == 2
    assert "ghost" in capsys.readouterr().err
