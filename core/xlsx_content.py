"""xlsx 内容断言：读取下载产物或显式文件，按表头/片段/行匹配/最小行数判定。

与 ``core/ui_exec.evaluate_oracle`` 的 ``xlsx_content`` kind 配套。缺少文件或
文件不可读时返回 ``ok=None``（证据不足），绝不当成通过，也不冒充产品失败。
"""
from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any

_CHECK_KEYS = ("headers", "contains", "row_match", "min_rows", "min_total_rows")


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value if value is not None else ""))
    return "".join(text.split())


def _resolve_path(oracle: dict[str, Any], artifacts: list[dict[str, Any]] | None) -> tuple[Path | None, str]:
    explicit = str(oracle.get("file") or "").strip()
    if explicit and explicit != "latest":
        path = Path(explicit)
        if not path.is_absolute():
            path = Path(str(oracle.get("workspace") or Path.cwd())) / path
        return (path, "explicit") if path.exists() else (None, "explicit")
    for item in reversed(artifacts or []):
        if item.get("key") == "asset_file" and item.get("path"):
            return Path(str(item["path"])), "artifact"
    for item in reversed(artifacts or []):
        if item.get("path"):
            return Path(str(item["path"])), "artifact"
    return None, ""


def _read_rows(path: Path, sheet: Any) -> tuple[str, list[list[str]]]:
    from openpyxl import load_workbook
    workbook = load_workbook(str(path), data_only=True, read_only=True)
    try:
        if isinstance(sheet, str) and sheet:
            worksheet = workbook[sheet]
        else:
            index = int(sheet or 0)
            worksheet = workbook.worksheets[index]
        rows = [[str(cell) if cell is not None else "" for cell in row]
                for row in worksheet.iter_rows(values_only=True)]
        return worksheet.title, rows
    finally:
        workbook.close()


def evaluate(oracle: dict[str, Any],
             artifacts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """返回 {"ok": True/False/None, "actual": {...}|None, "reason": str}。"""
    path, source = _resolve_path(oracle, artifacts)
    if path is None:
        return {"ok": None, "actual": None,
                "reason": ("找不到下载产物或显式文件" if source != "explicit"
                           else "指定的 xlsx 文件不存在")}
    try:
        title, rows = _read_rows(path, oracle.get("sheet"))
    except Exception as exc:  # noqa: BLE001  文件损坏/格式不符 → 证据不足
        return {"ok": None, "actual": {"file": str(path), "error": str(exc)[:200]},
                "reason": "无法读取 xlsx 内容"}
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    header = [_norm(cell) for cell in rows[0]] if rows else []
    body = rows[1:]
    checks: dict[str, bool] = {}
    details: dict[str, Any] = {}

    if oracle.get("headers"):
        wanted = [_norm(item) for item in oracle["headers"]]
        missing = [item for item in oracle["headers"]
                   if _norm(item) and _norm(item) not in header]
        checks["headers"] = not missing
        details["missing_headers"] = missing

    if oracle.get("contains"):
        flat = _norm("".join(cell for row in rows for cell in row))
        missing = [item for item in oracle["contains"] if _norm(item) not in flat]
        checks["contains"] = not missing
        details["missing_contains"] = missing

    if oracle.get("row_match"):
        expected = oracle["row_match"] if isinstance(oracle["row_match"], dict) else {}
        matched = False
        for row in body:
            ok = True
            for column, value in expected.items():
                index = header.index(_norm(column)) if _norm(column) in header else -1
                if index < 0 or index >= len(row) or _norm(row[index]) != _norm(value):
                    ok = False
                    break
            if ok:
                matched = True
                break
        checks["row_match"] = matched

    if oracle.get("min_rows") is not None:
        want = int(oracle["min_rows"])
        checks["min_rows"] = len(body) >= want
        details["data_rows"] = len(body)

    if oracle.get("min_total_rows") is not None:
        # 含表头的总行数:空列表导出通常仍有表头行,用它验证"文件不是空壳"。
        want = int(oracle["min_total_rows"])
        checks["min_total_rows"] = len(rows) >= want

    actual = {"file": str(path), "source": source, "sheet": title,
              "rows": len(rows), **details}
    if not any(key in oracle and oracle[key] is not None for key in _CHECK_KEYS):
        return {"ok": None, "actual": actual, "reason": "没有断言条件"}
    ok = all(checks.values())
    return {"ok": ok, "actual": actual,
            "reason": "" if ok else f"xlsx 内容不符：{checks}"}
