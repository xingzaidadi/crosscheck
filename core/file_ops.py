"""下载文件的本地编辑:把「下载 → 修改 → 回传」闭包变成确定性动作。

只处理可解析的表格文件(xlsx/xlsm 走 openpyxl,csv 走标准库)。不执行宏、
不做格式转换、不猜语义:每个操作都必须显式声明,失败直接抛错,绝不静默跳过。
"""
from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

SUPPORTED_SUFFIXES = {".xlsx", ".xlsm", ".csv"}
_CELL_REF = re.compile(r"^([A-Za-z]+)([0-9]+)$")


class FileEditError(ValueError):
    """编辑请求本身不合法(文件类型/操作/目标单元格)。"""


def edit_file(path: str | Path, ops: list[dict[str, Any]], *,
              output: str | Path | None = None) -> Path:
    """对下载的表格应用一组编辑操作,返回新文件路径(默认 ``<name>.edited.<ext>``)。

    支持的操作:
    - ``set_cell``: ``{"op": "set_cell", "cell": "B2", "value": ...}``
      或 ``{"op": "set_cell", "row": 2, "column": "B", "value": ...}``;
      可带 ``sheet``(名称或 0 起下标,默认第一张)。
    - ``append_row``: ``{"op": "append_row", "values": [...], "sheet": ...}``。
    - ``replace_text``: ``{"op": "replace_text", "old": "a", "new": "b"}`` 全表替换字符串。
    """
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(src)
    suffix = src.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise FileEditError(
            f"不支持的文件类型 {suffix or '(无扩展名)'};支持 {sorted(SUPPORTED_SUFFIXES)}")
    if not isinstance(ops, list) or not ops:
        raise FileEditError("ops 必须是非空操作列表")
    dst = (Path(output).expanduser().resolve() if output
           else src.with_name(f"{src.stem}.edited{src.suffix}"))
    dst.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".csv":
        _edit_csv(src, dst, ops)
    else:
        _edit_xlsx(src, dst, ops)
    return dst


def _cell_position(op: dict[str, Any]) -> tuple[int, int]:
    """返回 (row, column) 1 起坐标;同时接受 A1 引用与 row+column。"""
    ref = str(op.get("cell") or "").strip()
    if ref:
        match = _CELL_REF.match(ref)
        if not match:
            raise FileEditError(f"无法解析单元格引用 {ref!r}")
        return int(match.group(2)), _column_index(match.group(1))
    row = op.get("row")
    column = op.get("column")
    if row is None or column is None:
        raise FileEditError("set_cell 需要 cell 或 row+column")
    return int(row), _column_index(str(column))


def _column_index(column: str) -> int:
    text = str(column).strip().upper()
    if text.isdigit():
        return int(text)
    if not text.isalpha():
        raise FileEditError(f"无法解析列 {column!r}")
    index = 0
    for char in text:
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index


def _check_op(op: dict[str, Any]) -> str:
    if not isinstance(op, dict):
        raise FileEditError(f"操作必须是对象: {op!r}")
    name = str(op.get("op") or "").strip()
    if name not in {"set_cell", "append_row", "replace_text"}:
        raise FileEditError(f"未知操作 {name!r};支持 set_cell/append_row/replace_text")
    return name


def _xlsx_sheet(workbook, op: dict[str, Any]):
    selector = op.get("sheet", 0)
    if isinstance(selector, int):
        if selector < 0 or selector >= len(workbook.worksheets):
            raise FileEditError(f"工作表下标越界: {selector}")
        return workbook.worksheets[selector]
    name = str(selector)
    if name not in workbook.sheetnames:
        raise FileEditError(f"工作表不存在: {name!r}")
    return workbook[name]


def _edit_xlsx(src: Path, dst: Path, ops: list[dict[str, Any]]) -> None:
    from openpyxl import load_workbook

    workbook = load_workbook(src)
    try:
        for op in ops:
            name = _check_op(op)
            sheet = _xlsx_sheet(workbook, op)
            if name == "set_cell":
                row, column = _cell_position(op)
                sheet.cell(row=row, column=column, value=op.get("value"))
            elif name == "append_row":
                values = op.get("values")
                if not isinstance(values, list):
                    raise FileEditError("append_row 需要 values 列表")
                sheet.append(list(values))
            else:
                old = str(op.get("old") or "")
                new = str(op.get("new") or "")
                if not old:
                    raise FileEditError("replace_text 需要非空 old")
                for row in sheet.iter_rows():
                    for cell in row:
                        if isinstance(cell.value, str) and old in cell.value:
                            cell.value = cell.value.replace(old, new)
        workbook.save(dst)
    finally:
        workbook.close()


def _read_csv(src: Path) -> list[list[str]]:
    last_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "gbk"):
        try:
            with src.open("r", encoding=encoding, newline="") as handle:
                return [list(row) for row in csv.reader(handle)]
        except UnicodeDecodeError as exc:
            last_error = exc
    raise FileEditError(f"无法按 utf-8/gbk 解码 {src}: {last_error}") from last_error


def _edit_csv(src: Path, dst: Path, ops: list[dict[str, Any]]) -> None:
    rows = _read_csv(src)
    for op in ops:
        name = _check_op(op)
        if name == "set_cell":
            row, column = _cell_position(op)
            while len(rows) < row:
                rows.append([])
            line = rows[row - 1]
            while len(line) < column:
                line.append("")
            line[column - 1] = "" if op.get("value") is None else str(op.get("value"))
        elif name == "append_row":
            values = op.get("values")
            if not isinstance(values, list):
                raise FileEditError("append_row 需要 values 列表")
            rows.append(["" if value is None else str(value) for value in values])
        else:
            old = str(op.get("old") or "")
            new = str(op.get("new") or "")
            if not old:
                raise FileEditError("replace_text 需要非空 old")
            rows = [[cell.replace(old, new) if isinstance(cell, str) else cell
                     for cell in line] for line in rows]
    with dst.open("w", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle).writerows(rows)
