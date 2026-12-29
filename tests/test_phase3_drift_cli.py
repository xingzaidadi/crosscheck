"""Phase 3 三.1:drift CLI 子命令 + scripts/drift_report.py(detect / recertify / drill)。"""
from __future__ import annotations

import json

import pytest
import yaml

import crosscheck_app.cli as cli
from core import dom_snapshot as ds
from scripts import drift_report as dr


def _el(tag, attrs=None, text="", path="", label=""):
    return {"tag": tag, "attrs": dict(attrs or {}), "text": text, "path": path,
            "label": label, "visible": True}


BASE = [
    _el("button", {"data-testid": "create"}, "新建", "div.toolbar>button"),
    _el("input", {"id": "name", "name": "name"}, path="form>div>input", label="名称"),
]


def _files(tmp_path, current_element=None):
    baseline = ds.build_dom_snapshot(BASE, page="list", url="/orders/list", version="baseline")
    current = ds.build_dom_snapshot([BASE[0], current_element or BASE[1]], page="list",
                                    url="/orders/list", version="current")
    b = tmp_path / "baseline.json"
    b.write_text(json.dumps(baseline, ensure_ascii=False), encoding="utf-8")
    c = tmp_path / "current.json"
    c.write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
    assets = tmp_path / "assets.json"
    assets.write_text(json.dumps({"assets": [{"asset_id": "fixture:name", "selectors": ["#name"]}]}),
                      encoding="utf-8")
    return b, c, assets


def _capture(monkeypatch, argv):
    captured = {}

    def fake_run(script, arguments):
        captured["script"] = script
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    code = cli.dispatch(cli.build_parser().parse_args(argv))
    return code, captured


def test_script_detect_writes_report_and_prints_text(tmp_path, capsys):
    changed = _el("input", {"data-testid": "name-v2"}, path="form>div>input", label="名称")
    b, c, assets = _files(tmp_path, changed)
    out = tmp_path / "reports" / "drift.json"
    code = dr.main(["detect", "--baseline", str(b), "--current", str(c),
                    "--assets", str(assets), "--system", "demo", "--out", str(out)])
    assert code == 0
    text = capsys.readouterr().out
    assert "漂移报告" in text and "fixture:name" in text
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["system"] == "demo"
    assert report["impacted_assets"] == ["fixture:name"]
    assert report["severity"] in {"major", "critical"}
    candidate = report["repair_candidates"][0]
    assert candidate["asset"] == "fixture:name"
    assert candidate["change"] == "selector_replace"
    assert candidate["from"] == "#name"
    assert candidate["to"] == '[data-testid="name-v2"]'
    assert candidate["status"] == "draft"


def test_script_detect_json_and_fail_on_drift(tmp_path, capsys):
    changed = _el("input", {"data-testid": "name-v2"}, path="form>div>input", label="名称")
    b, c, assets = _files(tmp_path, changed)
    code = dr.main(["detect", "--baseline", str(b), "--current", str(c), "--assets", str(assets),
                    "--json", "--fail-on-drift"])
    assert code == 4
    report = json.loads(capsys.readouterr().out)
    assert report["impacted_assets"] == ["fixture:name"]

    current = json.loads(c.read_text(encoding="utf-8"))
    baseline = json.loads(b.read_text(encoding="utf-8"))
    same_path = tmp_path / "same.json"
    same_path.write_text(json.dumps(baseline, ensure_ascii=False), encoding="utf-8")
    code = dr.main(["detect", "--baseline", str(same_path), "--current", str(same_path),
                    "--json", "--fail-on-drift"])
    assert code == 0
    clean = json.loads(capsys.readouterr().out)
    assert clean["severity"] == "none"
    assert clean["impacted_assets"] == []
    assert clean["changes"] == []
    assert current["fingerprint"] != baseline["fingerprint"]


def test_script_detect_rejects_bad_snapshot(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"not": "a snapshot"}), encoding="utf-8")
    code = dr.main(["detect", "--baseline", str(bad), "--current", str(bad)])
    assert code == 2
    assert "error" in capsys.readouterr().err
    code = dr.main(["detect", "--baseline", str(tmp_path / "missing.json"),
                    "--current", str(bad)])
    assert code == 2


def test_script_recertify_requests_from_report_file(tmp_path, capsys):
    suite = tmp_path / "suite"
    asset_path = suite / "approved_assets" / "fixtures" / "fixture_name.yaml"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_text(yaml.safe_dump({
        "fixture_id": "fixture:name", "status": "approved", "approved_by": "qa",
        "health": {"status": "healthy"},
    }, allow_unicode=True), encoding="utf-8")
    report_path = tmp_path / "drift.json"
    report_path.write_text(json.dumps({
        "page": "list", "route": "/orders/list", "severity": "major", "drift_rate": 0.5,
        "impacted_assets": ["fixture:name"],
        "repair_candidates": [{"asset": "fixture:name", "change": "selector_replace",
                               "from": "#name", "to": '[data-testid="name-v2"]',
                               "confidence": 0.98, "status": "draft"}],
    }, ensure_ascii=False), encoding="utf-8")
    code = dr.main(["recertify", "--suite", str(suite), "--report", str(report_path),
                    "--requester", "liu"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["asset_id"] for item in payload["requested"]] == ["fixture:name"]
    asset = yaml.safe_load(asset_path.read_text(encoding="utf-8"))
    assert asset["health"]["status"] == "recertification_pending"
    assert asset["recertification"]["trigger"] == "drift"

    bad_report = tmp_path / "bad.json"
    bad_report.write_text(json.dumps({"page": "x"}), encoding="utf-8")
    code = dr.main(["recertify", "--suite", str(suite), "--report", str(bad_report),
                    "--requester", "liu"])
    assert code == 2
    assert "error" in capsys.readouterr().err


def test_script_drill_writes_acceptance_evidence(tmp_path, capsys):
    out = tmp_path / "phase3-acceptance"
    code = dr.main(["drill", "--out", str(out)])
    assert code == 0
    text = capsys.readouterr().out
    assert "适配成功率" in text and "通过" in text
    report = json.loads((out / "drift_drill.json").read_text(encoding="utf-8"))
    assert report["summary"]["total"] == 20
    assert report["summary"]["passed"] is True
    assert report["summary"]["adapt_rate"] >= 0.8
    assert report["summary"]["false_pass"] == 0
    assert report["summary"]["recall"] >= 0.9
    assert "适配成功率" in (out / "drift_drill.txt").read_text(encoding="utf-8")

    code = dr.main(["drill", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["adapted"] == report["summary"]["adapted"]


def test_cli_drift_dispatch_forwards_arguments(monkeypatch):
    code, captured = _capture(monkeypatch, [
        "drift", "detect", "--baseline", "b.json", "--current", "c.json",
        "--assets", "a.json", "--system", "demo", "--out", "r.json", "--json",
        "--fail-on-drift"])
    assert code == 0
    assert captured["script"] == "scripts/drift_report.py"
    assert captured["arguments"] == [
        "detect", "--baseline", "b.json", "--current", "c.json", "--assets", "a.json",
        "--system", "demo", "--out", "r.json", "--json", "--fail-on-drift"]

    code, captured = _capture(monkeypatch, [
        "drift", "recertify", "--suite", "suite", "--report", "r.json",
        "--requester", "liu", "--reason", "drift", "--minimum-severity", "critical"])
    assert code == 0
    assert captured["script"] == "scripts/drift_report.py"
    assert captured["arguments"] == [
        "recertify", "--suite", "suite", "--report", "r.json", "--requester", "liu",
        "--reason", "drift", "--minimum-severity", "critical"]

    code, captured = _capture(monkeypatch, ["drift", "drill", "--out", "o", "--json"])
    assert code == 0
    assert captured["arguments"] == ["drill", "--out", "o", "--json"]

    assert cli.dispatch(cli.build_parser().parse_args(["drift"])) == 2
