"""P4 断言升级：table_row / table_row_count / xlsx_content / api_json /
api_request_field / field_readonly 的 PASS / FAIL / INCONCLUSIVE 三态。

UI 判定用内联 HTML + 本地 Playwright；xlsx 与 API 断言离线可跑。
"""
from __future__ import annotations

import contextlib

from openpyxl import Workbook

import pytest

from core.layer_assertions import evaluate_api_oracle
from core.ui_exec import evaluate_oracle


@contextlib.contextmanager
def _page(html: str):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(
                f"<!doctype html><html><head><meta charset=utf-8></head>"
                f"<body>{html}</body></html>")
            yield page
        finally:
            browser.close()


TABLE = """
<table>
  <thead><tr><th>组织</th><th>处理人</th><th>状态</th></tr></thead>
  <tbody>
    <tr><td>自动化测试部-P2</td><td>刘四星</td><td>启用</td></tr>
    <tr><td>自动化测试部-P2</td><td>张三</td><td>停用</td></tr>
    <tr><td>财务部</td><td>李四</td><td>启用</td></tr>
  </tbody>
</table>
"""


def _passed(page, oracle, **kwargs):
    return evaluate_oracle(page, oracle, **kwargs)["passed"]


# ── field_readonly ─────────────────────────────────────────────────
def test_field_readonly_variants():
    with _page("<div class='hi-v5-form-item'><label>单号</label>"
               "<input value='A' readonly></div>") as page:
        assert _passed(page, {"kind": "field_readonly", "value": "单号"}) is True
    with _page("<div class='hi-v5-form-item'><label>单号</label>"
               "<input value='A'></div>") as page:
        assert _passed(page, {"kind": "field_readonly", "value": "单号"}) is False
    with _page("<div class='hi-v5-form-item'><label>类型</label>"
               "<select disabled><option>x</option></select></div>") as page:
        assert _passed(page, {"kind": "field_readonly", "value": "类型"}) is True
    # 定位不到字段 → INCONCLUSIVE，不能因为正文没有可编辑控件就判只读
    with _page("<p>无关内容</p>") as page:
        assert _passed(page, {"kind": "field_readonly", "value": "单号"}) is None


# ── table_row_count ────────────────────────────────────────────────
def test_table_row_count_matches_row_text():
    with _page(TABLE) as page:
        assert _passed(page, {"kind": "table_row_count",
                              "row_text": "自动化测试部-P2", "expected": 2}) is True
        assert _passed(page, {"kind": "table_row_count",
                              "row_text": "自动化测试部-P2", "expected": 3}) is False
        # 空 row_text 统计全部数据行（不含表头）
        assert _passed(page, {"kind": "table_row_count", "row_text": "",
                              "expected": 3}) is True
    with _page("<p>没有表格</p>") as page:
        assert _passed(page, {"kind": "table_row_count",
                              "row_text": "x", "expected": 0}) is None


# ── table_row ──────────────────────────────────────────────────────
def test_table_row_presence_and_columns():
    with _page(TABLE) as page:
        assert _passed(page, {"kind": "table_row",
                              "row_text": "自动化测试部-P2"}) is True
        assert _passed(page, {"kind": "table_row", "row_text": "不存在"}) is False
        assert _passed(page, {"kind": "table_row", "row_text": "不存在",
                              "present": False}) is True
        # 列值在表头定位后精确匹配
        assert _passed(page, {"kind": "table_row", "row_text": "自动化测试部-P2",
                              "columns": {"状态": "停用"}}) is True
        assert _passed(page, {"kind": "table_row", "row_text": "自动化测试部-P2",
                              "columns": {"状态": "未知"}}) is False
        # 多片段必须同一行
        assert _passed(page, {"kind": "table_row",
                              "all_of": ["自动化测试部-P2", "刘四星"]}) is True
        assert _passed(page, {"kind": "table_row",
                              "all_of": ["自动化测试部-P2", "李四"]}) is False
    with _page("<p>没有表格</p>") as page:
        assert _passed(page, {"kind": "table_row", "row_text": "x"}) is None


# ── xlsx_content ───────────────────────────────────────────────────
def _write_xlsx(path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "导出"
    sheet.append(["组织", "处理人", "状态"])
    sheet.append(["自动化测试部-P2", "刘四星", "启用"])
    workbook.save(path)


def test_xlsx_content_reads_latest_download_artifact(tmp_path):
    target = tmp_path / "export.xlsx"
    _write_xlsx(target)
    artifacts = [{"path": str(target), "key": "asset_file", "action": "download"}]
    oracle = {"kind": "xlsx_content", "contains": ["自动化测试部-P2"]}
    result = evaluate_oracle(None, oracle, artifacts=artifacts)
    assert result["passed"] is True
    assert result["actual"]["sheet"] == "导出" and result["actual"]["rows"] == 2
    assert evaluate_oracle(None, {**oracle, "contains": ["不存在"]},
                           artifacts=artifacts)["passed"] is False
    assert evaluate_oracle(None, {**oracle, "headers": ["组织", "处理人"]},
                           artifacts=artifacts)["passed"] is True
    assert evaluate_oracle(None, {**oracle, "headers": ["组织", "缺失列"]},
                           artifacts=artifacts)["passed"] is False
    # 只有 1 个数据行（不含表头）
    assert evaluate_oracle(None, {**oracle, "min_rows": 2},
                           artifacts=artifacts)["passed"] is False
    assert evaluate_oracle(None, {**oracle, "min_rows": 1},
                           artifacts=artifacts)["passed"] is True
    # 含表头的总行数（表头 + 1 行 = 2）
    assert evaluate_oracle(None, {**oracle, "min_total_rows": 2},
                           artifacts=artifacts)["passed"] is True
    assert evaluate_oracle(None, {**oracle, "min_total_rows": 3},
                           artifacts=artifacts)["passed"] is False
    assert evaluate_oracle(None, {**oracle,
                                  "row_match": {"组织": "自动化测试部-P2", "状态": "启用"}},
                           artifacts=artifacts)["passed"] is True
    assert evaluate_oracle(None, {**oracle,
                                  "row_match": {"组织": "自动化测试部-P2", "状态": "停用"}},
                           artifacts=artifacts)["passed"] is False


def test_xlsx_content_explicit_file_and_missing_evidence(tmp_path):
    target = tmp_path / "direct.xlsx"
    _write_xlsx(target)
    assert evaluate_oracle(None, {"kind": "xlsx_content", "file": str(target),
                                  "contains": ["刘四星"]})["passed"] is True
    # 既没有下载产物也没有显式文件 → 证据不足，绝不默认通过
    assert evaluate_oracle(None, {"kind": "xlsx_content",
                                  "contains": ["x"]})["passed"] is None
    assert evaluate_oracle(None, {"kind": "xlsx_content",
                                  "file": str(tmp_path / "missing.xlsx"),
                                  "contains": ["x"]})["passed"] is None


# ── API：api_request_field / api_json ──────────────────────────────
def test_api_request_field_checks_request_body():
    events = [{"id": "e1", "method": "POST", "url": "https://x.test/api/save",
               "status": 200, "request_body": '{"org": "自动化测试部-P2"}'}]
    assert evaluate_api_oracle(
        {"exec": {"kind": "api_request_field", "value": "自动化测试部-P2"}},
        events)["status"] == "PASSED"
    assert evaluate_api_oracle(
        {"exec": {"kind": "api_request_field", "value": "不存在"}},
        events)["status"] == "FAILED"
    assert evaluate_api_oracle(
        {"exec": {"kind": "api_request_field", "value": "x"}},
        [{"id": "e2", "url": "https://x.test/api/save", "status": 200}])["status"] \
        == "INCONCLUSIVE"


def test_api_json_matches_response_subset():
    events = [{"id": "e3", "method": "GET", "url": "https://x.test/api/list",
               "status": 200,
               "body": {"code": 200, "data": {"total": 2,
                                              "rows": [{"org": "A"}]}}}]
    assert evaluate_api_oracle(
        {"exec": {"kind": "api_json", "path": "/api/list",
                  "json": {"code": 200, "data": {"total": 2}}}},
        events)["status"] == "PASSED"
    assert evaluate_api_oracle(
        {"exec": {"kind": "api_json", "path": "/api/list",
                  "json": {"data": {"total": 3}}}},
        events)["status"] == "FAILED"
    assert evaluate_api_oracle(
        {"exec": {"kind": "api_json", "path": "/api/list", "json": {}}},
        events)["status"] == "NEEDS_CONFIG"
    assert evaluate_api_oracle(
        {"exec": {"kind": "api_json", "path": "/api/none",
                  "json": {"code": 200}}},
        events)["status"] == "INCONCLUSIVE"


# ── verifier 把 download 产物传给 xlsx 断言 ────────────────────────
def test_verifier_passes_download_artifacts_to_xlsx_oracle(tmp_path):
    target = tmp_path / "download.xlsx"
    _write_xlsx(target)
    from core.ui_agent.verifier import verify
    actions = [{"action": "download", "ok": True, "asset_file": str(target)}]
    rows = verify(None, [{"proof": "ui", "kind": "xlsx_content",
                          "contains": ["自动化测试部-P2"]}], "", actions=actions)
    assert rows and rows[0]["passed"] is True


# ── 编译器产出执行器支持的 kind ────────────────────────────────────
def test_compiler_emits_table_row_and_xlsx_kinds():
    from core.rule_case_compiler import parse_expect
    step, issue = parse_expect("表格中「自动化测试部-P2」行存在", 1)
    assert issue is None
    assert step["exec"] == {"kind": "table_row", "row_text": "自动化测试部-P2",
                            "present": True}
    step, issue = parse_expect("表格中「自动化测试部-P2」行不存在", 1)
    assert step["exec"]["present"] is False
    step, issue = parse_expect("导出文件包含「自动化测试部-P2」", 1)
    assert issue is None
    assert step["exec"]["kind"] == "xlsx_content"
    assert step["exec"]["contains"] == ["自动化测试部-P2"]
