"""B5 失败归因:三分类桶 + 置信度 + 最小证据集 + 低置信度人工复核队列。"""
from __future__ import annotations

import json

import pytest

from core import triage
from core.failure_class import (ATTRIBUTION_BUCKETS, DEFAULT_REVIEW_THRESHOLD, MIN_EVIDENCE,
                                FailureClass, build_attribution, build_failure_report,
                                build_failure_reports, compact_fault_layer,
                                failure_class_of_row)
from core.interfaces import Verdict
from core.run_report import build_failure_reports as run_report_failure_reports


# ── 1. 三分类桶与最小证据集 ───────────────────────────────────────────

def test_three_bucket_constants():
    assert ATTRIBUTION_BUCKETS == ("product_bug", "environment", "locator_or_modeling")
    assert set(MIN_EVIDENCE) == set(ATTRIBUTION_BUCKETS)
    assert all(MIN_EVIDENCE[bucket] for bucket in ATTRIBUTION_BUCKETS)
    assert DEFAULT_REVIEW_THRESHOLD == 0.7


def test_attribution_product_bug_with_api_and_data_evidence():
    evidence = {
        "failed_requests": [{"url": "/api/submit", "status": 500, "method": "POST"}],
        "api_diff": [{"path": "status", "expect": "WAITING", "actual": "DRAFT"}],
        "layers": {"api": "FAILED"},
    }
    attr = build_attribution(FailureClass.TARGET_FAIL, evidence=evidence,
                             artifacts={"screenshot": "cases/TC-1/shot.png"})
    assert attr["bucket"] == "product_bug"
    assert attr["confidence"] >= 0.7
    assert attr["review_required"] is False
    assert attr["insufficient_evidence"] is False
    assert attr["verdict_confidence"] == attr["confidence"]
    assert attr["threshold"] == 0.7
    assert any("api:failed_request" in token for token in attr["evidence"])
    assert any("api_diff" in token for token in attr["evidence"])


def test_attribution_environment_from_gateway_failure():
    attr = build_attribution(FailureClass.ENV_ERROR,
                             evidence={"failed_requests": [{"url": "/x", "status": 502}]})
    assert attr["bucket"] == "environment"
    assert attr["confidence"] >= 0.7
    assert attr["review_required"] is False
    assert "gateway_error" in attr["evidence"]


def test_attribution_locator_text_only_is_low_confidence_and_needs_review():
    attr = build_attribution(FailureClass.ASSET_MISSING, text="点击失败(所有定位策略落空)")
    assert attr["bucket"] == "locator_or_modeling"
    assert attr["insufficient_evidence"] is False
    assert attr["confidence"] < 0.7
    assert attr["review_required"] is True
    assert "locator_missing" in attr["evidence"]


def test_attribution_locator_with_ui_action_evidence_is_confident():
    evidence = {"action": {"ok": False, "error": "点击失败(所有定位策略落空)", "target": "提交按钮"}}
    attr = build_attribution(FailureClass.ASSET_MISSING, evidence=evidence)
    assert attr["bucket"] == "locator_or_modeling"
    assert attr["confidence"] >= 0.7
    assert attr["review_required"] is False


def test_attribution_without_evidence_is_insufficient_and_queued():
    attr = build_attribution(FailureClass.TARGET_FAIL)
    assert attr["bucket"] == "product_bug"
    assert attr["evidence"] == []
    assert attr["insufficient_evidence"] is True
    assert attr["confidence"] <= 0.3
    assert attr["review_required"] is True
    assert "证据" in attr["reason"]


def test_attribution_unknown_class_defaults_to_modeling_bucket():
    attr = build_attribution(FailureClass.UNKNOWN)
    assert attr["bucket"] == "locator_or_modeling"
    assert attr["review_required"] is True
    assert attr["insufficient_evidence"] is True


def test_attribution_threshold_is_configurable_and_validated():
    evidence = {"failed_requests": [{"url": "/x", "status": 502}]}
    attr = build_attribution(FailureClass.ENV_ERROR, evidence=evidence,
                             confidence_threshold=0.99)
    assert attr["threshold"] == 0.99
    assert attr["review_required"] is True
    assert attr["confidence"] < 0.99

    loose = build_attribution(FailureClass.ENV_ERROR, evidence=evidence,
                              confidence_threshold=0.0)
    assert loose["review_required"] is False

    with pytest.raises(ValueError):
        build_attribution(FailureClass.ENV_ERROR, confidence_threshold=1.5)
    with pytest.raises(ValueError):
        build_attribution(FailureClass.ENV_ERROR, confidence_threshold=True)


def test_attribution_accepts_evidence_token_list():
    attr = build_attribution(FailureClass.TARGET_FAIL,
                             evidence=["assertion_failed", "api:layer_verdict"])
    assert attr["bucket"] == "product_bug"
    assert attr["insufficient_evidence"] is False
    assert "assertion_failed" in attr["evidence"]


# ── 2. FailureReport ─────────────────────────────────────────────────

def _report_row(**overrides):
    row = {
        "case_id": "migou-PC-012",
        "verdict": "FAIL",
        "status": "FAILED",
        "reason": "",
        "execution": {"error": "", "actions_replayed": []},
        "acceptance": {
            "verdict": "FAIL",
            "gate": {"rows": [{"line": "提交后状态为 WAITING", "status": "strict",
                               "outcome": "failed"}]},
            "results": [{"v2_id": "A-1", "source": "提交后状态为 WAITING",
                         "passed": False, "gating": True}],
        },
        "layers": {"api": {"status": "FAILED", "results": [
            {"id": "A-1", "source": "提交后状态为 WAITING", "status": "FAILED",
             "proof": "api", "expected": "WAITING", "actual": "DRAFT"}]}},
        "evidence": {
            "screenshot": "cases/migou-PC-012/shot.png",
            "dom": "cases/migou-PC-012/dom.html",
            "trace": "cases/migou-PC-012/trace.json",
            "data": ["cases/migou-PC-012/calls.json", "cases/migou-PC-012/query.sql"],
        },
        "cleanup": None,
    }
    row.update(overrides)
    return row


def test_build_failure_report_has_documented_shape():
    report = build_failure_report(_report_row(), run_id="run-1")
    assert report["run_id"] == "run-1"
    assert report["case_id"] == "migou-PC-012"
    assert report["verdict"] == "CASE_FAIL"
    assert report["failure_class"] == "TARGET_FAIL"
    fault_layer = report["fault_layer"]
    assert fault_layer["primary"] == "api"
    assert fault_layer["secondary"] == ["data"]
    assert 0 < fault_layer["confidence"] <= 1
    assert any("api:" in item for item in fault_layer["evidence_chain"])
    attr = report["attribution"]
    assert attr["bucket"] == "product_bug"
    assert attr["confidence"] >= 0.7
    assert attr["review_required"] is False
    assert attr["evidence"]
    assert report["expected"] == "提交后状态为 WAITING"
    assert "WAITING" in report["actual"] and "DRAFT" in report["actual"]
    artifacts = report["artifacts"]
    assert artifacts["screenshot"] == "cases/migou-PC-012/shot.png"
    assert artifacts["dom"] == "cases/migou-PC-012/dom.html"
    assert artifacts["trace"] == "cases/migou-PC-012/trace.json"
    assert artifacts["calls"] == "cases/migou-PC-012/calls.json"
    assert artifacts["sql"] == "cases/migou-PC-012/query.sql"
    assert artifacts["video"] is None
    assert report["reproduce"] == "crosscheck case run migou-PC-012 --repeat 1"
    assert report["linked_issue"] is None
    assert report["verdict_confidence"] == attr["confidence"]


def test_build_failure_report_missing_evidence_degrades_to_inconclusive():
    row = _report_row(case_id="migou-PC-013", reason="莫名其妙", layers={},
                      acceptance={"verdict": "FAIL", "gate": {"rows": []}, "results": []},
                      evidence={})
    report = build_failure_report(row, run_id="run-1")
    assert report["verdict"] == "INCONCLUSIVE"
    assert report["failure_class"] == "TARGET_FAIL"
    assert report["fault_layer"]["primary"] == "unknown"
    assert report["attribution"]["insufficient_evidence"] is True
    assert report["attribution"]["review_required"] is True
    assert report["artifacts"] == {key: None for key in
                                   ("screenshot", "dom", "video", "trace", "calls", "sql")}
    assert report["actual"] == "莫名其妙"


def test_failure_class_of_row_maps_canonical_buckets():
    assert failure_class_of_row({"status": "FAILED", "verdict": "FAIL",
                                 "cleanup": {"status": "FAILED"}}) is FailureClass.CLEANUP_FAILED
    assert failure_class_of_row({"status": "AUTH_REQUIRED", "verdict": "BLOCKED",
                                 "reason": "login"}) is FailureClass.AUTH_FAILED
    assert failure_class_of_row({"status": "FAILED", "verdict": "FAIL",
                                 "reason": "Timeout 30000ms exceeded"}) is FailureClass.TIMEOUT
    assert failure_class_of_row({"status": "FAILED", "verdict": "FAIL",
                                 "reason": "点击失败(所有定位策略落空)"}) is FailureClass.ASSET_MISSING
    assert failure_class_of_row({
        "status": "FAILED", "verdict": "FAIL", "reason": "x",
        "acceptance": {"results": [{"gating": True, "passed": False}]}}) is FailureClass.TARGET_FAIL
    assert failure_class_of_row({"status": "ENV_ERROR", "verdict": "ENV_ERROR",
                                 "reason": "net::ERR_CONNECTION_REFUSED"}) is FailureClass.ENV_ERROR


def test_compact_fault_layer_lists_secondary_layers():
    full = {"primary_layer": "api", "confidence": 0.69,
            "layers": {"env": 0.0, "ui": 0.0, "api": 4.5, "data": 2.0, "visual": 0.0},
            "chain": [{"layer": "api", "signal": "failed_request", "weight": 2.5},
                      {"layer": "data", "signal": "api_diff", "weight": 2.0}]}
    compact = compact_fault_layer(full)
    assert compact["primary"] == "api"
    assert compact["secondary"] == ["data"]
    assert compact["confidence"] == 0.69
    assert compact["evidence_chain"] == ["api:failed_request", "data:api_diff"]


def test_build_failure_reports_only_includes_failures():
    rows = [
        {"case_id": "TC-PASS", "verdict": "PASS", "status": "PASSED"},
        _report_row(),
        {"case_id": "TC-BLOCKED", "verdict": "BLOCKED", "status": "BLOCKED",
         "reason": "login required"},
    ]
    reports = build_failure_reports(rows, run_id="run-9")
    assert [item["case_id"] for item in reports] == ["migou-PC-012", "TC-BLOCKED"]
    assert all(item["run_id"] == "run-9" for item in reports)
    blocked = reports[1]
    assert blocked["failure_class"] == "AUTH_FAILED"
    assert blocked["verdict"] == "CASE_FAIL"
    assert blocked["attribution"]["bucket"] == "environment"
    assert blocked["attribution"]["review_required"] is True
    assert run_report_failure_reports(rows, run_id="run-9") == reports


# ── 3. triage 三分类 + 人工复核队列 ──────────────────────────────────

def test_attribute_maps_legacy_buckets_to_three_buckets():
    assert triage.to_three_bucket("bug_candidate") == "product_bug"
    assert triage.to_three_bucket("environment") == "environment"
    assert triage.to_three_bucket("modeling") == "locator_or_modeling"
    assert triage.to_three_bucket("unknown") == "locator_or_modeling"

    attr = triage.attribute(Verdict.FAIL, ["字段不一致: 期望 WAITING 实际 DRAFT"])
    assert attr["bucket"] == "product_bug"
    assert {"bucket", "confidence", "evidence", "review_required",
            "insufficient_evidence"} <= set(attr)

    env = triage.attribute(Verdict.ENV_ERROR, ["连接超时"])
    assert env["bucket"] == "environment"

    passed = triage.attribute(Verdict.PASS, [])
    assert passed["bucket"] == "pass"
    assert passed["review_required"] is False

    modeling = triage.attribute(Verdict.INVALID_SPEC, [])
    assert modeling["bucket"] == "locator_or_modeling"
    assert modeling["review_required"] is True


def test_build_review_queue_only_takes_low_confidence_or_insufficient():
    reports = [
        {"run_id": "r1", "case_id": "A", "failure_class": "TARGET_FAIL",
         "attribution": {"bucket": "product_bug", "confidence": 0.9,
                         "evidence": ["api:failed_request"], "review_required": False,
                         "insufficient_evidence": False}},
        {"run_id": "r1", "case_id": "B", "failure_class": "UNKNOWN",
         "attribution": {"bucket": "locator_or_modeling", "confidence": 0.3,
                         "evidence": [], "review_required": True,
                         "insufficient_evidence": True}},
        {"run_id": "r1", "case_id": "C", "failure_class": "ENV_ERROR",
         "attribution": {"bucket": "environment", "confidence": 0.65,
                         "evidence": ["env:failed_request"], "review_required": False,
                         "insufficient_evidence": False}},
    ]
    items = triage.build_review_queue(reports)
    assert [item["case_id"] for item in items] == ["B", "C"]
    assert items[0]["status"] == "pending"
    assert items[0]["insufficient_evidence"] is True
    assert items[0]["bucket"] == "locator_or_modeling"

    stricter = triage.build_review_queue(reports, threshold=0.95)
    assert [item["case_id"] for item in stricter] == ["A", "B", "C"]

    looser = triage.build_review_queue(reports, threshold=0.5)
    assert [item["case_id"] for item in looser] == ["B"]


def test_merge_review_queue_dedupes_and_keeps_resolved_items():
    existing = [{"run_id": "r1", "case_id": "B", "bucket": "locator_or_modeling",
                 "confidence": 0.3, "status": "resolved", "decision": "confirmed",
                 "reviewer": "liusixing"}]
    new_items = [
        {"run_id": "r1", "case_id": "B", "bucket": "locator_or_modeling",
         "confidence": 0.3, "status": "pending"},
        {"run_id": "r1", "case_id": "C", "bucket": "environment",
         "confidence": 0.65, "status": "pending"},
    ]
    merged = triage.merge_review_queue(existing, new_items)
    assert [item["case_id"] for item in merged] == ["B", "C"]
    assert merged[0]["status"] == "resolved"
    assert merged[0]["decision"] == "confirmed"
    assert merged[1]["status"] == "pending"

    refreshed = triage.merge_review_queue(
        [{"run_id": "r1", "case_id": "B", "confidence": 0.3, "status": "pending"}],
        [{"run_id": "r1", "case_id": "B", "confidence": 0.5, "status": "pending"}])
    assert refreshed[0]["confidence"] == 0.5


def test_resolve_review_updates_status_and_bucket():
    queue = [{"run_id": "r1", "case_id": "B", "bucket": "locator_or_modeling",
              "confidence": 0.3, "status": "pending"}]
    out = triage.resolve_review(queue, "B", decision="reclassified",
                                bucket="product_bug", reviewer="liusixing", note="确认缺陷")
    assert out[0]["status"] == "resolved"
    assert out[0]["decision"] == "reclassified"
    assert out[0]["bucket"] == "product_bug"
    assert out[0]["reviewer"] == "liusixing"
    assert out[0]["note"] == "确认缺陷"
    assert queue[0]["status"] == "pending"

    with pytest.raises(ValueError):
        triage.resolve_review(queue, "B", decision="bogus")
    with pytest.raises(ValueError):
        triage.resolve_review(queue, "B", decision="reclassified", bucket="nope")
    with pytest.raises(KeyError):
        triage.resolve_review(queue, "MISSING", decision="confirmed")


def test_queue_file_roundtrip(tmp_path):
    path = tmp_path / "q.json"
    items = [{"run_id": "r1", "case_id": "B", "status": "pending"}]
    assert triage.write_queue(path, items) == path
    assert triage.load_queue(path) == items
    assert triage.load_queue(tmp_path / "missing.json") == []


# ── 4. scripts/triage_review.py + CLI ────────────────────────────────

def _write_run(tmp_path):
    run_dir = tmp_path / "run1"
    run_dir.mkdir()
    high = _report_row()
    low = {"case_id": "TC-MYSTERY", "verdict": "BLOCKED", "status": "BLOCKED",
           "reason": "莫名其妙", "execution": {"error": ""}, "layers": {},
           "acceptance": {"verdict": "BLOCKED", "gate": {"rows": []}, "results": []},
           "evidence": {}, "cleanup": None}
    passed = {"case_id": "TC-PASS", "verdict": "PASS", "status": "PASSED",
              "reason": "", "execution": {}, "layers": {},
              "acceptance": {"verdict": "PASS", "gate": {"rows": []}, "results": []},
              "evidence": {}, "cleanup": None}
    summary = {"run_id": "run1", "cases": [high, low, passed]}
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False),
                                          encoding="utf-8")
    return run_dir


def test_triage_review_script_enqueues_only_low_confidence_failures(tmp_path):
    from scripts import triage_review

    run_dir = _write_run(tmp_path)
    queue = tmp_path / "queue.json"

    out = triage_review.run(str(run_dir), queue=str(queue))
    assert out["run_id"] == "run1"
    assert out["reports"] == 2
    assert out["queued"] == 1
    items = json.loads(queue.read_text(encoding="utf-8"))
    assert [item["case_id"] for item in items] == ["TC-MYSTERY"]
    assert items[0]["status"] == "pending"
    assert items[0]["bucket"] == "locator_or_modeling"
    assert items[0]["insufficient_evidence"] is True

    again = triage_review.run(str(run_dir), queue=str(queue))
    assert again["queued"] == 0
    assert len(json.loads(queue.read_text(encoding="utf-8"))) == 1

    stricter = triage_review.run(str(run_dir), queue=str(tmp_path / "q2.json"), threshold=0.99)
    assert stricter["queued"] == 2


def test_triage_review_script_records_manual_decision(tmp_path):
    from scripts import triage_review

    run_dir = _write_run(tmp_path)
    queue = tmp_path / "queue.json"
    triage_review.run(str(run_dir), queue=str(queue))

    out = triage_review.run(queue=str(queue), decide="reclassified",
                            case_id="TC-MYSTERY", bucket="product_bug",
                            reviewer="liusixing", note="人工确认是产品缺陷")
    items = json.loads(queue.read_text(encoding="utf-8"))
    assert items[0]["status"] == "resolved"
    assert items[0]["decision"] == "reclassified"
    assert items[0]["bucket"] == "product_bug"
    assert items[0]["reviewer"] == "liusixing"
    assert out["pending"] == 0

    assert triage_review.main(["--queue", str(queue), "--decide", "bogus",
                               "--case-id", "TC-MYSTERY"]) == 2
    assert triage_review.main(["--run", str(tmp_path / "missing-run"),
                               "--queue", str(queue)]) == 2


def test_triage_review_script_json_output(tmp_path, capsys):
    from scripts import triage_review

    run_dir = _write_run(tmp_path)
    queue = tmp_path / "queue.json"
    code = triage_review.main(["--run", str(run_dir), "--queue", str(queue), "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["queued"] == 1
    assert payload["queue"] == str(queue)


def test_cli_triage_review_forwards_arguments(monkeypatch):
    import crosscheck_app.cli as cli

    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    assert "triage" in action.choices

    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = list(arguments)
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.dispatch(parser.parse_args([
        "triage", "review", "--run", "runs/r1", "--queue", "q.json",
        "--threshold", "0.8", "--json"])) == 0
    assert captured["script"] == "scripts/triage_review.py"
    args = captured["arguments"]
    assert args[args.index("--run") + 1] == "runs/r1"
    assert args[args.index("--queue") + 1] == "q.json"
    assert args[args.index("--threshold") + 1] == "0.8"
    assert "--json" in args

    captured.clear()
    assert cli.dispatch(parser.parse_args([
        "triage", "review", "--queue", "q.json", "--decide", "reclassified",
        "--case-id", "TC-MYSTERY", "--bucket", "product_bug",
        "--reviewer", "liusixing", "--note", "确认缺陷"])) == 0
    args = captured["arguments"]
    assert args[args.index("--decide") + 1] == "reclassified"
    assert args[args.index("--case-id") + 1] == "TC-MYSTERY"
    assert args[args.index("--bucket") + 1] == "product_bug"
    assert args[args.index("--reviewer") + 1] == "liusixing"
    assert "--run" not in args


def test_cli_triage_without_subcommand_returns_usage_error(monkeypatch, capsys):
    import crosscheck_app.cli as cli

    parser = cli.build_parser()
    assert cli.dispatch(parser.parse_args(["triage"])) == 2
    assert "triage review" in capsys.readouterr().err
