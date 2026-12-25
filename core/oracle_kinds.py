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
    # url_contains / validation_message 的评估本身是严格的(路径/查询参数精确比对、
    # 提示文案整节点相等),算子记 equals 才能进 STRICT_OPERATORS → 可门禁、可判绿。
    "url_contains": ("equals", "ui", "L2"),
    "readonly": ("equals", "ui", "L2"),
    "enabled": ("equals", "ui", "L2"),
    "status_groups": ("exists", "ui", "L1"),
    "filter_controls": ("exists", "ui", "L1"),
    "validation_message": ("equals", "ui", "L1"),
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

# ── 只读 API 判定(R1.3) ─────────────────────────────────────────────
# 只读 API 执行器只发"不改状态"的请求:GET/HEAD,以及查询类 POST(尾段在白名单)。
READ_ONLY_API_METHODS = {"GET", "HEAD"}
READ_ONLY_POST_SEGMENTS = {"page", "list", "query", "search", "detail",
                           "tree", "options", "count", "preview"}
_PATH_STOP = re.compile(r"[（(，,。；;：:→\s]")


def clean_api_path(path: str) -> str:
    """截掉路径后面的说明文字(括号/逗号/分号/箭头/空白),保留可请求的路径部分。"""
    text = str(path or "").strip()
    if not text:
        return ""
    return _PATH_STOP.split(text, 1)[0].rstrip(".,;:")


def api_path_segment(path: str) -> str:
    """路径尾段(去查询串/尾斜杠,小写),用于判定查询类 POST。"""
    base = str(path or "").split("?")[0].rstrip("/")
    return base.rsplit("/", 1)[-1].lower() if base else ""


def is_readonly_api(method: str, path: str) -> bool:
    verb = str(method or "").upper()
    if verb in READ_ONLY_API_METHODS:
        return True
    return verb == "POST" and api_path_segment(path) in READ_ONLY_POST_SEGMENTS


# ── 破坏性 API 判定(W2) ──────────────────────────────────────────────
# DELETE,或尾段是删除/作废/撤销类动作的写接口 → 需要额外的 --allow-destructive。
# 只读方法永不判为破坏性(即使路径里带 delete 字样)。
DESTRUCTIVE_API_SEGMENTS = {"delete", "remove", "destroy", "revoke", "cancel",
                            "invalidate", "disable", "deprecate", "discard"}


def is_destructive_api(method: str, path: str) -> bool:
    verb = str(method or "").upper()
    if not verb or verb in READ_ONLY_API_METHODS:
        return False
    if verb == "DELETE":
        return True
    return api_path_segment(path) in DESTRUCTIVE_API_SEGMENTS
