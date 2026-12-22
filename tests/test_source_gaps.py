"""P2:前端 i18n 文案解析不到的标签必须作为缺口(product gap)进入产物。

绑定本身只是"能点"的前提;"哪些控件文案没解析出来"决定用例生成/评审下一轮
该补什么。缺口不能因为"没有生成任何绑定"就消失——那正是最需要提示的情况。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from core.case_evidence import analyze_sources

ROOT = Path(__file__).resolve().parent.parent


def _vue(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "OrderView.vue"
    path.write_text(f"<template>\n{body}\n</template>\n", encoding="utf-8")
    return path


def test_analyze_sources_keeps_unresolved_labels_without_any_binding(tmp_path):
    vue = _vue(tmp_path, "<el-button>{{ t('order.submit') }}</el-button>")
    out = tmp_path / "evidence"
    out.mkdir()

    analysis = analyze_sources([str(vue)], out)

    ui = analysis["ui_bindings"]
    assert ui["count"] == 0
    assert ui["unresolved_count"] == 1
    assert ui["unresolved_labels"][0]["text"] == "{{ t('order.submit') }}"
    assert ui["unresolved_labels"][0]["file"] == "OrderView.vue"
    assert ui["path"], "只有缺口时也要落盘 ui_bindings.json,便于报告引用"
    payload = json.loads(Path(ui["path"]).read_text(encoding="utf-8"))
    assert payload["unresolved_labels"]


def test_analyze_sources_counts_unresolved_next_to_bindings(tmp_path):
    vue = _vue(
        tmp_path,
        '<el-button data-testid="refresh">刷新</el-button>\n'
        "<el-button>{{ t('order.export') }}</el-button>",
    )
    out = tmp_path / "evidence"
    out.mkdir()

    ui = analyze_sources([str(vue)], out)["ui_bindings"]

    assert ui["count"] == 1
    assert ui["unresolved_count"] == 1


def test_case_run_plan_only_surfaces_unresolved_labels(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "profiles").mkdir(parents=True)
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "gap.yaml").write_text(
        "\n".join([
            "schema_version: 2",
            "case_id: GAP-01",
            "title: 缺口样例",
            "traceability: {requirements: [], rules: [], risks: []}",
            "intent: {under_test: 订单列表}",
            "preconditions: []",
            "action: {capability: order.list}",
            "write_risk: read",
            "steps:",
            '  - {action: page, value: "https://example.invalid/"}',
            "oracles:",
            "  - id: o1",
            "    subject: 页面可访问",
            "    operator: equals",
            "    expected: true",
            "    proof: ui",
            "    strength: strict",
            "    source: 需求 R1",
            "    exec: {kind: page_health}",
            "risk: read_only",
            "",
        ]),
        encoding="utf-8",
    )
    vue = _vue(tmp_path, "<el-button>{{ t('order.submit') }}</el-button>")

    proc = subprocess.run(
        [sys.executable, str(ROOT / "crosscheck_cli.py"), "case-run",
         "--compiled", "--cases", str(cases), "--workspace", str(workspace),
         "--source", str(vue), "--plan-only", "--run-id", "gaps"],
        cwd=str(ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = workspace / "reports" / "case-runs" / "gaps"
    plan = json.loads((report / "compiled_plan.json").read_text(encoding="utf-8"))
    ui = plan["ui_bindings"]
    assert ui["unresolved_count"] == 1
    assert ui["unresolved_labels"][0]["text"].startswith("{{")
