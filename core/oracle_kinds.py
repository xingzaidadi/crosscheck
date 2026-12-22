"""跨编译入口共享的 oracle 词汇表与正则(单一事实来源)。

``core.case_compile`` / ``core.llm_compile`` / ``core.casegen`` 曾各自维护
kind→(operator, proof, strength) 表、HTTP 接口正则与引号抽取正则;任何一处
新增 kind 另一处就漂移。本模块只放"零业务"的通用词表,业务模式仍留在
workspace 侧(profile / config)。
"""
from __future__ import annotations

import re

# oracle kind → (operator, proof, strength)。与 core.case_compile._KIND_MAP 同义。
KIND_MAP: dict[str, tuple[str, str, str]] = {
    "visibility": ("exists", "ui", "L1"),
    "field_value_equals": ("equals", "ui", "L2"),
    "formula_equals": ("equals", "ui", "L2"),
    "count": ("equals", "ui", "L1"),
    "list_total": ("equals", "ui", "L1"),
    "page_size": ("equals", "ui", "L1"),
    "pagination_page": ("equals", "ui", "L1"),
    "selected_row_count": ("equals", "ui", "L1"),
    "text_contains": ("contains", "ui", "L2"),
    "text_matches": ("matches", "ui", "L2"),
    "url_contains": ("contains", "ui", "L2"),
    "readonly": ("equals", "ui", "L2"),
    "enabled": ("equals", "ui", "L2"),
    "status_groups": ("exists", "ui", "L1"),
    "filter_controls": ("exists", "ui", "L1"),
    "validation_message": ("contains", "ui", "L1"),
}

# 「GET /api/orders」形式的接口级断言(跨 case_compile / casegen 共用)。
HTTP_RE = re.compile(r"\b(GET|POST|PUT|DELETE|PATCH)\s+(/[^\s，。；]+)", re.I)

# 全角/直角/半角引号里的字面文本。
QUOTE_RE = re.compile(r"[「“\"《【]([^」”\"》】]{1,80})[」”\"》】]")


def quotes(text: str) -> list[str]:
    """取全角/直角引号里的字面文本(去首尾空白)。"""
    return [match.group(1).strip() for match in QUOTE_RE.finditer(str(text or ""))]


# 判定"严格可判绿"的算子集合(与 core.case_v2.STRICT_OPERATORS 的 ui 子集一致)。
JUDGEABLE_OPERATORS = {"equals", "not_equals", "matches", "gte", "lte", "in"}
