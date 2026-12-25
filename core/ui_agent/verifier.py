"""Evidence-bound UI oracle evaluation."""
from __future__ import annotations

from typing import Any

from core.ui_test_intake import UiOracle
from core.ui_exec import evaluate_oracle as _evaluate_oracle


def enrich_oracles(oracles: list[dict], instruction: str) -> list[dict]:
    enriched = [dict(item) for item in oracles]
    lowered = instruction.lower()
    if any(term in lowered for term in ("只读", "不可编辑", "read only", "readonly")) \
            and not any(item.get("kind") == "readonly" for item in enriched):
        enriched.append(UiOracle("readonly", "page", True, "semantic readonly intent").to_dict())
    if any(term in lowered for term in ("正常", "可用", "健康", "成功打开", "能打开")) \
            and not any(item.get("kind") == "page_health" for item in enriched):
        enriched.append({
            "kind": "page_health", "value": "page", "expected": True,
            "source": "semantic page health intent", "fields": [],
        })
    return enriched


def _is_ui_oracle(item: dict) -> bool:
    """API/DB 断言由 layer_assertions 判定,不能交给页面求值器。"""
    proof = str(item.get("proof") or "ui")
    kind = str(item.get("kind") or "")
    return proof == "ui" and not kind.startswith(("api_", "db_"))


# 弱断言:只能说明"页面某处出现了这串字/这个控件",不能证明业务结果。
# 它们可以作证据,但默认不能单独把一条用例判绿——与 case_v2.STRICT_OPERATORS
# 的口径保持一致(contains/exists 不在严格算子内)。
# 注:url_contains / validation_message 的评估已严格化(路径段边界+查询参数严格比对、
# 提示文案整节点相等),编译算子为 equals,不再属于弱断言。
WEAK_UI_KINDS = {
    "visibility", "text_contains", "text_matches",
    "status_groups", "filter_controls",
}


def mark_gating(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按断言种类标 gating;显式 gating 保持作者/编译器的决定。

    v2 用例的编译器(case_execution.oracle_to_plan_oracle)已按 operator 严格
    算子给出显式 gating:equals/not_equals/matches/gte/lte/in 为 True,其余为
    False。运行时若再按 kind 静默降级,作者声明的严格断言会变成非门禁——
    验收门禁仍把它们计为 strict,用例却能在断言失败时判 PASS,形成假通过。
    因此这里只对没有显式 gating 的旧/自动 oracle 按 kind 保守降级。
    """
    for row in rows:
        if "gating" in row:
            continue
        if str(row.get("kind") or "") in WEAK_UI_KINDS:
            row["gating"] = False
        else:
            row["gating"] = True
    return rows


def _file_check(item: dict) -> str:
    shape = item.get("exec") if isinstance(item.get("exec"), dict) else {}
    return str(shape.get("check") or item.get("check") or item.get("operator") or "")


def _measure_page_total(page, items: list[dict]) -> dict[str, Any]:
    """为 ``rows_equals_page_total`` 量测页面"共 N 条";只有唯一值才可用。"""
    if not any(str(item.get("kind") or "") == "download_file"
               and _file_check(item) == "rows_equals_page_total" for item in items):
        return {}
    from core.ui_exec import _page_totals

    distinct = sorted(set(_page_totals(page)))
    if len(distinct) == 1:
        return {"page_total": distinct[0]}
    # 页面上出现多个不同的"共 N 条"时不猜,让断言判 INCONCLUSIVE。
    return {"page_totals": distinct} if distinct else {}


def verify(page, oracles: list[dict], instruction: str,
           files: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """求值 UI 断言。

    ``files`` 是本次运行的文件上下文(``last_download``/``last_edit``),
    供 ``download_file`` 断言读取下载产物;页面类断言不消费它。
    """
    from core.file_oracles import evaluate_file_oracle

    ui_oracles = [item for item in oracles if _is_ui_oracle(item)]
    enriched = enrich_oracles(ui_oracles, instruction)
    context = {**(files or {}), **_measure_page_total(page, enriched)}
    rows: list[dict[str, Any]] = []
    for item in enriched:
        if str(item.get("kind") or "") == "download_file":
            rows.append(evaluate_file_oracle(item, context))
        else:
            rows.append(_evaluate_oracle(page, item))
    return mark_gating(rows)
