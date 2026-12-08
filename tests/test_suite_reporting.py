"""P7 报告与度量：失败四分类(数据/环境/产品/工具)、runs 历史索引/趋势、HTML 增强。"""
from __future__ import annotations

import json
from pathlib import Path

from core.reporting.failure_buckets import (
    BUCKET_LABELS,
    annotate_failure_classes,
    bucket_from_canonical,
    classify_row,
)
from core.reporting.suite_history import (
    load_history,
    publish_history,
    summarize_history,
    write_history,
)
from core.reporting.ui_report import render_summary
from core.run_report import render_index
from scripts.case_suite import SuiteCase, _blocked_row, aggregate


def _entry(case_id: str, *, group: str = "read") -> SuiteCase:
    body = {"case_id": case_id, "title": case_id, "steps": [], "oracles": []}
    return SuiteCase(case=body, group=group, path=f"{group}/{case_id}.yaml")


def _summary(run_dir: Path, payload: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ── 失败四分类 ─────────────────────────────────────────────────────
def test_classify_row_covers_four_buckets_and_passes():
    cases = [
        ({"status": "PASSED", "verdict": "PASS"}, None),
        ({"status": "DATA_MISSING", "data_missing": ["D1.x"]}, "data"),
        ({"status": "BLOCKED", "reason": "缺少数据准备：D1.org",
          "data_missing": ["D1.org"]}, "data"),
        ({"status": "BLOCKED", "reason": "setup 失败：fixture D1 无法创建"}, "data"),
        ({"status": "BLOCKED", "reason":
          "setup 失败：阶段动作未全部成功（AUTH_REQUIRED）"}, "env"),
        ({"status": "AUTH_REQUIRED"}, "env"),
        ({"status": "ENV_ERROR", "reason": "net::ERR_CONNECTION_REFUSED"}, "env"),
        ({"status": "BLOCKED", "reason": "登录态失效，请重新登录"}, "env"),
        ({"status": "FAILED", "verdict": "FAIL",
          "reason": "断言不符：expected 3 rows, got 2"}, "product"),
        ({"status": "FAILED", "verdict": "FAIL",
          "reason": "Locator.click: Timeout 30000ms exceeded, "
                    "waiting for locator('button')"}, "tool"),
        ({"status": "INCONCLUSIVE", "verdict": "INCONCLUSIVE",
          "reason": "证据缺失"}, "tool"),
        ({"status": "FAILED", "verdict": "FAIL", "reason": ""}, "product"),
    ]
    for row, expected in cases:
        assert classify_row(row) == expected, row


def test_classify_row_respects_four_bucket_hint_and_canonical_taxonomy():
    # 行上已有四分类结果时不再二次猜测
    assert classify_row({"status": "FAILED", "failure_class": "env",
                         "reason": "断言不符"}) == "env"
    # 旧运行遗留的规范分类可映射到四分类
    assert bucket_from_canonical("PREREQUISITE_FAILED") == "data"
    assert bucket_from_canonical("ASSET_MISSING") == "data"
    assert bucket_from_canonical("AUTH_FAILED") == "env"
    assert bucket_from_canonical("TIMEOUT") == "env"
    assert bucket_from_canonical("TARGET_FAIL") == "product"
    assert bucket_from_canonical("PLAN_ERROR") == "tool"
    assert bucket_from_canonical("UNKNOWN") == "tool"
    assert bucket_from_canonical("") is None


def test_aggregate_assigns_failure_classes_and_counts():
    rows = [
        {"case_id": "P1", "status": "PASSED", "verdict": "PASS",
         "suite_group": "read", "suite_duration_s": 0.1},
        {"case_id": "F1", "status": "FAILED", "verdict": "FAIL",
         "reason": "断言不符：expected 3 rows, got 2",
         "suite_group": "read", "suite_duration_s": 0.2},
        {"case_id": "E1", "status": "ENV_ERROR",
         "reason": "net::ERR_CONNECTION_RESET",
         "suite_group": "read", "suite_duration_s": 0.3},
        {"case_id": "D1", "status": "DATA_MISSING", "verdict": "BLOCKED",
         "reason": "缺少数据准备：D10.org", "data_missing": ["D10.org"],
         "failure_class": "data", "suite_group": "read", "suite_duration_s": 0.0},
    ]
    executed = []
    for row in rows:
        entry = _entry(row["case_id"])
        executed.append({"entry": entry, "row": row,
                         "result": {"status": row["status"]}})
    summary = aggregate(executed, suite_meta={
        "run_id": "suite-x", "suite_id": "x", "duration_s": 12.5})
    assert summary["failure_classes"] == {
        "data": 1, "env": 1, "product": 1, "tool": 0}
    assert summary["duration_s"] == 12.5
    assert "failure_class" not in rows[0]
    assert rows[1]["failure_class"] == "product"
    assert rows[1]["failure_class_label"] == "产品问题"
    assert rows[2]["failure_class_label"] == "环境问题"
    assert rows[3]["failure_class_label"] == "数据问题"


def test_blocked_row_leaves_classification_to_aggregate():
    entry = _entry("B1")
    blocked = _blocked_row(entry, {"title": "t"}, "BLOCKED",
                           "未执行：缺少角色输入", [])
    assert blocked["failure_class"] == ""
    missing = _blocked_row(entry, {"title": "t"}, "DATA_MISSING",
                           "缺少数据准备：D1.x", ["D1.x"])
    assert missing["failure_class"] == "data"


def test_annotate_failure_classes_returns_four_key_counts():
    rows = [{"status": "FAILED", "verdict": "FAIL", "reason": "断言不符"},
            {"status": "PASSED", "verdict": "PASS"}]
    counts = annotate_failure_classes(rows)
    assert counts == {"data": 0, "env": 0, "product": 1, "tool": 0}
    assert BUCKET_LABELS["product"] == "产品问题"


# ── 历史索引与趋势 ─────────────────────────────────────────────────
def test_load_history_orders_runs_and_tolerates_legacy_summary(tmp_path):
    root = tmp_path / "case-suites"
    _summary(root / "old", {
        "run_id": "r_old", "generated_at": "2026-12-01T10:00:00",
        "total": 4, "pass": 2, "fail": 1, "skip": 1,
        "cases": [{"case_id": "A", "status": "FAILED", "verdict": "FAIL",
                   "reason": "断言不符"}],
    })
    (root / "broken").mkdir(parents=True)
    (root / "broken" / "summary.json").write_text("{bad", encoding="utf-8")
    _summary(root / "new", {
        "run_id": "r_new", "generated_at": "2026-12-02T10:00:00",
        "status": "FAILED", "total": 3, "pass": 2, "fail": 1, "skip": 0,
        "data_missing": 1, "flaky": 1, "failure_classes":
            {"data": 1, "env": 0, "product": 1, "tool": 0},
        "suite": {"suite_id": "smoke", "duration_s": 42.0},
    })
    entries = load_history(root)
    assert [entry["run_id"] for entry in entries] == ["r_old", "r_new"]
    old, new = entries
    assert old["duration_s"] == 0 and old["flaky"] == 0
    assert old["data_missing"] == 0 and old["pass_rate"] == 50.0
    # 旧 summary 没有 failure_classes 时按 cases 回填
    assert old["failure_classes"] == {"data": 0, "env": 0, "product": 1, "tool": 0}
    assert new["duration_s"] == 42.0 and new["flaky"] == 1
    assert new["failure_classes"]["data"] == 1


def test_summarize_history_window_and_totals():
    entries = []
    for index in range(12):
        entries.append({
            "run_id": f"r{index}", "pass_rate": float(index), "duration_s": 10.0,
            "flaky": 1 if index == 11 else 0,
            "data_missing": 1 if index >= 10 else 0,
            "failure_classes": {"data": 1, "env": 0, "product": 0, "tool": 0},
        })
    trend = summarize_history(entries, window=10)
    assert trend["runs"] == 12 and trend["window"] == 10
    assert len(trend["pass_rate_series"]) == 10
    assert trend["pass_rate_series"][0] == 2.0
    assert trend["pass_rate_latest"] == 11.0
    assert trend["pass_rate_prev"] == 10.0
    assert trend["flaky_total"] == 1 and trend["data_missing_total"] == 2
    assert trend["failure_classes_total"]["data"] == 12
    assert trend["duration_avg_s"] == 10.0


def test_write_and_publish_history_persist_json_and_index(tmp_path):
    root = tmp_path / "case-suites"
    _summary(root / "a", {"run_id": "a", "generated_at": "2026-12-01T10:00:00",
                          "total": 1, "pass": 1, "fail": 0, "skip": 0})
    _summary(root / "b", {"run_id": "b", "generated_at": "2026-12-02T10:00:00",
                          "total": 2, "pass": 1, "fail": 1, "skip": 0,
                          "flaky": 1, "suite": {"duration_s": 5.0}})
    path = write_history(root)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["trend"]["runs"] == 2
    assert [run["run_id"] for run in payload["runs"]] == ["a", "b"]
    published = publish_history(root / "b")
    assert Path(published["history"]) == path
    index_html = Path(published["index"]).read_text(encoding="utf-8")
    assert "a/report.html" in index_html and "b/report.html" in index_html


# ── HTML 报告增强 ─────────────────────────────────────────────────
def test_render_summary_shows_failure_class_flaky_role_and_first_attempt(tmp_path):
    run_dir = tmp_path / "run"
    _summary(run_dir, {
        "run_id": "suite-report", "generated_at": "2026-12-02T10:00:00",
        "total": 2, "pass": 1, "fail": 1, "skip": 0,
        "failure_classes": {"data": 0, "env": 0, "product": 1, "tool": 0},
        "cases": [{
            "case_id": "R1", "title": "重跑通过", "verdict": "PASS",
            "status": "PASSED", "attempt": 2, "flaky": True,
            "role": "default", "session_source": "role_pool",
            "first_attempt": {"status": "FAILED",
                              "error": "net::ERR_CONNECTION_RESET",
                              "reason": "环境抖动"},
            "execution": {"technical_verdict": "PASS",
                          "actions_replayed": [], "duration_s": 1},
            "acceptance": {"verdict": "PASS", "coverage": 1.0,
                           "results": [], "unresolved": []},
            "evidence": {},
        }, {
            "case_id": "F1", "title": "业务断言失败", "verdict": "FAIL",
            "status": "FAILED", "failure_class": "product",
            "execution": {"technical_verdict": "FAIL", "actions_replayed": [],
                          "error": "expected 3 rows, got 2"},
            "acceptance": {"verdict": "FAIL", "coverage": 1.0,
                           "results": [], "unresolved": []},
            "evidence": {},
        }],
    })
    report = render_summary(run_dir).read_text(encoding="utf-8")
    assert "产品问题" in report
    assert "flaky·重跑通过" in report
    assert "角色 default" in report and "登录态 role_pool" in report
    assert "首轮失败（重跑通过）" in report
    assert "net::ERR_CONNECTION_RESET" in report
    assert "失败分类：数据 0 · 环境 0 · 产品 1 · 工具 0" in report


def test_render_summary_derives_failure_class_for_legacy_rows(tmp_path):
    run_dir = tmp_path / "run"
    _summary(run_dir, {
        "run_id": "legacy", "total": 1, "pass": 0, "fail": 1, "skip": 0,
        "cases": [{
            "case_id": "F1", "title": "旧报告", "verdict": "FAIL",
            "status": "FAILED", "reason": "断言不符：expected 3 rows, got 2",
            "execution": {}, "acceptance": {}, "evidence": {},
        }],
    })
    report = render_summary(run_dir).read_text(encoding="utf-8")
    assert "产品问题" in report
    assert "失败分类：数据 0 · 环境 0 · 产品 1 · 工具 0" in report


def test_render_summary_recomputes_stale_legacy_failure_class(tmp_path):
    # 旧版 _blocked_row 把所有受阻行硬编码成 data；带 AUTH_REQUIRED 的
    # setup 失败必须按原始证据重算为环境问题，不能被旧字段带偏。
    run_dir = tmp_path / "run"
    _summary(run_dir, {
        "run_id": "legacy-stale", "total": 1, "pass": 0, "fail": 1, "skip": 0,
        "cases": [{
            "case_id": "W8-08", "title": "旧受阻行", "verdict": "BLOCKED",
            "status": "BLOCKED", "failure_class": "data",
            "reason": "setup 失败：阶段动作未全部成功（AUTH_REQUIRED）",
            "execution": {}, "acceptance": {}, "evidence": {},
        }],
    })
    report = render_summary(run_dir).read_text(encoding="utf-8")
    assert "环境问题" in report and "数据问题" not in report
    assert "失败分类：数据 0 · 环境 1 · 产品 0 · 工具 0" in report


def test_render_summary_adds_history_trend_block(tmp_path):
    root = tmp_path / "case-suites"
    _summary(root / "old-run", {
        "run_id": "old-run", "generated_at": "2026-12-01T10:00:00",
        "total": 2, "pass": 1, "fail": 1, "skip": 0,
        "flaky": 1, "data_missing": 2,
        "failure_classes": {"data": 1, "env": 0, "product": 1, "tool": 0},
        "suite": {"duration_s": 12.0},
    })
    run_dir = root / "current"
    _summary(run_dir, {
        "run_id": "current", "generated_at": "2026-12-02T10:00:00",
        "total": 1, "pass": 1, "fail": 0, "skip": 0,
        "failure_classes": {"data": 0, "env": 0, "product": 0, "tool": 0},
        "cases": [{
            "case_id": "R1", "title": "ok", "verdict": "PASS",
            "status": "PASSED", "execution": {}, "acceptance": {}, "evidence": {},
        }],
    })
    report = render_summary(run_dir).read_text(encoding="utf-8")
    assert "历史趋势" in report
    assert "old-run" in report
    assert "flaky 1" in report and "数据缺失 2" in report
    assert "失败分类：数据 1 · 环境 0 · 产品 1 · 工具 0" in report


def test_render_index_shows_suite_metrics_with_legacy_compatibility(tmp_path):
    root = tmp_path / "case-suites"
    _summary(root / "legacy", {"run_id": "legacy", "total": 2, "pass": 1,
                               "fail": 1, "skip": 0})
    _summary(root / "suite-run", {
        "run_id": "suite-run", "total": 2, "pass": 2, "fail": 0, "skip": 0,
        "flaky": 1, "data_missing": 3, "suite": {"duration_s": 56.8},
    })
    index = render_index(root)
    assert index is not None
    html = index.read_text(encoding="utf-8")
    assert "legacy/report.html" in html and "suite-run/report.html" in html
    assert "耗时" in html and "flaky" in html and "数据缺失" in html
    assert "56.8" in html
