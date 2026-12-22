"""从散文预期里确定性提取导出文件断言。

导出类用例真正要验收的是**下载文件内容**(列头/列数/行数),不是"文件下来了"。
本模块只提取原文明确写出的预期:

- ``导出表头：A、B、C``      → ``columns_equals``
- ``导出 18 个字段``          → ``columns_count_equals``
- ``含初筛意见、状态履历``     → ``columns_contains``（片段双向包含）
- ``不得包含身份证号、手机号`` → ``columns_excludes``（敏感字段不得导出）
- ``行数=240``               → ``rows_equals``
- ``行数=查询结果数``         → ``rows_equals_page_total``（与页面"共 N 条"核对）
- ``表头在第 2 行``           → 所有文件断言的 ``row``

原文没写列名或数量时保持未解析,不猜值。``source`` 保留整行,便于上层把同一
行从 unresolved 中剔除。
"""
from __future__ import annotations

import re

# 只有出现文件/导出语境的预期才走本提取器,避免把页面字段描述误当文件列。
FILE_CONTEXT = re.compile(r"导出|下载|表头|列头|文件", re.I)
HEADER_ROW = re.compile(r"表头(?:位于|在)?\s*第\s*(\d+)\s*行")
EXPLICIT_LIST = re.compile(
    r"(?:导出|下载)(?:文件|结果)?(?:的)?\s*(?:表头|列头|字段|列)\s*"
    r"(?:为|是|等于|包含|含|包括|=|：|:)\s*([^。；;\n]+)")
COLUMN_COUNT = (
    re.compile(r"(?:字段|列)(?:数|数量)\s*(?:为|是|等于|=|：|:)\s*(\d+)"),
    re.compile(r"(\d+)\s*个(?:业务)?字段"),
    re.compile(r"(\d+)\s*列"),
)
ROW_COUNT = (
    re.compile(r"(?:数据)?行数\s*(?:为|是|等于|=|：|:)\s*(\d+)"),
    re.compile(r"(\d+)\s*(?:行|条)(?:数据|记录)"),
)
# "行数=查询结果数"这类预期不给数字,而是与页面"共 N 条"核对。
PAGE_TOTAL = (
    re.compile(r"(?:行数|条数)\s*(?:=|为|是|等于|应与|应等于|同)\s*"
               r"(?:页面|列表|查询|检索|筛选)?(?:结果|总数|总条数|数据总数|记录数|条数)"),
    re.compile(r"(?:行数|条数)\s*(?:与|和)\s*(?:页面|列表|查询|检索|筛选)?"
               r"(?:结果|总数)(?:条)?数?\s*(?:一致|相同|相等)"),
)
MENTIONED = re.compile(r"[（(]?\s*含\s*([^。；;）)\n]+)")
# 敏感字段不得导出:只认明确的排除措辞;裸"不含"排除"不含税/不含费"这类列名。
EXCLUDED = re.compile(
    r"(?:不包含|不得包含|不应包含|禁止包含|不得出现|不导出|不输出|不含字段"
    r"|不含(?!税|费|运费))\s*[：:、]?\s*([^。；;\n]+)")
FIELD_NAME = re.compile(r"^[一-鿿A-Za-z][一-鿿A-Za-z0-9_()（）\-]{1,19}$")
_GENERIC = {"字段", "列", "列名", "表头", "界面字段", "业务字段"}
# 这些说法是类别名,不是具体字段,不作排除断言。
_GENERIC_EXCLUDE = {"敏感信息", "敏感字段", "敏感数据", "隐私信息", "隐私数据", "个人信息"}


def _include_parts(chunk: str) -> list[str]:
    """按中英文分隔符拆字段名,过滤说明性碎片。"""
    parts: list[str] = []
    for part in re.split(r"[、，,;；/]+", chunk):
        part = part.strip().strip("‘’“”\"'「」『』《》【】")
        part = re.sub(r"^(?:界面|页面|列表)(?:的)?", "", part)
        if part and part not in _GENERIC and FIELD_NAME.match(part):
            parts.append(part)
    return list(dict.fromkeys(parts))


def _explicit_columns(text: str) -> list[str]:
    match = EXPLICIT_LIST.search(text)
    if not match:
        return []
    chunk = match.group(1)
    # "导出字段=界面18个字段（含A、B）"不是列清单:交给数量/包含规则。
    if re.search(r"个字段|个列", chunk):
        return []
    chunk = re.sub(r"[（(].*$", "", chunk)
    parts = _include_parts(chunk)
    return parts if len(parts) >= 3 else []


def _column_count(text: str) -> int | None:
    for pattern in COLUMN_COUNT:
        match = pattern.search(text)
        if match:
            # 正则是 (\d+),int() 不会失败。
            value = int(match.group(1))
            if value > 0:
                return value
    return None


def _mentioned_columns(text: str) -> list[str]:
    parts: list[str] = []
    for match in MENTIONED.finditer(text):
        parts.extend(_include_parts(match.group(1)))
    return list(dict.fromkeys(parts))


def _excluded_columns(text: str) -> list[str]:
    parts: list[str] = []
    for match in EXCLUDED.finditer(text):
        chunk = match.group(1)
        # "不得包含敏感字段：身份证号、手机号" 去掉"敏感字段："标签再拆字段名。
        chunk = re.sub(r"^[^：:、]*[：:]", "", chunk)
        for part in _include_parts(chunk):
            # "不包含任何敏感字段"里的量词不是字段名。
            part = re.sub(r"^(?:任何|所有|其他|额外|以上)", "", part)
            if part and part not in _GENERIC_EXCLUDE:
                parts.append(part)
    return list(dict.fromkeys(parts))


def _row_count(text: str) -> int | None:
    for pattern in ROW_COUNT:
        match = pattern.search(text)
        if match:
            return int(match.group(1))
    return None


def _expects_page_total(text: str) -> bool:
    return any(pattern.search(text) for pattern in PAGE_TOTAL)


def _oracle(source: str, check: str, expected, row: int | None,
            subject: str) -> dict:
    oracle = {"kind": "download_file", "check": check, "expected": expected,
              "value": subject, "source": source, "fields": []}
    if row:
        oracle["row"] = row
    return oracle


def file_oracles(text: str) -> list[dict]:
    """一行预期 → 可判定的下载文件断言(可能 0~3 条)。"""
    line = str(text or "").strip()
    if not line or not FILE_CONTEXT.search(line):
        return []
    row_match = HEADER_ROW.search(line)
    row = int(row_match.group(1)) if row_match else None
    oracles: list[dict] = []
    columns = _explicit_columns(line)
    if columns:
        oracles.append(_oracle(line, "columns_equals", columns, row, "导出文件表头"))
    else:
        count = _column_count(line)
        if count is not None:
            oracles.append(_oracle(line, "columns_count_equals", count, row,
                                   "导出文件列数"))
        # "不得包含 X"里的"含 X"不能反过来当成包含断言:先剔除排除短语。
        mentioned = _mentioned_columns(EXCLUDED.sub(" ", line))
        if mentioned:
            oracles.append(_oracle(line, "columns_contains", mentioned, row,
                                   "导出文件表头字段"))
    excluded = _excluded_columns(line)
    if excluded:
        oracles.append(_oracle(line, "columns_excludes", excluded, row,
                               "导出文件表头排除字段"))
    rows = _row_count(line)
    if rows is not None:
        oracles.append(_oracle(line, "rows_equals", rows, row, "导出文件数据行数"))
    elif _expects_page_total(line):
        oracles.append(_oracle(line, "rows_equals_page_total", None, row,
                               "导出文件数据行数(与查询结果数一致)"))
    return oracles


def unparsed_file_expectations(text: str, oracles: list[dict]) -> list[str]:
    """同一行里没被编成断言的文件预期(如"行数=查询结果数")。

    只有明确属于文件内容的措辞才检查,避免把"点击导出按钮"这类页面动作
    误报成未解析的文件断言。
    """
    line = str(text or "").strip()
    if not FILE_CONTEXT.search(line) or not re.search(r"字段|列|行数|表头|列头", line):
        return []
    checks = {str(item.get("check") or "") for item in oracles
              if str(item.get("kind") or "") == "download_file"}
    missing: list[str] = []
    if "行数" in line and not checks & {"rows_equals", "rows_equals_page_total"}:
        missing.append("行数")
    if re.search(r"字段|列", line) and not checks & {
            "columns_equals", "columns_count_equals", "columns_contains"}:
        missing.append("列")
    return missing
