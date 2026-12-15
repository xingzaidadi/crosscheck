"""下载文件内容断言（阶段 A2）。

下载动作只证明"文件下来了"；导出类用例真正要验收的是**文件内容**：
列头是否齐全、行数是否对、工作表是否存在、指定单元格是否等于预期。

本模块吃 ``ui_actions`` 下载产物（xlsx/xlsm/csv），按 oracle 的 ``check`` 判定：

- ``columns_equals``  表头（默认第 1 行）逐列相等；expected 为列表
- ``rows_equals``     数据行数（int，不含表头）或整表数据（列表的列表）
- ``sheet_exists``    工作表存在；expected 为名称或名称列表
- ``cell_equals``     单元格相等；oracle 给 ``cell``（如 ``A1``）与 ``sheet``

判定口径与跨层断言一致：有明确预期才判 PASS/FAIL；文件缺失、格式不支持
一律 FAIL 并给出原因，绝不静默通过。路径可用 ``${last_download}`` 模板，
未写 ``file`` 时默认取本次运行最近一次下载产物。
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

SUPPORTED_SUFFIXES = {".xlsx", ".xlsm", ".csv"}
CHECKS = {"columns_equals", "rows_equals", "sheet_exists", "cell_equals"}
# sheet_exists 只证明"工作表存在"，与 exists 同类，不能单独判绿；其余带明确预期值。
STRICT_CHECKS = CHECKS - {"sheet_exists"}


class FileOracleError(ValueError):
    """oracle 本身不完整（缺 cell/expected 等），属于配置问题。"""


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _cell_matches(actual: Any, expected: Any) -> bool:
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return float(actual) == float(expected)
        except (TypeError, ValueError):
            return _text(actual) == _text(expected)
    return _text(actual) == _text(expected)


def _column_index(ref: str) -> int:
    index = 0
    for char in ref.strip().upper():
        if not char.isalpha():
            raise FileOracleError(f"非法列号: {ref!r}")
        index = index * 26 + (ord(char) - ord("A") + 1)
    if index <= 0:
        raise FileOracleError(f"非法列号: {ref!r}")
    return index


def _cell_position(ref: str) -> tuple[int, int]:
    letters = "".join(char for char in str(ref) if char.isalpha())
    digits = "".join(char for char in str(ref) if char.isdigit())
    if not letters or not digits or int(digits) <= 0:
        raise FileOracleError(f"非法单元格: {ref!r}")
    return int(digits), _column_index(letters)


def _load_tables(path: Path) -> dict[str, list[list[Any]]]:
    """读取工作簿/CSV → {工作表名: 行列表}；csv 使用空串作表名。"""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        text = _read_csv_text(path)
        return {"": [list(row) for row in csv.reader(text.splitlines())]}
    from openpyxl import load_workbook

    workbook = load_workbook(path, data_only=True)
    try:
        return {name: [list(row) for row in workbook[name].iter_rows(values_only=True)]
                for name in workbook.sheetnames}
    finally:
        workbook.close()


def _read_csv_text(path: Path) -> str:
    last_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError as exc:
            last_error = exc
    raise FileOracleError(f"无法按 utf-8/gbk 解码 {path}: {last_error}") from last_error


def _resolve_file(oracle: dict, files: dict[str, str] | None) -> str:
    raw = str(oracle.get("file") or "").strip()
    context = files or {}
    if "{" in raw:
        for key in ("last_download", "last_edit"):
            raw = raw.replace("${" + key + "}", str(context.get(key) or ""))
    if not raw:
        raw = str(context.get("last_download") or "")
    return raw


def _shape(oracle: dict) -> dict:
    """兼容 v2 原始形状 {"kind","exec"} 与执行计划扁平形状。"""
    shape = dict(oracle.get("exec") or {})
    for key in ("check", "file", "sheet", "row", "cell", "value", "expected"):
        if oracle.get(key) is not None and shape.get(key) in (None, ""):
            shape[key] = oracle.get(key)
    if not shape.get("check"):
        # v2 oracle 允许直接用 operator 当 check 名。
        shape["check"] = str(oracle.get("operator") or "")
    return shape


def _base_row(oracle: dict, check: str) -> dict:
    return {
        "id": str(oracle.get("v2_id") or oracle.get("id") or ""),
        "kind": "download_file",
        "check": check,
        "proof": "ui",
        "source": str(oracle.get("source") or ""),
        "expected": oracle.get("expected"),
        "actual": None,
        "passed": False,
        "gating": check in STRICT_CHECKS,
        "message": "",
    }


def evaluate_file_oracle(oracle: dict, files: dict[str, str] | None = None) -> dict:
    shape = _shape(oracle)
    check = str(shape.get("check") or "")
    row = _base_row(oracle, check)
    if check not in CHECKS:
        return {**row, "message": f"不支持的 download_file check: {check or '<empty>'}"}
    path = Path(_resolve_file(oracle, files))
    if not str(path).strip() or not path.is_file():
        return {**row, "message": f"下载文件不存在: {path}"}
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        return {**row, "message": f"不支持的文件类型: {path.suffix}"}
    try:
        tables = _load_tables(path)
    except Exception as exc:  # noqa: BLE001  解析失败必须 FAIL,不能吞
        return {**row, "message": f"文件解析失败: {exc}"}
    expected = shape.get("expected", oracle.get("expected"))
    sheet_name = str(shape.get("sheet") or "")
    if sheet_name:
        if sheet_name not in tables:
            return {**row, "actual": sorted(tables), "message": f"工作表不存在: {sheet_name}"}
        table = tables[sheet_name]
    else:
        table = next(iter(tables.values()), [])

    if check == "columns_equals":
        if not isinstance(expected, list) or not expected:
            return {**row, "message": "columns_equals 需要 expected 列表"}
        header_row = int(shape.get("row") or 1)
        header = [_text(value) for value in (table[header_row - 1] if len(table) >= header_row else [])]
        row["actual"] = header
        wanted = [_text(value) for value in expected]
        if header == wanted:
            return {**row, "passed": True, "message": f"{len(wanted)} 列表头匹配"}
        return {**row, "message": f"表头不一致: 预期 {wanted} 实际 {header}"}

    if check == "rows_equals":
        if isinstance(expected, bool) or expected in (None, ""):
            return {**row, "message": "rows_equals 需要 expected（行数或数据行列表）"}
        header_row = int(shape.get("row") or 1)
        data = table[header_row:]
        data = [line for line in data if any(_text(value) for value in line)]
        if isinstance(expected, list):
            actual = [[_text(value) for value in line] for line in data]
            row["actual"] = actual
            wanted = [[_text(value) for value in line] for line in expected]
            if actual == wanted:
                return {**row, "passed": True, "message": f"{len(wanted)} 行数据匹配"}
            return {**row, "message": f"数据行不一致: 预期 {len(wanted)} 行, 实际 {len(actual)} 行"}
        try:
            wanted_count = int(expected)
        except (TypeError, ValueError):
            return {**row, "message": f"rows_equals 的 expected 不是行数: {expected!r}"}
        row["actual"] = len(data)
        if len(data) == wanted_count:
            return {**row, "passed": True, "message": f"数据行数 {wanted_count} 匹配"}
        return {**row, "message": f"数据行数不一致: 预期 {wanted_count}, 实际 {len(data)}"}

    if check == "sheet_exists":
        wanted = expected if isinstance(expected, list) else [expected]
        wanted = [_text(value) for value in wanted if _text(value)]
        if not wanted:
            return {**row, "message": "sheet_exists 需要 expected（工作表名）"}
        row["actual"] = sorted(tables)
        missing = [name for name in wanted if name not in tables]
        if not missing:
            return {**row, "passed": True, "message": f"{len(wanted)} 个工作表存在"}
        return {**row, "message": f"缺少工作表: {missing}"}

    # cell_equals
    cell = str(shape.get("cell") or "").strip()
    if not cell or expected in (None, ""):
        return {**row, "message": "cell_equals 需要 cell 与 expected"}
    try:
        line_index, column_index = _cell_position(cell)
    except FileOracleError as exc:
        return {**row, "message": str(exc)}
    actual = None
    if len(table) >= line_index and len(table[line_index - 1]) >= column_index:
        actual = table[line_index - 1][column_index - 1]
    row["actual"] = actual
    if _cell_matches(actual, expected):
        return {**row, "passed": True, "message": f"{cell} 等于预期值"}
    return {**row, "message": f"{cell} 不一致: 预期 {expected!r}, 实际 {actual!r}"}
