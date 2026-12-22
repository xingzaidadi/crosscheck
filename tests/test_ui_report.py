import json
from pathlib import Path

from scripts.render_ui_report import render_summary


def test_ui_report_renders_source_actions_assertions_and_run_relative_evidence(tmp_path: Path):
    run_dir = tmp_path / "run"
    case_dir = run_dir / "TC115"
    case_dir.mkdir(parents=True)
    (case_dir / "before.png").write_bytes(b"png")
    (case_dir / "after.png").write_bytes(b"png")
    (case_dir / "recording.webm").write_bytes(b"webm")
    (case_dir / "page.html").write_text("<main>list</main>", encoding="utf-8")
    summary = {
        "run_id": "report-test",
        "cases": [{
            "case_id": "TC115", "title": "默认待处理", "verdict": "INCONCLUSIVE",
            "source_steps": "打开需求列表\n点击待处理",
            "source_expected": "默认展示待处理单据",
            "source_preconditions": "使用只读账号",
            "source_module": "需求管理",
            "execution": {"technical_verdict": "PASS", "actions_replayed": [
                {"action": "click", "target": "待处理", "ok": True},
            ]},
            "acceptance": {"verdict": "INCONCLUSIVE", "coverage": 0.5,
                           "results": [{"value": "待处理", "actual": True, "passed": True}],
                           "unresolved": ["展示状态符合预期"]},
            "evidence": {"screenshots": [str(case_dir / "before.png"), "TC115/after.png"],
                         "video": "TC115/recording.webm", "html": "TC115/page.html",
                         "network_diagnostics": {"count": 1, "requests": []}},
        }, {
            "case_id": "TC116", "title": "筛选", "verdict": "BLOCKED",
            "reason": "未执行：缺少角色输入", "execution": {}, "acceptance": {}, "evidence": {},
        }],
    }
    summary_path = run_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")

    report_path = render_summary(run_dir)

    report = report_path.read_text(encoding="utf-8")
    assert "原始步骤" in report and "打开需求列表" in report
    assert "原始预期" in report and "默认展示待处理单据" in report
    assert "步骤 1" in report and "断言覆盖率" in report
    assert "<img" in report and "<video controls" in report
    assert "TC115/before.png" in report and "C:\\" not in report
    assert "UI 诊断" in report and "API（未执行）" in report and "DB（未执行）" in report
    assert "未执行，无截图、录屏或页面 HTML" in report
    assert summary_path.read_text(encoding="utf-8") == json.dumps(summary, ensure_ascii=False)


def test_ui_report_rejects_evidence_outside_run_directory(tmp_path: Path):
    run_dir = tmp_path / "run"
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"png")
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "path-test",
        "cases": [{"case_id": "TC1", "title": "blocked", "verdict": "BLOCKED",
                   "execution": {}, "acceptance": {},
                   "evidence": {"screenshots": [str(outside)]}}],
    }), encoding="utf-8")

    report = render_summary(run_dir).read_text(encoding="utf-8")

    assert str(outside) not in report
    assert "截图 1 不存在或不在运行目录内" in report


def test_ui_report_renders_real_cross_layer_verdicts(tmp_path: Path):
    """P0-1:API/DB 有真实判定时必须渲染结果,不能继续显示"未执行"。"""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "cross-layer-test",
        "cases": [{
            "case_id": "TC36", "title": "审批写入价格库", "verdict": "FAIL",
            "execution": {"technical_verdict": "PASS", "actions_replayed": []},
            "acceptance": {"verdict": "PASS", "coverage": 1.0, "results": [], "unresolved": []},
            "layers": {
                "api": {"status": "PASSED", "message": "1 条 API 断言：通过 1",
                        "results": [{"id": "A-001", "kind": "api_request",
                                     "source": "调用审批接口", "expected": 200,
                                     "actual": [200], "status": "PASSED"}]},
                "db": {"status": "FAILED", "message": "1 条 DB 断言：失败 1",
                       "results": [{"id": "A-002", "kind": "db_row_exists",
                                    "source": "approved_value 写入", "expected": "row exists",
                                    "actual": {"count": 0}, "status": "FAILED"}]},
            },
            "evidence": {},
        }],
    }, ensure_ascii=False), encoding="utf-8")

    report = render_summary(run_dir).read_text(encoding="utf-8")

    assert "API 验收" in report and "DB 验收" in report
    assert "A-001" in report and "A-002" in report
    assert "调用审批接口" in report and "approved_value 写入" in report
    assert "一致 ✓" in report and "不一致 ✗" in report
    assert "API（未执行）" not in report and "DB（未执行）" not in report


def test_inconclusive_is_not_rendered_as_inconsistent(tmp_path: Path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "inconclusive-test",
        "cases": [{
            "case_id": "TC1", "title": "partial evidence", "verdict": "INCONCLUSIVE",
            "execution": {"technical_verdict": "PASS", "actions_replayed": []},
            "acceptance": {"verdict": "INCONCLUSIVE", "coverage": 0.5,
                           "results": [{"value": "状态", "actual": True, "passed": True}],
                           "unresolved": ["业务规则"]},
            "evidence": {},
        }],
    }, ensure_ascii=False), encoding="utf-8")

    report = render_summary(run_dir).read_text(encoding="utf-8")

    assert "无法判定（证据不完整）" in report
    assert "UI 业务验收" in report
    assert "不一致 ✗" not in report


_QUALITY = {
    "score": 85.5, "grade": "B",
    "dimensions": [
        {"name": "execution", "label": "执行完成率", "applicable": True,
         "weight": 0.2, "ratio": 1.0, "score": 100.0},
        {"name": "evidence", "label": "证据完整率", "applicable": False,
         "weight": 0.0, "ratio": 0.0, "score": 0.0},
    ],
    "penalties": [{"kind": "blocked", "label": "环境/权限阻断", "count": 1, "points": 3}],
    "facts": {
        "coverage": {
            "pages": {"total": 2, "executed": 2, "rate": 1.0},
            "api": {"requested": 2, "executed": 1, "passed": 1, "rate": 0.5,
                    "pass_rate": 0.5},
            "db": {"requested": 1, "executed": 0, "passed": 0, "rate": 0.0,
                   "pass_rate": 0.0},
            "rules": {"total": 2, "covered": 1, "rate": 0.5},
        },
        "failure_attribution": {"locator": 1, "assertion": 1, "environment": 1,
                                "auth": 0, "cleanup": 0, "other": 0},
        "failure_locatable": {"failed_cases": 3, "locatable": 2, "rate": 0.6667},
    },
    "findings": ["TC1: 目标控件定位失效"],
}

_GAPS = {"kind": "unresolved_labels", "count": 2, "items": [
    {"selector": "", "kind": "button", "text": "{{ t('order.export') }}",
     "file": "OrderView.vue"},
    {"selector": "#submit", "kind": "button", "text": "{{ t('order.submit') }}",
     "file": "OrderView.vue"},
]}


def test_ui_report_embeds_quality_coverage_attribution_and_i18n_gaps(tmp_path: Path):
    """P0-3:汇总页必须自带质量分、覆盖率、失败归因和未解析 i18n 文案。"""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "quality-test",
        "cases": [{"case_id": "TC1", "title": "t", "verdict": "PASS",
                   "execution": {}, "acceptance": {}, "evidence": {}}],
        "run_quality": _QUALITY,
        "source_gaps": _GAPS,
    }, ensure_ascii=False), encoding="utf-8")

    report = render_summary(run_dir).read_text(encoding="utf-8")

    assert "运行质量" in report and "85.5 / 100 · B" in report
    assert "执行完成率" in report and "证据完整率" in report
    assert "环境/权限阻断" in report and "TC1: 目标控件定位失效" in report
    assert "覆盖率" in report
    for label in ("页面", "接口", "数据库", "规则"):
        assert label in report
    assert "失败归因" in report and "定位失效" in report and "断言失败" in report
    assert "可定位率" in report and "67%" in report
    assert "未解析前端文案" in report
    assert "order.export" in report and "OrderView.vue" in report


def test_ui_report_coverage_includes_requirement_row_only_when_declared(tmp_path: Path):
    """P2-3:用例声明了 PRD traceability 时,汇总页覆盖率带 PRD 需求行。"""
    with_requirements = json.loads(json.dumps(_QUALITY))
    with_requirements["facts"]["coverage"]["requirements"] = {
        "total": 4, "covered": 3, "rate": 0.75, "uncovered": ["PRD-9"]}
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "req-test",
        "cases": [{"case_id": "TC1", "title": "t", "verdict": "PASS",
                   "execution": {}, "acceptance": {}, "evidence": {}}],
        "run_quality": with_requirements,
    }, ensure_ascii=False), encoding="utf-8")
    report = render_summary(run_dir).read_text(encoding="utf-8")
    assert "PRD 条目 75%" in report

    # 没有声明 traceability 的旧 summary 不出现空行。
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "summary.json").write_text(json.dumps({
        "run_id": "legacy-test",
        "cases": [{"case_id": "TC1", "title": "t", "verdict": "PASS",
                   "execution": {}, "acceptance": {}, "evidence": {}}],
        "run_quality": _QUALITY,
    }, ensure_ascii=False), encoding="utf-8")
    legacy_report = render_summary(legacy_dir).read_text(encoding="utf-8")
    # badge 里不带条目占比、覆盖率表也不出现"PRD 条目"行。
    assert "· PRD 条目" not in legacy_report
    assert "<td>PRD 条目</td>" not in legacy_report


def test_ui_report_reads_run_quality_json_when_summary_lacks_it(tmp_path: Path):
    """旧 summary 没有 run_quality 时,从同目录 run_quality.json 回填。"""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "run_id": "fallback-test",
        "cases": [{"case_id": "TC1", "title": "t", "verdict": "PASS",
                   "execution": {}, "acceptance": {}, "evidence": {}}],
    }, ensure_ascii=False), encoding="utf-8")
    (run_dir / "run_quality.json").write_text(
        json.dumps(_QUALITY, ensure_ascii=False), encoding="utf-8")

    report = render_summary(run_dir).read_text(encoding="utf-8")

    assert "85.5 / 100 · B" in report
    assert "失败归因" in report
