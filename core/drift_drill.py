"""Phase 3 三.1:20 种元素变更演练 —— 用 dom_snapshot + drift_detector 量化验收三.1。

验收线(方案 v1.6 §3.11):
  * 模拟 20 种元素变更 → 自动适配成功率 ≥ 80%;
  * 错误 PASS 0(受影响资产被漏标 = 静默把失效绑定当正常);
  * 受影响资产清单召回 ≥ 90%。

演练在一个纯合成页面上做 20 次独立变更(每次只改基线的一处),变更类型覆盖
``selector_changed`` / ``text_changed`` / ``structure_moved`` / ``style_changed`` /
``removed`` / ``added`` / ``route_changed``。每次变更:
  * 能自动修复的(主选择器改名、文案变化)→ 必须产出 ``status="draft"`` 的
    ``selector_replace`` / ``text_replace`` 候选,且 ``from``/``to`` 精确吻合,
    仍需人工审批才激活;
  * 不能自动修复的(元素被删、结构位移、样式类变化、路由变化、备用选择器失效)
    → 必须把受影响资产标出来交给人/复认证,不出现"变了但没报"。

本模块不认识任何业务词;页面事实全部是合成数据。
"""
from __future__ import annotations

from typing import Any

from core import dom_snapshot as ds
from core import drift_detector as dd

SCHEMA_VERSION = 1
BASE_URL = "/orders/list"
PAGE_NAME = "list"
THRESHOLDS = {"adapt_rate": 0.8, "false_pass": 0, "recall": 0.9}

CREATE, SAVE, CANCEL, NAME, CODE, AMOUNT, STATUS, REMARK = 0, 1, 2, 3, 4, 5, 6, 7
SEARCH, RESET, EXPORT, DETAIL, EDIT, DELETE, TOTAL, TITLE = 8, 9, 10, 11, 12, 13, 14, 15
TAB_ALL, CELL_STATUS, PAGE_SIZE, REFRESH, DATE_FROM, CLOSE = 16, 17, 18, 19, 20, 21


def _el(tag: str, *, attrs: dict[str, str] | None = None, text: str = "",
        path: str = "", label: str = "") -> dict[str, Any]:
    return {"tag": tag, "attrs": dict(attrs or {}), "text": text, "path": path,
            "rect": {"x": 0, "y": 0, "width": 24, "height": 24}, "role": "",
            "label": label, "visible": True}


BASE_ELEMENTS: list[dict[str, Any]] = [
    _el("button", attrs={"data-testid": "create", "class": "btn primary"}, text="新建",
        path="div.toolbar>button"),
    _el("button", attrs={"id": "save"}, text="保存", path="div.toolbar>button:nth-of-type(2)"),
    _el("button", attrs={"id": "cancel"}, text="取消", path="div.toolbar>button:nth-of-type(3)"),
    _el("input", attrs={"id": "name", "name": "name"}, path="form>div>input", label="名称"),
    _el("input", attrs={"id": "code", "name": "code"}, path="form>div>input:nth-of-type(2)",
        label="编码"),
    _el("input", attrs={"id": "amount", "name": "amount"},
        path="form>div>input:nth-of-type(3)", label="金额"),
    _el("select", attrs={"id": "status", "name": "status"}, path="form>div>select", label="状态"),
    _el("textarea", attrs={"id": "remark", "name": "remark"}, path="form>textarea", label="备注"),
    _el("button", attrs={"data-testid": "search"}, text="查询",
        path="div.toolbar>button:nth-of-type(4)"),
    _el("button", attrs={"data-testid": "reset"}, text="重置",
        path="div.toolbar>button:nth-of-type(5)"),
    _el("button", attrs={"data-testid": "export"}, text="导出",
        path="div.toolbar>button:nth-of-type(6)"),
    _el("a", attrs={"data-testid": "detail"}, text="详情", path="table>tbody>tr>td>a"),
    _el("a", attrs={"id": "edit-link"}, text="编辑", path="table>tbody>tr>td>a:nth-of-type(2)"),
    _el("button", attrs={"id": "delete"}, text="删除", path="table>tbody>tr>td>button"),
    _el("span", attrs={"class": "total"}, text="共 10 条", path="div.summary>span"),
    _el("span", attrs={"class": "page-title"}, text="列表", path="div.header>span"),
    _el("div", attrs={"data-testid": "tab-all", "role": "tab"}, text="全部", path="div.tabs>div"),
    _el("td", attrs={"class": "cell-status"}, text="待处理", path="table>tbody>tr>td.cell-status"),
    _el("input", attrs={"id": "page-size", "name": "pageSize"}, path="div.pager>input",
        label="每页条数"),
    _el("button", attrs={"aria-label": "刷新列表"}, text="刷新",
        path="div.toolbar>button:nth-of-type(7)"),
    _el("input", attrs={"id": "date-from", "name": "dateFrom"},
        path="form>div>input:nth-of-type(4)", label="开始日期"),
    _el("button", attrs={"data-testid": "close-dialog"}, text="关闭", path="div.dialog>div>button"),
]

BASE_ASSETS: list[dict[str, Any]] = [
    {"asset_id": "fixture:create", "selectors": ['[data-testid="create"]'], "texts": ["新建"],
     "routes": [BASE_URL]},
    {"asset_id": "fixture:save", "selectors": ["#save"]},
    {"asset_id": "fixture:cancel", "selectors": ["#cancel"]},
    {"asset_id": "fixture:name", "selectors": ["#name"]},
    {"asset_id": "fixture:code", "selectors": ['[name="code"]']},
    {"asset_id": "fixture:amount", "selectors": ["#amount"]},
    {"asset_id": "fixture:status", "selectors": ["#status"]},
    {"asset_id": "fixture:remark", "selectors": ["#remark"]},
    {"asset_id": "fixture:remark-path", "selectors": ["form>textarea"]},
    {"asset_id": "fixture:search", "selectors": ['[data-testid="search"]']},
    {"asset_id": "fixture:reset", "selectors": ['[data-testid="reset"]'], "texts": ["重置"]},
    {"asset_id": "fixture:export", "selectors": ['[data-testid="export"]']},
    {"asset_id": "fixture:detail", "selectors": ['[data-testid="detail"]']},
    {"asset_id": "fixture:edit", "selectors": ["#edit-link"]},
    {"asset_id": "fixture:delete", "selectors": ["#delete"]},
    {"asset_id": "oracle:total", "texts": ["共 10 条"], "routes": [BASE_URL]},
    {"asset_id": "oracle:title", "texts": ["列表"]},
    {"asset_id": "fixture:tab-all", "selectors": ['[data-testid="tab-all"]']},
    {"asset_id": "oracle:status", "selectors": [".cell-status"], "texts": ["待处理"]},
    {"asset_id": "fixture:page-size", "selectors": ["#page-size"]},
    {"asset_id": "fixture:page-size-path", "selectors": ["div.pager>input"]},
    {"asset_id": "fixture:refresh", "selectors": ['[aria-label="刷新列表"]']},
    {"asset_id": "fixture:date-from", "selectors": ["#date-from"]},
    {"asset_id": "fixture:close", "selectors": ['[data-testid="close-dialog"]']},
    {"asset_id": "fixture:primary", "selectors": [".primary"]},
]


def _snapshot(elements: list[dict[str, Any]], *, url: str = BASE_URL,
              version: str = "drill") -> dict[str, Any]:
    return ds.build_dom_snapshot(elements, page=PAGE_NAME, url=url, version=version,
                                 source="drift_drill")


def base_snapshot() -> dict[str, Any]:
    return _snapshot(BASE_ELEMENTS, version="baseline")


def _mutate(index: int, **overrides: Any) -> list[dict[str, Any]]:
    items = [dict(element) for element in BASE_ELEMENTS]
    items[index] = {**BASE_ELEMENTS[index], **overrides}
    return items


def _primary(element: dict[str, Any]) -> str:
    candidates = ds.selector_candidates(element)
    return str(candidates[0]["selector"]) if candidates else ""


def _text_repair(asset: str, old: str, new: str) -> dict[str, str]:
    return {"asset": asset, "change": "text_replace", "from": old, "to": new}


def _selector_repair(index: int, asset: str, mutated: dict[str, Any]) -> dict[str, str]:
    return {"asset": asset, "change": "selector_replace",
            "from": _primary(BASE_ELEMENTS[index]), "to": _primary(mutated)}


def drill_mutations() -> list[dict[str, Any]]:
    """20 种独立变更:每条给出期望受影响资产、期望变更类型、能自动修复时的期望修复候选。"""
    specs: list[dict[str, Any]] = []

    def add(name: str, elements: list[dict[str, Any]], *, expected_type: str,
            expected_impacted: list[str], expected_repair: dict[str, str] | None = None,
            url: str = BASE_URL) -> None:
        specs.append({"name": name, "current": _snapshot(elements, url=url),
                      "expected_type": expected_type,
                      "expected_impacted": list(expected_impacted),
                      "expected_repair": expected_repair})

    # 1. data-testid 改名 → selector_replace
    m = _mutate(CREATE, attrs={"data-testid": "create-v2", "class": "btn primary"})
    add("testid_renamed", m, expected_type="selector_changed", expected_impacted=["fixture:create"],
        expected_repair=_selector_repair(CREATE, "fixture:create", m[CREATE]))
    # 2. id 换成 data-testid → selector_replace
    m = _mutate(SAVE, attrs={"data-testid": "save-btn"})
    add("id_replaced_by_testid", m, expected_type="selector_changed",
        expected_impacted=["fixture:save"],
        expected_repair=_selector_repair(SAVE, "fixture:save", m[SAVE]))
    # 3. id 换成 data-testid(取消按钮) → selector_replace
    m = _mutate(CANCEL, attrs={"data-testid": "cancel-btn"})
    add("cancel_id_replaced_by_testid", m, expected_type="selector_changed",
        expected_impacted=["fixture:cancel"],
        expected_repair=_selector_repair(CANCEL, "fixture:cancel", m[CANCEL]))
    # 4. name 属性改名(备用候选失效,主选择器 #code 仍在)→ 只标影响,无自动修复
    m = _mutate(CODE, attrs={"id": "code", "name": "code-v2"})
    add("name_attr_renamed", m, expected_type="selector_changed", expected_impacted=["fixture:code"])
    # 5. 按钮文案变化 → text_replace
    m = _mutate(CREATE, text="新增")
    add("create_text_changed", m, expected_type="text_changed",
        expected_impacted=["fixture:create"],
        expected_repair=_text_repair("fixture:create", "新建", "新增"))
    # 6. 重置按钮文案变化 → text_replace
    m = _mutate(RESET, text="清空")
    add("reset_text_changed", m, expected_type="text_changed",
        expected_impacted=["fixture:reset"],
        expected_repair=_text_repair("fixture:reset", "重置", "清空"))
    # 7. 删除按钮被删 → removed,无自动修复
    m = [dict(element) for index, element in enumerate(BASE_ELEMENTS) if index != DELETE]
    add("delete_button_removed", m, expected_type="removed", expected_impacted=["fixture:delete"])
    # 8. 导出按钮被删 → removed
    m = [dict(element) for index, element in enumerate(BASE_ELEMENTS) if index != EXPORT]
    add("export_button_removed", m, expected_type="removed", expected_impacted=["fixture:export"])
    # 9. 新增按钮 → added,不影响任何存量资产
    m = [dict(element) for element in BASE_ELEMENTS]
    m.append(_el("button", attrs={"data-testid": "batch"}, text="批量操作",
                 path="div.toolbar>button:nth-of-type(8)"))
    add("batch_button_added", m, expected_type="added", expected_impacted=[])
    # 10. 备注输入框被挪进弹窗 → structure_moved(路径类选择器失效)
    m = _mutate(REMARK, path="div.dialog>form>textarea")
    add("remark_structure_moved", m, expected_type="structure_moved",
        expected_impacted=["fixture:remark-path"])
    # 11. 状态列 class 变化 → style_changed(class 依赖选择器受影响)
    m = _mutate(CELL_STATUS, attrs={"class": "cell-status cell-status-v2"})
    add("cell_status_style_changed", m, expected_type="style_changed",
        expected_impacted=["oracle:status"])
    # 12. 主按钮 class 变化 → style_changed
    m = _mutate(CREATE, attrs={"data-testid": "create", "class": "btn primary-v2"})
    add("create_style_changed", m, expected_type="style_changed",
        expected_impacted=["fixture:primary"])
    # 13. 路由变化 → route_changed,声明了路由的资产受影响
    add("route_changed", [dict(element) for element in BASE_ELEMENTS],
        expected_type="route_changed", expected_impacted=["fixture:create", "oracle:total"],
        url="/orders/manage")
    # 14. aria-label 改名 → selector_replace
    m = _mutate(REFRESH, attrs={"aria-label": "刷新数据"})
    add("aria_label_renamed", m, expected_type="selector_changed",
        expected_impacted=["fixture:refresh"],
        expected_repair=_selector_repair(REFRESH, "fixture:refresh", m[REFRESH]))
    # 15. data-testid 被去掉,退化到 role 选择器 → selector_replace 到 role 候选
    m = _mutate(TAB_ALL, attrs={"role": "tab"})
    add("testid_removed_role_fallback", m, expected_type="selector_changed",
        expected_impacted=["fixture:tab-all"],
        expected_repair=_selector_repair(TAB_ALL, "fixture:tab-all", m[TAB_ALL]))
    # 16. 页面标题文案变化 → text_replace
    m = _mutate(TITLE, text="列表页")
    add("title_text_changed", m, expected_type="text_changed",
        expected_impacted=["oracle:title"],
        expected_repair=_text_repair("oracle:title", "列表", "列表页"))
    # 17. 状态列文案变化 → text_replace
    m = _mutate(CELL_STATUS, text="已处理")
    add("cell_status_text_changed", m, expected_type="text_changed",
        expected_impacted=["oracle:status"],
        expected_repair=_text_repair("oracle:status", "待处理", "已处理"))
    # 18. 每页条数输入框被挪到 footer → structure_moved
    m = _mutate(PAGE_SIZE, path="footer>input")
    add("page_size_structure_moved", m, expected_type="structure_moved",
        expected_impacted=["fixture:page-size-path"])
    # 19. 弹窗关闭按钮被删 → removed
    m = [dict(element) for index, element in enumerate(BASE_ELEMENTS) if index != CLOSE]
    add("close_button_removed", m, expected_type="removed", expected_impacted=["fixture:close"])
    # 20. 日期输入框 id 换成 data-testid → selector_replace
    m = _mutate(DATE_FROM, attrs={"name": "dateFrom", "data-testid": "date-from"})
    add("date_from_id_to_testid", m, expected_type="selector_changed",
        expected_impacted=["fixture:date-from"],
        expected_repair=_selector_repair(DATE_FROM, "fixture:date-from", m[DATE_FROM]))
    return specs


def _repair_ok(report: dict[str, Any], expected_repair: dict[str, Any] | None) -> bool:
    if not expected_repair:
        return True
    for candidate in report.get("repair_candidates") or []:
        if not isinstance(candidate, dict):
            continue
        if (str(candidate.get("asset") or "") == str(expected_repair.get("asset") or "")
                and str(candidate.get("change") or "") == str(expected_repair.get("change") or "")
                and str(candidate.get("from") or "") == str(expected_repair.get("from") or "")
                and str(candidate.get("to") or "") == str(expected_repair.get("to") or "")
                and str(candidate.get("status") or "") == "draft"
                and float(candidate.get("confidence") or 0.0) > 0.0):
            return True
    return False


def score_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """单次变更打分:是否漏标(错误 PASS)、修复候选是否吻合、是否算自动适配。"""
    report = entry.get("report") if isinstance(entry.get("report"), dict) else {}
    impacted = {str(item) for item in report.get("impacted_assets") or [] if str(item)}
    expected = [str(item) for item in entry.get("expected_impacted") or [] if str(item)]
    missed = [asset for asset in expected if asset not in impacted]
    change_types = sorted({str(change.get("type")) for change in report.get("changes") or []
                           if isinstance(change, dict) and change.get("type")})
    expected_type = str(entry.get("expected_type") or "")
    expect_change = bool(entry.get("expect_change", True))
    if not expect_change:
        type_ok = not change_types
    elif expected_type:
        type_ok = expected_type in change_types
    else:
        type_ok = bool(change_types)
    repaired = _repair_ok(report, entry.get("expected_repair"))
    false_pass = bool(missed) or (expect_change and not type_ok)
    adapted = (not missed) and type_ok and repaired
    return {
        "name": str(entry.get("name") or ""),
        "expected_impacted": expected,
        "impacted": sorted(impacted),
        "missed": missed,
        "false_pass": bool(false_pass),
        "repair_ok": repaired,
        "type_ok": type_ok,
        "change_types": change_types,
        "adapted": bool(adapted),
    }


def evaluate_drift_drill(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """把每次变更的 {name, expected_*, report} 汇总成演练报告(适配率/错误 PASS/召回)。"""
    rows = [score_entry(entry) for entry in entries if isinstance(entry, dict)]
    total = len(rows)
    adapted = sum(1 for row in rows if row["adapted"])
    expected_pairs = sum(len(row["expected_impacted"]) for row in rows)
    recalled_pairs = sum(len(row["expected_impacted"]) - len(row["missed"]) for row in rows)
    false_pass = sum(1 for row in rows if row["false_pass"])
    adapt_rate = round(adapted / total, 4) if total else 0.0
    recall = round(recalled_pairs / expected_pairs, 4) if expected_pairs else 1.0
    passed = (total > 0 and adapt_rate >= THRESHOLDS["adapt_rate"]
              and false_pass <= THRESHOLDS["false_pass"]
              and recall >= THRESHOLDS["recall"])
    return {
        "schema_version": SCHEMA_VERSION,
        "mutations": rows,
        "summary": {
            "total": total,
            "adapted": adapted,
            "adapt_rate": adapt_rate,
            "expected_impact_pairs": expected_pairs,
            "recalled_impact_pairs": recalled_pairs,
            "recall": recall,
            "false_pass": false_pass,
            "thresholds": dict(THRESHOLDS),
            "passed": passed,
        },
    }


def run_drift_drill() -> dict[str, Any]:
    """跑完 20 种模拟变更并汇总。"""
    baseline = base_snapshot()
    assets = [dict(asset) for asset in BASE_ASSETS]
    entries: list[dict[str, Any]] = []
    for spec in drill_mutations():
        report = dd.detect_drift(baseline, spec["current"], assets=assets, system="drift_drill")
        entries.append({**spec, "report": report})
    return evaluate_drift_drill(entries)


def render_drill(report: dict[str, Any]) -> str:
    """人可读的演练报告。"""
    if not isinstance(report, dict):
        raise ValueError("report 必须是演练报告对象")
    summary = report.get("summary") or {}
    lines = [
        "元素变更演练(20 种模拟变更)",
        f"适配成功率 {float(summary.get('adapt_rate') or 0.0):.1%} "
        f"({summary.get('adapted', 0)}/{summary.get('total', 0)}) 阈值 ≥{THRESHOLDS['adapt_rate']:.0%}",
        f"错误 PASS {summary.get('false_pass', 0)} 阈值 {THRESHOLDS['false_pass']}",
        f"受影响资产召回 {float(summary.get('recall') or 0.0):.1%} "
        f"({summary.get('recalled_impact_pairs', 0)}/{summary.get('expected_impact_pairs', 0)}) "
        f"阈值 ≥{THRESHOLDS['recall']:.0%}",
        f"结论: {'通过' if summary.get('passed') else '未通过'}",
        "逐项:",
    ]
    for row in report.get("mutations") or []:
        flag = "OK" if row.get("adapted") and not row.get("false_pass") else "NG"
        lines.append(
            f"  - [{flag}] {row.get('name')}: 期望受影响 {row.get('expected_impacted')}; "
            f"实际 {row.get('impacted')}; 类型 {','.join(row.get('change_types') or []) or '无'}"
            + (f"; 漏报 {row.get('missed')}" if row.get("missed") else "")
            + ("" if row.get("repair_ok", True) else "; 修复候选缺失/不符合")
        )
    return "\n".join(lines) + "\n"
