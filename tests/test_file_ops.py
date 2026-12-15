"""下载文件的本地编辑:格式、操作与错误边界。"""
from __future__ import annotations

import csv

import pytest
from openpyxl import Workbook, load_workbook

from core.file_ops import FileEditError, edit_file


def _make_xlsx(path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    sheet["A1"] = "原始值"
    sheet["A2"] = 1
    sheet["B1"] = "待替换-旧-后缀"
    workbook.save(path)
    return path


def test_set_cell_by_ref_keeps_other_cells(tmp_path):
    src = _make_xlsx(tmp_path / "a.xlsx")
    out = edit_file(src, [{"op": "set_cell", "cell": "A1", "value": "新值"}])
    assert out.name == "a.edited.xlsx"
    sheet = load_workbook(out).active
    assert sheet["A1"].value == "新值"
    assert sheet["A2"].value == 1
    assert load_workbook(src).active["A1"].value == "原始值"  # 源文件不被改动


def test_set_cell_by_row_and_column_and_sheet_name(tmp_path):
    src = _make_xlsx(tmp_path / "a.xlsx")
    out = edit_file(src, [{"op": "set_cell", "sheet": "Sheet1",
                           "row": 2, "column": "B", "value": "写入"}])
    assert load_workbook(out).active["B2"].value == "写入"


def test_append_row_and_replace_text(tmp_path):
    src = _make_xlsx(tmp_path / "a.xlsx")
    out = edit_file(src, [
        {"op": "append_row", "values": ["x", "y"]},
        {"op": "replace_text", "old": "旧", "new": "新"},
    ])
    sheet = load_workbook(out).active
    assert [cell.value for cell in sheet[sheet.max_row]] == ["x", "y"]
    assert sheet["B1"].value == "待替换-新-后缀"


def test_csv_round_trip(tmp_path):
    src = tmp_path / "a.csv"
    src.write_text("名称,数量\n苹果,1\n梨,2\n", encoding="utf-8-sig")
    out = edit_file(src, [
        {"op": "set_cell", "cell": "B2", "value": "9"},
        {"op": "append_row", "values": ["桃", "3"]},
    ])
    rows = list(csv.reader(out.open(encoding="utf-8-sig")))
    assert rows[1] == ["苹果", "9"]
    assert rows[-1] == ["桃", "3"]


def test_csv_reject_gbk_decode_fallback(tmp_path):
    src = tmp_path / "b.csv"
    src.write_bytes("名称\n苹果\n".encode("gbk"))
    out = edit_file(src, [{"op": "replace_text", "old": "苹果", "new": "香蕉"}])
    assert "香蕉" in out.read_text(encoding="utf-8-sig")


def test_unsupported_suffix_rejected(tmp_path):
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4")
    with pytest.raises(FileEditError):
        edit_file(src, [{"op": "replace_text", "old": "a", "new": "b"}])


def test_missing_file_rejected(tmp_path):
    with pytest.raises(FileNotFoundError):
        edit_file(tmp_path / "nope.xlsx", [{"op": "replace_text", "old": "a", "new": "b"}])


def test_empty_ops_rejected(tmp_path):
    src = _make_xlsx(tmp_path / "a.xlsx")
    with pytest.raises(FileEditError):
        edit_file(src, [])


def test_invalid_cell_and_operation_rejected(tmp_path):
    src = _make_xlsx(tmp_path / "a.xlsx")
    with pytest.raises(FileEditError):
        edit_file(src, [{"op": "set_cell", "cell": "??", "value": 1}])
    with pytest.raises(FileEditError):
        edit_file(src, [{"op": "drop_sheet"}])


def test_explicit_output_path(tmp_path):
    src = _make_xlsx(tmp_path / "a.xlsx")
    target = tmp_path / "out" / "custom.xlsx"
    out = edit_file(src, [{"op": "set_cell", "cell": "A1", "value": 2}], output=target)
    assert out == target
    assert target.is_file()
