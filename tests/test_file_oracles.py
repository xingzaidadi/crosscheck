"""A2 下载文件内容断言:列头/行数/工作表/单元格,以及接入 verifier 的门禁口径。"""
from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import Workbook

from core.file_oracles import evaluate_file_oracle


def make_book(path: Path, *, extra_sheet: bool = False) -> Path:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "明细"
    sheet.append(["序号", "名称", "金额"])
    sheet.append([1, "苹果", 10.5])
    sheet.append([2, "梨", 3])
    if extra_sheet:
        workbook.create_sheet("汇总").append(["合计", 13.5])
    workbook.save(path)
    return path


def oracle(exe: dict, **extra) -> dict:
    """执行计划形状:kind 扁平在顶层(与 oracle_to_plan_oracle 输出一致)。"""
    return {"id": "A-001", "proof": "ui", "operator": "equals", "strength": "L2",
            "source": "导出文件包含 3 列表头", "kind": "download_file",
            "expected": exe.get("expected"),
            "exec": {"kind": "download_file", **exe}, **extra}


def test_columns_equals_pass_and_fail(tmp_path):
    book = make_book(tmp_path / "a.xlsx")
    ok = evaluate_file_oracle(oracle({"check": "columns_equals",
                                      "expected": ["序号", "名称", "金额"]}),
                              {"last_download": str(book)})
    assert ok["passed"] is True, ok
    missing_column = evaluate_file_oracle(oracle({"check": "columns_equals",
                                                  "expected": ["序号", "名称"]}),
                                          {"last_download": str(book)})
    assert missing_column["passed"] is False
    assert "表头不一致" in missing_column["message"]


def test_rows_equals_count_and_full_table(tmp_path):
    book = make_book(tmp_path / "a.xlsx")
    count = evaluate_file_oracle(oracle({"check": "rows_equals", "expected": 2}),
                                 {"last_download": str(book)})
    assert count["passed"] is True, count
    wrong = evaluate_file_oracle(oracle({"check": "rows_equals", "expected": 3}),
                                 {"last_download": str(book)})
    assert wrong["passed"] is False and wrong["actual"] == 2
    table = evaluate_file_oracle(oracle({"check": "rows_equals",
                                         "expected": [["1", "苹果", "10.5"],
                                                      ["2", "梨", "3"]]}),
                                 {"last_download": str(book)})
    assert table["passed"] is True, table


def test_sheet_exists_and_missing(tmp_path):
    book = make_book(tmp_path / "a.xlsx", extra_sheet=True)
    ok = evaluate_file_oracle(oracle({"check": "sheet_exists",
                                      "expected": ["明细", "汇总"]}),
                              {"last_download": str(book)})
    assert ok["passed"] is True, ok
    bad = evaluate_file_oracle(oracle({"check": "sheet_exists", "expected": "不存在"}),
                               {"last_download": str(book)})
    assert bad["passed"] is False and "缺少工作表" in bad["message"]


def test_cell_equals_numeric_and_text(tmp_path):
    book = make_book(tmp_path / "a.xlsx")
    number = evaluate_file_oracle(oracle({"check": "cell_equals", "cell": "C2",
                                          "expected": 10.5}),
                                  {"last_download": str(book)})
    assert number["passed"] is True, number
    text = evaluate_file_oracle(oracle({"check": "cell_equals", "cell": "B3",
                                        "expected": "梨"}),
                                {"last_download": str(book)})
    assert text["passed"] is True, text
    wrong = evaluate_file_oracle(oracle({"check": "cell_equals", "cell": "B2",
                                         "expected": "香蕉"}),
                                 {"last_download": str(book)})
    assert wrong["passed"] is False and "不一致" in wrong["message"]


def test_missing_file_and_unsupported_suffix_fail(tmp_path):
    missing = evaluate_file_oracle(oracle({"check": "rows_equals", "expected": 1}), {})
    assert missing["passed"] is False and "不存在" in missing["message"]
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    bad = evaluate_file_oracle(oracle({"check": "rows_equals", "expected": 1}),
                               {"last_download": str(pdf)})
    assert bad["passed"] is False and "不支持的文件类型" in bad["message"]


def test_csv_columns_and_template_file(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("名称,数量\n苹果,1\n", encoding="utf-8-sig")
    row = evaluate_file_oracle(
        {"id": "A-002", "proof": "ui", "operator": "columns_equals",
         "file": "${last_download}",
         "exec": {"kind": "download_file", "check": "columns_equals",
                  "expected": ["名称", "数量"]}},
        {"last_download": str(path)})
    assert row["passed"] is True, row


def test_verifier_gates_on_file_oracle_without_touching_page(tmp_path):
    from core.ui_agent.verifier import verify

    class NoPage:
        def __getattr__(self, name):  # 页面类断言一旦被调用,测试立刻失败
            raise AssertionError(f"download_file 断言不应访问页面: {name}")

    book = make_book(tmp_path / "a.xlsx")
    rows = verify(NoPage(), [oracle({"check": "columns_equals",
                                     "expected": ["序号", "名称", "金额"]})],
                  "", files={"last_download": str(book)})
    assert [row["passed"] for row in rows] == [True]
    assert rows[0]["gating"] is True

    weak = verify(NoPage(), [oracle({"check": "sheet_exists", "expected": "明细"})],
                  "", files={"last_download": str(book)})
    assert weak[0]["gating"] is False  # 只证明存在,不作门禁


def test_v2_accepts_file_operators_and_compiles_to_plan():
    from core.case_execution import oracle_to_plan_oracle
    from core.case_v2 import validate_v2

    case = {
        "schema_version": 2, "case_id": "TC-FILE", "title": "导出校验",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "TC-FILE"}, "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {"url": "https://x.test/list"}},
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": [{
            "id": "A-001", "proof": "ui", "operator": "columns_equals",
            "subject": "导出文件表头",
            "strength": "L2", "source": "导出文件包含 3 列表头",
            "expected": ["序号", "名称", "金额"],
            "exec": {"kind": "download_file", "check": "columns_equals",
                     "expected": ["序号", "名称", "金额"]},
        }],
    }
    assert validate_v2(case) == [], validate_v2(case)
    plan_oracle = oracle_to_plan_oracle(case["oracles"][0])
    assert plan_oracle["kind"] == "download_file"
    assert plan_oracle["gating"] is True