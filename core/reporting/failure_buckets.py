"""失败四分类：把逐例失败归到 数据 / 环境 / 产品 / 工具，供报告与趋势统计。

为什么单独一层：执行层只保留原始状态与错误文本（status/reason/execution.error），
四分类是可复算的“解释层”。同一份 summary.json 用不同规则重算只影响报告，
不会回写或翻转执行结论；旧运行缺字段时也能在渲染侧补算。
"""
from __future__ import annotations

BUCKET_ORDER = ("data", "env", "product", "tool")
BUCKET_LABELS = {
    "data": "数据问题",
    "env": "环境问题",
    "product": "产品问题",
    "tool": "工具问题",
}

# 旧运行里已有的规范分类（core.failure_class.FailureClass）→ 四分类。
_CANONICAL_BUCKETS = {
    "PREREQUISITE_FAILED": "data",
    "ASSET_MISSING": "data",
    "ENV_ERROR": "env",
    "AUTH_FAILED": "env",
    "TIMEOUT": "env",
    "TARGET_FAIL": "product",
    "SPEC_ERROR": "tool",
    "PLAN_ERROR": "tool",
    "SAFETY_BLOCKED": "tool",
    "CAPABILITY_DRIFT": "tool",
    "CLEANUP_FAILED": "tool",
    "UNKNOWN": "tool",
}

_DATA_MARKERS = (
    "缺少数据准备", "缺少 fixture", "缺少fixture", "fixture 不存在",
    "fixture不存在", "测试数据不存在", "数据不存在",
)
# 弱信号：setup 失败通常意味着造数失败，但若同时带认证/网络错误，应归环境。
_DATA_WEAK_MARKERS = ("setup 失败", "setup失败")
_ENV_MARKERS = (
    "auth_required", "需要登录", "登录失败", "登录已失效", "登录态", "重新登录",
    "login", "auth failed", "session", "证书", "ssl", "certificate",
    "网络", "network", "net::err", "err_connection", "err_name_not_resolved",
    "err_internet_disconnected", "econnrefused", "econnreset",
    "connection refused", "connection reset", "连接被拒绝", "连接失败", "连接超时",
    "bad gateway", "service unavailable", "gateway timeout", "dns",
)
_TOOL_MARKERS = (
    "unable to locate", "locator", "定位失败", "找不到目标", "找不到控件",
    "找不到可点击", "未知动作", "unsupported action", "unknown action",
    "not implemented", "notimplemented", "traceback", "exhausted",
    "no such method", "attributeerror", "keyerror", "typeerror", "indexerror",
    "internal error", "工具异常", "框架异常",
)
_TIMEOUT_MARKERS = ("timeout", "timed out", "超时")


def bucket_from_canonical(value: str | None) -> str | None:
    """规范分类 → 四分类；未知/空返回 None（不瞎归类）。"""
    return _CANONICAL_BUCKETS.get(str(value or "").strip().upper())


def _row_text(row: dict) -> str:
    execution = row.get("execution") or {}
    parts = [row.get("reason"), row.get("note"), row.get("error"),
             execution.get("error"), execution.get("message")]
    return " ".join(str(part or "") for part in parts).lower()


def classify_row(row: dict, *, trust_hint: bool = True) -> str | None:
    """单条用例行 → data/env/product/tool；PASSED 或无法归因的通过项返回 None。

    优先级：显式四分类 > 数据缺失 > 认证/网络 > 造数弱信号 > 工具/定位 >
    环境状态 > 超时 > 产品。先判数据缺失是因为 DATA_MISSING 行常带其它错误文本；
    认证/网络优先于"setup 失败"弱信号，避免登录失效被误算成造数问题。
    """
    status = str(row.get("status") or "").strip().upper()
    verdict = str(row.get("verdict") or "").strip().upper()
    # 旧 summary 只有 verdict(lowercase 值),没有 status；通过/跳过都不是失败。
    if status == "PASSED" or verdict in {"PASS", "PASSED", "SKIP", "SKIPPED"}:
        return None

    hint = str(row.get("failure_class") or "").strip().lower()
    if trust_hint and hint in BUCKET_ORDER:
        return hint

    if status == "DATA_MISSING" or row.get("data_missing"):
        return "data"
    text = _row_text(row)
    if any(marker in text for marker in _DATA_MARKERS):
        return "data"
    if status == "AUTH_REQUIRED":
        return "env"
    if any(marker in text for marker in _ENV_MARKERS):
        return "env"
    if any(marker in text for marker in _DATA_WEAK_MARKERS):
        return "data"
    if any(marker in text for marker in _TOOL_MARKERS):
        return "tool"
    if status == "ENV_ERROR":
        return "env"
    if any(marker in text for marker in _TIMEOUT_MARKERS):
        return "env"
    if status == "FAILED" or verdict == "FAIL":
        return "product"
    return "tool"


def annotate_failure_classes(rows: list[dict]) -> dict[str, int]:
    """就地写入 failure_class/label，并返回四分类计数（PASSED 不计入）。

    聚合时总是按原始证据重算，避免旧版硬编码的 failure_class 污染新结论。
    """
    counts = {bucket: 0 for bucket in BUCKET_ORDER}
    for row in rows:
        bucket = classify_row(row, trust_hint=False)
        if not bucket:
            row.pop("failure_class", None)
            row.pop("failure_class_label", None)
            continue
        row["failure_class"] = bucket
        row["failure_class_label"] = BUCKET_LABELS[bucket]
        counts[bucket] += 1
    return counts
