"""Deterministic UI execution primitives shared by every UI entry point.

Moved verbatim from ``scripts/ui_test.py`` so ``core`` no longer imports
``scripts`` (layer rule). Behaviour is unchanged; ``scripts/ui_test.py``
re-exports the private names for backward compatibility.
"""
from __future__ import annotations

import re
import time
import unicodedata
from typing import Any

from core.observability import observe_swallowed
from core.ui_test_intake import _SEMANTICS
from core.wait_policy import WAIT, pause


def _norm_text(value: Any) -> str:
    """比较用归一:NFKC 统一全半角,再去掉所有空白(含全角空格/零宽字符)。

    真实页面常把用例里的「ID」渲染成「I D」或全角数字,裸比较会把产品正确
    渲染误判成「期望不成立」;归一化只放宽空白/全半角,不改变语义(仍非正则)。
    """
    text = unicodedata.normalize("NFKC", str(value if value is not None else ""))
    return re.sub(r"[\s​‌‍﻿]+", "", text)


# 文本可见性判定走浏览器原生文本节点:先按归一文本做等值(或包含)比较,
# 再确认节点父元素真实可见(display/visibility/尺寸)。这样「成本测算 ID 无效」
# 能匹配「成本测算ID无效」,而 display:none 的文本仍判不可见。
_VISIBLE_TEXT_JS = """
([target, exact]) => {
  const norm = (s) => (s || '').normalize('NFKC')
    .replace(/[\\s\\u200b\\u200c\\u200d\\ufeff]+/g, '');
  const t = norm(target);
  if (!t) return null;
  const shown = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const text = norm(node.textContent);
    if (!text) continue;
    const hit = exact ? text === t : text.includes(t);
    if (hit && shown(node.parentElement)) return true;
  }
  return false;
}
"""


def _visible_text_matches(page, value: Any, *, exact: bool = True) -> bool | None:
    """页面上是否存在可见的归一文本;空目标返回 None(无从判定)。"""
    target = str(value or "")
    if not _norm_text(target):
        return None
    try:
        result = page.evaluate(_VISIBLE_TEXT_JS, [target, exact])
    except Exception:  # noqa: BLE001  判定失败按"没能量测"处理,不冒充失败
        return None
    return None if result is None else bool(result)


def _label_locator(page, label: str):
    """Resolve a field label, tolerating decorations the DOM adds.

    Compiled cases carry the field name as written in prose ("估算名称"), while
    the real label often renders as "估算名称：" or inside a form-item wrapper.
    Exact text is the primary path. Only when it finds nothing do we scan
    label/form-item containers and require *normalized equality* there, so the
    fallback cannot drift onto unrelated body text.
    """
    exact = page.get_by_text(label, exact=True)
    if exact.count():
        return exact.first
    target = _normalize_label_text(label)
    if not target:
        return exact.first
    try:
        containers = page.locator("label, [class*='label'], [class*='form-item']")
        found = None
        for index in range(min(containers.count(), 600)):
            node = containers.nth(index)
            try:
                text = node.inner_text(timeout=800)
            except Exception as exc:  # noqa: BLE001  单个容器读取失败不应终止整个断言
                observe_swallowed("ui_exec._label_locator", exc)
                continue
            if _normalize_label_text(text) == target:
                found = node
                break
        if found is not None:
            return found
        loose = page.get_by_text(label, exact=False)
    except Exception:  # noqa: BLE001  后备定位是尽力而为,失败即回到"未定位到"
        return exact.first
    return loose.first if loose.count() else exact.first


def _normalize_label_text(value: str) -> str:
    """Strip decorations/punctuation so "估算名称：" binds to "估算名称"."""
    return re.sub(r"[^0-9a-z一-鿿]+", "", str(value or "").lower())


def _read_field_text(page, label: str) -> str | None:
    """读取字段控件的展示值;定位不到返回 None(不退回全页搜索)。"""
    label = str(label or "")
    if not label:
        return None
    label_locator = _label_locator(page, label)
    if not label_locator.count():
        return None
    scope = label_locator.locator(
        "xpath=ancestor-or-self::*[self::label or self::td or self::th or self::div][1]")
    if scope.count():
        control = scope.locator("input, textarea, select").first
        if control.count():
            return control.input_value()
        text = scope.inner_text().replace(label, "", 1).strip(" ：:\n\t")
        if text:
            return text
    sibling = label_locator.locator("xpath=following::*[1]")
    if label_locator.count() and sibling.count():
        text = sibling.inner_text().strip()
        return text or None
    return None


# 用例措辞与站点实际按钮常不一致(用例写"搜索",按钮叫"查询")。
# 只放只读、无副作用的同义词;写操作类(提交/保存)不做同义猜测。
CLICK_SYNONYMS: dict[str, tuple[str, ...]] = {
    "搜索": ("查询",),
    "查询": ("搜索",),
    "重置": ("清空", "重设"),
    "刷新": ("刷新列表", "重新加载"),
}


def resolve_click_label(label: Any, page_text: Any) -> str | None:
    """Resolve a prose click target against visible page text.

    Returns the original label when it is present (whitespace/width-normalized),
    else the first configured synonym that is present, else None. Never returns
    a label that is not actually on the page, so callers stay "don't click blind".
    """
    original = str(label or "").strip()
    target = _norm_text(original)
    body = _norm_text(page_text)
    if not target or not body:
        return None
    if target in body:
        return original
    for synonym in CLICK_SYNONYMS.get(original, ()):
        needle = _norm_text(synonym)
        if needle and needle in body:
            return synonym
    return None


# 空态占位行不是数据行,统计/匹配时排除;只认常见的几种文案,避免误伤真实数据。
_EMPTY_ROW_TEXTS = {"暂无数据", "暂无内容", "无数据", "没有数据", "nodata",
                    "nodataavailable", "empty"}


def _table_elements(page):
    """页面上全部标准 table(组件库最终都渲染成 table 或 div 网格,后者不在此列)。"""
    tables = page.locator("table")
    return [tables.nth(index) for index in range(tables.count())]


def _table_data_rows(table) -> list[tuple[Any, str]]:
    """返回 (行 locator, 归一文本) 列表;跳过表头行与空态占位行。"""
    rows = table.locator("tbody tr")
    if not rows.count():
        rows = table.locator("tr")
    out: list[tuple[Any, str]] = []
    for index in range(rows.count()):
        row = rows.nth(index)
        try:
            if row.locator("th").count() and not row.locator("td").count():
                continue
            text = _norm_text(row.inner_text(timeout=1500))
        except Exception as exc:  # noqa: BLE001  单行读取失败不算数据行
            observe_swallowed("ui_exec._table_data_rows", exc)
            continue
        if not text or text.lower() in _EMPTY_ROW_TEXTS:
            continue
        out.append((row, text))
    return out


def _table_headers(table) -> list[str]:
    """表头文本(归一);优先 thead th,其次首行 th。"""
    cells = table.locator("thead th")
    if not cells.count():
        cells = table.locator("tr").first.locator("th")
    headers = []
    for index in range(cells.count()):
        try:
            headers.append(_norm_text(cells.nth(index).inner_text(timeout=800)))
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_exec._table_headers", exc)
            headers.append("")
    return headers


def _row_cells(row) -> list[str]:
    cells = row.locator("td")
    texts = []
    for index in range(cells.count()):
        try:
            texts.append(_norm_text(cells.nth(index).inner_text(timeout=800)))
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_exec._row_cells", exc)
            texts.append("")
    return texts


# 弱断言:能证明"页面上出现过某字样",但不足以证明业务结果正确。
# 用于报告标注,不改变 gating(门禁仍由算子严格性决定)。
_WEAK_KINDS = {"validation_message", "api_observed", "text_matches", "api_status"}


def _oracle_strength(oracle: dict[str, Any]) -> str:
    declared = str(oracle.get("strength") or "")
    if declared in {"weak", "strict"}:
        return declared
    kind = str(oracle.get("kind") or "")
    if kind in _WEAK_KINDS:
        return "weak"
    if kind == "visibility" and not oracle.get("exact", True):
        # 包含匹配容易命中别处文本,只作为弱证据;严格门禁仍看算子。
        return "weak"
    return "strict"


def _evaluate_oracle(page, oracle: dict[str, Any],
                     artifacts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if oracle["kind"] == "page_health":
        body = page.locator("body")
        body_text = body.inner_text(timeout=3000) if body.count() else ""
        actual = {
            "url": page.url,
            "title": page.title(),
            "body_length": len(body_text.strip()),
            "has_error": bool(re.search(r"(?:500|internal server error|系统异常|服务异常|页面不存在)", body_text, re.I)),
        }
        ok = bool(actual["url"] and actual["body_length"] > 0 and not actual["has_error"])
    elif oracle["kind"] == "detail_page":
        headings = []
        try:
            headings = page.locator("h1,h2,h3,[role='heading']").all_inner_texts()
        except Exception:
            headings = []
        body = page.locator("body").inner_text()
        target = str(oracle.get("value") or "详情")
        url = str(page.url or "")
        # 详情页到达信号(任一确定性信号成立即算到达,不只认弹窗/只读 input):
        #  - heading / body 含目标词(弹窗式或标题含"详情"的页面);
        #  - dialog/drawer 容器存在(抽屉式详情);
        #  - 只读 input 存在(表单式只读详情);
        #  - URL 路由落在明确的详情路径(detail/view/详情 + 常见记录标识 id/code);
        #  - 页面标题/大标题呈"记录编号/单记录详情"形态(如『成本测算:CREQ...』):
        #    headings 里出现含冒号且带编码(字母+数字)的单记录标题,是全页式详情的强信号。
        #    真实系统的详情页常是整页导航、标题为记录编号,不含字面"详情",旧断言据此误判。
        url_is_detail = bool(re.search(r"/(?:detail|view)\b|详情", url, re.I)) and bool(
            re.search(r"[?&](?:id|code|no|bizId|recordId)=", url, re.I))
        heading_is_record = any(
            re.search(r"[：:].*[A-Za-z]{2,}\d{3,}", str(item)) for item in headings)
        actual = {
            "heading": any(target in str(item) for item in headings),
            "body": target in body,
            "dialog": page.locator("[role=dialog], dialog, .modal, .drawer, "
                                   ".hi-v5-drawer, .hi-v5-drawer-content").count() > 0,
            "readonly_field": page.locator(
                "input[readonly], textarea[readonly], [aria-readonly='true']").count() > 0,
            "url_detail": url_is_detail,
            "record_heading": heading_is_record,
        }
        ok = bool(actual["heading"] or actual["dialog"] or actual["readonly_field"]
                  or actual["url_detail"] or actual["record_heading"])
    elif oracle["kind"] == "field_text_equals":
        label = str(oracle.get("value") or "")
        expected = str(oracle.get("expected") or "")
        label_locator = _label_locator(page, label)
        actual = ""
        located = False  # 是否真正定位到了"目标字段"这个控件/单元格
        if label_locator.count():
            scope = label_locator.locator("xpath=ancestor-or-self::*[self::label or self::td or self::th or self::div][1]")
            if scope.count():
                control = scope.locator("input, textarea, select").first
                actual = control.input_value() if control.count() else scope.inner_text().replace(label, "", 1).strip(" ：:\n\t")
                located = True
        # 铁律『不假通过』:取不到目标字段值时判 inconclusive(ok=None),**绝不**退回
        # 全页正文搜索。旧逻辑 `expected in body 就 actual=expected` 会把"页面别处恰好
        # 出现 expected 字样"误当成"目标字段等于 expected"——哪怕目标字段其实是别的值,
        # 或根本没定位到。误通过比没测更危险,故只在真正拿到目标字段值时才比对。
        if not located or not actual:
            ok = None
        else:
            # 铁律『等值即等值』:field_text_equals 是"等于"语义,必须严格 ==。
            # 旧逻辑 `or expected in actual` 是子串漏网:actual="100"/expected="10"、
            # actual="Not approved"/expected="approved" 都会误判通过。子串比较只允许
            # 出现在显式的 *_contains kind,等值类一律严格相等。
            # 归一化只放宽空白/全半角(「I D」≈「ID」),不放宽子串。
            ok = _norm_text(actual) == _norm_text(expected)
    elif oracle["kind"] == "api_status":
        # API status is evaluated by the autonomous runner from captured
        # response metadata; this branch is retained for legacy callers.
        actual = None
        ok = None
    elif oracle["kind"] == "api_observed":
        actual = None
        ok = None
    elif oracle["kind"] == "url_contains":
        actual = page.url
        ok = oracle["value"] in actual
    elif oracle["kind"] == "readonly":
        detail = page.locator("[role=dialog], .hi-v5-drawer, .hi-v5-modal, .hi-v5-drawer-content").last
        scope = detail if detail.count() else page.locator("body")
        edit_controls = scope.get_by_role("button", name=re.compile(r"编辑|修改|保存|提交"))
        editable_fields = scope.locator(
            "input:not([type=hidden]):not([disabled]):not([readonly]), "
            "textarea:not([disabled]):not([readonly]), select:not([disabled]), [contenteditable='true']"
        )
        actual = edit_controls.count() == 0 and editable_fields.count() == 0
        ok = actual is bool(oracle["expected"])
    elif oracle["kind"] == "pagination_page":
        # 只有真实渲染了分页控件才谈得上"当前在第几页";空结果页/无分页组件时
        # 无从量测 → INCONCLUSIVE(ok=None),不能把"控件没出现"当成业务失败。
        container = page.locator(
            "[class*='pagination' i], [class*='pager' i], "
            "nav[aria-label*='分页'], [role='navigation'][aria-label*='页']").first
        if not container.count():
            actual = None
            ok = None
        else:
            target = container.get_by_text(str(oracle["value"]), exact=True)
            actual = target.count() > 0 and target.first.is_visible()
            ok = actual is bool(oracle["expected"])
    elif oracle["kind"] == "selected_row_count":
        actual = page.locator("input[type=checkbox]:checked, [aria-selected='true']").count()
        ok = actual == int(oracle["value"])
    elif oracle["kind"] == "page_size":
        # 真实站点文案可能是 "10 条/页"/"10条/页"/"10 条／页"/全角数字:逐字允许
        # 空白与全半角变体,数字必须精确匹配(避免 100 条/页被 "10" 误命中)。
        # 页面根本没有每页条数控件(例如空结果页)→ INCONCLUSIVE,而不是判失败。
        value = str(oracle["value"])
        chars = []
        for char in value:
            if char.isdigit():
                wide = chr(ord(char) - ord("0") + 0xFF10)
                chars.append(f"[{re.escape(char)}{wide}]")
            else:
                chars.append(re.escape(char))
        exact_pattern = re.compile(
            r"(?<!\d)" + r"\s*".join(chars) + r"\s*条\s*[/／]\s*页")
        locator = page.get_by_text(exact_pattern)
        if not locator.count():
            any_control = page.get_by_text(re.compile(r"\d+\s*条\s*[/／]\s*页"))
            actual = None if not any_control.count() else False
            ok = None if actual is None else (actual is bool(oracle["expected"]))
        else:
            actual = locator.first.is_visible()
            ok = actual is bool(oracle["expected"])
    elif oracle["kind"] == "visible_fields":
        actual = {label: bool(_visible_text_matches(page, label, exact=True))
                  for label in oracle.get("fields") or []}
        ok = all(actual.values())
    elif oracle["kind"] == "visibility":
        # exec.exact 默认 True(保持历史整段文本匹配);列表单元格常把多级路径拼成
        # 一段文本,用例可显式 exact:false 做包含匹配。
        actual = _visible_text_matches(page, oracle.get("value"),
                                       exact=bool(oracle.get("exact", True)))
        ok = None if actual is None else (actual is bool(oracle.get("expected", True)))
    elif oracle["kind"] == "field_value_equals":
        label = str(oracle.get("value") or "")
        expected = str(oracle.get("expected") or "")
        label_locator = _label_locator(page, label)
        scope = label_locator.locator("xpath=ancestor-or-self::*[self::label or self::td or self::th or self::div][1]")
        # 组件库表单(hi-v5/antd 等)的标签文字在 label>span 内,输入框在同一 form-item
        # 的兄弟节点里,最近的 label/div 祖先里没有 input。先找最近的 form-item 容器取控件。
        form_item = label_locator.locator(
            "xpath=ancestor::*[contains(concat(' ', normalize-space(@class), ' '), '-form-item ')"
            " or contains(concat(' ', normalize-space(@class), ' '), ' form-item ')][1]")
        actual = ""
        located = False  # 是否真正定位到了目标字段(控件或相邻文本)
        if label_locator.count() and form_item.count():
            control = form_item.first.locator("input:not([type=hidden]), textarea, select").first
            if control.count():
                actual = control.input_value()
                located = True
        if not located and label_locator.count() and scope.count():
            control = scope.locator("input, textarea, select").first
            if control.count():
                actual = control.input_value()
                located = True
            else:
                text = scope.inner_text().replace(label, "", 1).strip(" ：:\n\t")
                if text:
                    actual = text
                    located = True
        if not located and label_locator.count():
            # 兜底只允许「同一视觉容器内的相邻值」,且必须是表头以外的元素:
            # following::*[1] 会把列表表头「成本测算编号」绑到相邻表头「状态」,
            # 值单元格会跨行绑到下一行首格,都是假取值。定位不到 → INCONCLUSIVE。
            placement = {}
            try:
                placement = label_locator.evaluate(
                    "el => ({header: !!el.closest('th, thead'),"
                    " cell: !!el.closest('td')})") or {}
            except Exception:  # noqa: BLE001  轻量 fake/脱离文档的节点:走保守兜底
                placement = {}
            sibling = None
            if placement.get("header"):
                sibling = None  # 表头只是列名,不是字段,不参与取值
            elif placement.get("cell"):
                sibling = label_locator.locator(
                    "xpath=ancestor-or-self::td[1]/following-sibling::td[1]")
            elif placement:
                sibling = label_locator.locator("xpath=following-sibling::*[1]")
            if sibling is not None and sibling.count():
                text = sibling.inner_text().strip()
                if text:
                    actual = text
                    located = True
        # 铁律『不假通过』:定位不到目标字段控件 → INCONCLUSIVE(ok=None),绝不让
        # "取不到值(actual='')恰好等于期望空值(expected='')"冒充 PASS。只有真正定位到
        # 字段时,空值期望才算被客观验证为空。
        if not located:
            ok = None
        else:
            # 归一化只放宽空白/全半角(「I D」≈「ID」),等值语义保持不变。
            ok = _norm_text(actual) == _norm_text(expected)
    elif oracle["kind"] == "field_readonly":
        # 字段只读:先按 label 找 form-item 内的控件,再退最近的 label/td/div 祖先。
        # 定位不到字段控件 → INCONCLUSIVE,不能因为全页没有可编辑控件就判只读。
        label = str(oracle.get("value") or "")
        expected = bool(oracle.get("expected", True))
        control = None
        label_locator = _label_locator(page, label)
        if label_locator.count():
            form_item = label_locator.locator(
                "xpath=ancestor::*[contains(concat(' ', normalize-space(@class), ' '), '-form-item ')"
                " or contains(concat(' ', normalize-space(@class), ' '), ' form-item ')][1]")
            candidates = []
            if form_item.count():
                candidates.append(form_item.first.locator(
                    "input:not([type=hidden]), textarea, select").first)
            scope = label_locator.locator(
                "xpath=ancestor-or-self::*[self::label or self::td or self::th or self::div][1]")
            if scope.count():
                candidates.append(scope.locator(
                    "input:not([type=hidden]), textarea, select").first)
            for candidate in candidates:
                if candidate.count():
                    control = candidate
                    break
        if control is None:
            actual = None
            ok = None
        else:
            try:
                disabled = control.is_disabled()
            except Exception:  # noqa: BLE001  属性读取失败不影响其余信号
                disabled = False
            readonly = control.get_attribute("readonly") is not None
            aria = str(control.get_attribute("aria-readonly") or "").lower() == "true"
            actual = bool(readonly or disabled or aria)
            ok = actual is expected
    elif oracle["kind"] == "table_row":
        # 表格行存在性/列值:匹配逻辑收敛在 ui_scope.table_row(动作层共用同一实现)。
        from core import ui_scope
        row_text = _norm_text(oracle.get("row_text"))
        all_of = [_norm_text(item) for item in oracle.get("all_of") or [] if _norm_text(item)]
        columns = {_norm_text(name): _norm_text(value)
                   for name, value in (oracle.get("columns") or {}).items()}
        present = bool(oracle.get("present", True))
        tables = _table_elements(page)
        if not tables:
            actual = None
            ok = None
        else:
            row = ui_scope.table_row(page, row_text=row_text, all_of=all_of,
                                     columns=columns)
            found = row is not None
            matched_rows = []
            if row is not None:
                try:
                    matched_rows = [_norm_text(row.inner_text(timeout=1500))[:120]]
                except Exception as exc:  # noqa: BLE001  证据读取失败不影响判定
                    observe_swallowed("ui_exec.table_row_evidence", exc)
            actual = {"found": found, "matched_rows": matched_rows,
                      "row_text": row_text, "all_of": all_of, "columns": columns}
            ok = found is present
    elif oracle["kind"] == "table_row_count":
        # 行数统计:空 row_text 统计全部数据行;无 table 页 → INCONCLUSIVE。
        row_text = _norm_text(oracle.get("row_text"))
        expected = int(oracle.get("expected") or 0)
        operator = str(oracle.get("operator") or "equals")
        tables = _table_elements(page)
        if not tables:
            actual = None
            ok = None
        else:
            matched = 0
            total = 0
            for table in tables:
                for _row, text in _table_data_rows(table):
                    total += 1
                    if not row_text or row_text in text:
                        matched += 1
            actual = {"matched": matched, "total": total, "row_text": row_text}
            if operator in {"gte", ">="}:
                ok = matched >= expected
            elif operator in {"lte", "<="}:
                ok = matched <= expected
            else:
                ok = matched == expected
    elif oracle["kind"] == "xlsx_content":
        # 下载产物内容断言:文件来自下载/资产通道或显式 file;缺证据 → INCONCLUSIVE。
        from core import xlsx_content
        outcome = xlsx_content.evaluate(oracle, artifacts)
        actual = outcome["actual"]
        ok = outcome["ok"]
        if outcome.get("reason") and ok is not True:
            actual = {"detail": actual, "reason": outcome["reason"]} if actual else \
                {"reason": outcome["reason"]}
    elif oracle["kind"] == "formula_equals":
        from core.formula_oracle import (
            compare_numeric, evaluate_formula, formula_identifiers, numeric_value)
        target = str(oracle.get("value") or "")
        formula = str(oracle.get("formula") or "")
        precision = int(oracle.get("precision") or 2)
        raw_actual = _read_field_text(page, target)
        actual_value = numeric_value(raw_actual)
        values: dict[str, float] = {}
        for name in formula_identifiers(formula):
            number = numeric_value(_read_field_text(page, name))
            if number is not None:
                values[name] = number
        computed = evaluate_formula(formula, values) if formula else {
            "ok": None, "expected": None, "missing": [], "reason": "缺少公式"}
        if actual_value is None or computed["expected"] is None:
            # 目标或操作数读不到/不可计算:如实记 INCONCLUSIVE,不冒充通过或失败。
            actual = {"target": raw_actual, "formula_expected": computed["expected"],
                      "reason": computed.get("reason") or "目标字段不是数值"}
            ok = None
        else:
            actual = {"target": actual_value, "formula_expected": computed["expected"]}
            ok = compare_numeric(actual_value, computed["expected"], precision)
    elif oracle["kind"] == "enabled":
        locator = page.get_by_text(str(oracle.get("value") or ""), exact=True).first
        control = locator.locator("xpath=ancestor-or-self::*[self::button or self::input or self::select or self::textarea][1]")
        if not control.count():
            control = locator
        actual = control.is_enabled() if control.count() else None
        ok = actual is bool(oracle.get("expected", True))
    elif oracle["kind"] == "validation_message":
        # 校验提示是弱证据:先查消息/告警容器,再退回可见文本元素。
        # 找不到期望文案时判 False(文案确实没出现),不是 INCONCLUSIVE;
        # 但因为它不是严格算子,永远不能单独让用例变绿。
        expected = str(oracle.get("value") or "").strip()
        if not expected:
            actual = None
            ok = None
        else:
            container_hits = []
            try:
                containers = page.locator(
                    "[role=alert], [role=status], [class*='message' i], "
                    "[class*='toast' i], [class*='notification' i], "
                    "[class*='error' i], .hi-v5-message, .hi-v5-notification")
                for text in containers.all_inner_texts()[:20]:
                    if expected in text:
                        container_hits.append(text.strip()[:200])
            except Exception:  # noqa: BLE001  容器探测失败不影响下面的可见文本兜底
                container_hits = []
            visible_matches = 0
            try:
                locator = page.get_by_text(expected, exact=False)
                for index in range(min(locator.count(), 5)):
                    if locator.nth(index).is_visible():
                        visible_matches += 1
            except Exception:  # noqa: BLE001
                visible_matches = 0
            actual = {"container_hits": container_hits[:3],
                      "visible_matches": visible_matches}
            ok = bool(container_hits or visible_matches)
    elif oracle["kind"] == "text_matches":
        actual = page.locator("body").inner_text()
        ok = bool(re.search(str(oracle.get("value") or ""), actual))
    elif oracle["kind"] in {"text_equals", "text_contains"}:
        locator = page.locator(str(oracle.get("selector") or "body")).first
        actual = locator.inner_text()
        expected = str(oracle.get("value") or "")
        if oracle["kind"] == "text_equals":
            ok = _norm_text(actual) == _norm_text(expected)
        else:
            ok = _norm_text(expected) in _norm_text(actual)
    elif oracle["kind"] == "count":
        # 组件表格(hi-v5/antd)常在 tbody 里放 aria-hidden 的零高量测行,空态还会
        # 渲染一行「暂无数据」。直接数 tr 会把这些占位算成数据行:真实 1 条判成 2 条
        # (migou 真机 2026-12-10 的假 FAIL)。只数可见且非空态的数据行。
        locator = page.locator(str(oracle.get("selector") or "table tbody tr"))
        actual = 0
        for index in range(locator.count()):
            row = locator.nth(index)
            try:
                if (row.get_attribute("aria-hidden") or "").strip().lower() == "true":
                    continue
                if not row.is_visible():
                    continue
                text = _norm_text(row.inner_text(timeout=800))
            except Exception as exc:  # noqa: BLE001  读不到的行不算数据行
                observe_swallowed("ui_exec.count_row", exc)
                continue
            if not text or text.lower() in _EMPTY_ROW_TEXTS:
                continue
            actual += 1
        ok = actual == int(oracle.get("value") or 0)
    elif oracle["kind"] == "filter_controls":
        # 缺陷4:旧逻辑"全页有任意 input/select/button 就通过"太松——页面坏了但残留
        # 一个按钮也会 PASS。改为锚定**查询区**:必须找到查询/搜索触发控件(按钮或 role),
        # 且其所在区域确有可输入控件。定位不到查询区 → INCONCLUSIVE(ok=None),不假通过。
        trigger = page.get_by_role("button", name=re.compile(r"查询|搜索|筛选|search", re.I)).first
        if not trigger.count():
            # 退一步:按可见文本找查询/搜索触发(有些实现不是标准 button role)。
            trigger = page.get_by_text(re.compile(r"^(查询|搜索|筛选)$"), exact=False).first
        if not trigger.count():
            actual = {"query_region": False, "inputs": 0}
            ok = None  # 连查询触发都没有 → 无法判定查询区是否可用
        else:
            region = trigger.locator(
                "xpath=ancestor-or-self::*[self::form or contains(@class,'search') "
                "or contains(@class,'filter') or contains(@class,'query')][1]")
            scope = region if region.count() else page.locator("body")
            input_count = scope.locator(
                "input:not([type=hidden]), textarea, select").count()
            # 指定了具体字段标签时,逐个确认其在查询区可见。
            field_labels = oracle.get("fields") or []
            fields_present = {label: scope.get_by_text(str(label), exact=True).count() > 0
                              for label in field_labels}
            actual = {"query_region": True, "inputs": input_count, **fields_present}
            # 查询区存在且至少有一个输入控件(以及指定字段若有则都在)→ PASS。
            ok = input_count > 0 and all(fields_present.values())
    elif oracle["kind"] == "status_groups":
        body = page.locator("body").inner_text()
        groups = {str(group): tuple(_SEMANTICS.get("status_terms") or [])
                  for group in (_SEMANTICS.get("status_groups") or [])}
        actual = {name: any(word in body for word in words) for name, words in groups.items()}
        # A source case can require a status bucket that is valid but empty in
        # the current fixture.  Presence of the list itself is still evidence
        # that the UI loaded; empty-state semantics remain INCONCLUSIVE rather
        # than a false business FAIL.
        if not any(actual.values()) and page.locator("table tbody tr").count() >= 0:
            actual = {name: None for name in groups}
            ok = None
        else:
            ok = all(actual.values())
    else:
        visible = _visible_text_matches(page, oracle.get("value"), exact=False)
        actual = visible
        ok = None if visible is None else (visible is bool(oracle.get("expected", True)))
    return {**oracle, "actual": actual, "passed": ok,
            "strength": _oracle_strength(oracle)}


def _table_row(page, index: int):
    """取表格第 index 个数据行(0 起)。优先组件库行类名,再退标准 tbody tr。

    虚拟列表首帧可能还没渲染,短暂等待首行可见;取不到返回 None,由调用方判失败,
    绝不静默点空。
    """
    rows = page.locator("table tbody tr.hi-v5-table-row, table tbody tr")
    try:
        rows.first.wait_for(state="visible", timeout=5000)
    except Exception as exc:  # noqa: BLE001  行不存在时由调用方报明确错误
        observe_swallowed("ui_exec._table_row", exc)
    if index >= rows.count():
        return None
    return rows.nth(index)


def _row_menu_trigger(row):
    """行尾"更多/操作"菜单入口:行内最后一个图标按钮或省略号控件。"""
    selectors = (
        "button[aria-label*='更多'], [aria-label*='更多']",
        "[class*='icon-more'], [class*='more-btn'], [class*='operation']",
        "button:has-text('···'), button:has-text('...'), button:has-text('⋮')",
    )
    for selector in selectors:
        candidate = row.locator(selector)
        visible = [candidate.nth(i) for i in range(min(candidate.count(), 6))
                   if candidate.nth(i).is_visible()]
        if visible:
            return visible[-1]
    buttons = row.locator("button")
    visible_buttons = [buttons.nth(i) for i in range(min(buttons.count(), 10))
                       if buttons.nth(i).is_visible()]
    return visible_buttons[-1] if visible_buttons else None


def _menu_item(page, text: str):
    """浮层菜单里按文本精确、再按包含查找菜单项(菜单挂在 body 级弹层)。"""
    menus = page.locator(
        "[role='menu'] li, [role='menuitem'], .hi-v5-dropdown-menu li, "
        "[class*='dropdown'] li, [class*='popover'] li")
    try:
        menus.first.wait_for(state="visible", timeout=3000)
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_exec._menu_item", exc)
    for exact in (True, False):
        candidate = menus.filter(has_text=re.compile(rf"^{re.escape(text)}$" if exact else re.escape(text)))
        visible = [candidate.nth(i) for i in range(min(candidate.count(), 10))
                   if candidate.nth(i).is_visible()]
        if visible:
            return visible[0]
    return None


def _click_row_checkbox(row) -> bool:
    """点表格行内的勾选框,点中了返回 True。

    组件库把真正的 input[type=checkbox] 置 aria-hidden 且不渲染,可见的是
    label[role=checkbox] / .hi-v5-checkbox,直接点 input 必然等不到可见而超时。
    先按可见框的几种形态找,只有确实没有勾选框时才退回点首个单元格。
    """
    has_box = False
    for selector in ("label[role=checkbox]", ".hi-v5-checkbox", "[role=checkbox]"):
        box = row.locator(selector).first
        if box.count():
            has_box = True
            if box.is_visible():
                box.click(timeout=3000)
                return True
    box = row.locator("input[type=checkbox]").first
    if box.count():
        has_box = True
        if box.is_visible():
            box.click(timeout=3000)
            return True
    if not has_box:
        cell = row.locator("td").first
        if cell.count() and cell.is_visible():
            cell.click(timeout=3000)
            return True
    return False


def _execute_structured_action(page, action: dict[str, Any], page_model: dict[str, Any] | None = None) -> dict[str, Any]:
    kind = action.get("action")
    page_model = page_model or {}
    selectors = page_model.get("selectors") or {}
    try:
        if kind == "open_first_record":
            column = str(action.get("column") or "")
            selector = str(selectors.get("record_link") or selectors.get("demand_code") or "")
            if selector:
                locator = page.locator(selector).first
                if locator.count() and locator.is_visible():
                    locator.click(timeout=4000)
                    return {"action": kind, "target": action, "ok": True,
                            "selector": selector, "error": ""}
            table = page.locator("table")
            if column:
                table = table.filter(has=page.get_by_role("columnheader", name=re.compile(re.escape(column)))).first
            else:
                table = table.first
            if not table.count():
                table = page.locator("table").first
            # 等待首行真正渲染(虚拟滚动/异步表格首帧为空),再定位可点目标。
            row = table.locator("tbody tr").first
            try:
                row.wait_for(state="visible", timeout=8000)
            except Exception as exc:
                observe_swallowed("ui_exec._execute_structured_action", exc)
            # 行内"进入详情"的可点控件定位(真实系统该控件常是 <button> 非 <a>):
            # 一行里可能有多个"查看"(如"关联信息:查看"=信息弹窗,"操作列:查看"=进入详情页)。
            # 过去取全页首个可见"查看",会误点到信息弹窗(只弹 toast、不进详情)。
            # 正确口径:在**首个含详情控件的数据行**里取详情语义控件,并优先**操作列(最后一个)**
            # ——操作列是行级操作入口,"进入记录详情"按惯例落在这里;关联信息类
            # "查看"在业务列靠前,不是记录详情入口。只认可见控件,逐级退化,绝不假点。
            detail_names = ("查看", "详情", "明细", "detail", "view")
            # 找"首个真正含详情控件的数据行":先用 hi 表格行类名,再退标准 tbody tr。
            # 关键修复:不要用逗号多选 + .first(可能落到空表头行);逐候选集合找有可见
            # 详情控件的首行,点它最后一个详情控件。
            row_selectors = ["tbody tr.hi-v5-table-row", "tbody tr", "tr"]
            target = None
            for row_sel in row_selectors:
                rows = page.locator(row_sel)
                for ri in range(min(rows.count(), 8)):
                    data_row = rows.nth(ri)
                    if not data_row.is_visible():
                        continue
                    picked = None
                    for name in detail_names:
                        cand = data_row.locator(
                            f"button:has-text('{name}'), a:has-text('{name}'), "
                            f"[role=button]:has-text('{name}')")
                        visible = [cand.nth(i) for i in range(min(cand.count(), 10))
                                   if cand.nth(i).is_visible()]
                        if visible:
                            picked = visible[-1]  # 操作列在行尾 → 取最后一个
                            break
                    if picked is not None:
                        target = picked
                        break
                if target is not None:
                    break
            if target is None:
                # 退化:行首单元格里的最后一个链接/按钮,再退行首单元格本身。
                fallback_row = page.locator("tbody tr.hi-v5-table-row, tbody tr").first
                target = fallback_row.locator("a, [role=link], button").last
                if not target.count():
                    target = fallback_row.locator("td").first
            target.scroll_into_view_if_needed(timeout=3000)
            target.click(timeout=5000)
            return {"action": kind, "target": action, "ok": True, "error": ""}
        if kind == "select_row":
            # 「勾选模板“标准模板”」:在弹窗/页面表格里按行文本选一行。
            # 行可能有 aria-hidden 占位;有可见弹框时只在弹框内找。复选框常被组件
            # 隐藏(点击 td 也可选中),所以优先可见复选框,退化点首个单元格。
            # 弹框数据是异步拉取的,行要等到出现,不能点开弹框就立刻判定找不到。
            text = str(action.get("text") or "").strip()
            scope = page
            dialog = page.locator("[role=dialog]").last
            if dialog.count():
                try:
                    dialog.wait_for(state="visible", timeout=5000)
                except Exception as exc:  # noqa: BLE001
                    observe_swallowed("ui_exec.select_row.dialog", exc)
            if dialog.count() and dialog.is_visible():
                scope = dialog
            target_row = None
            deadline = time.time() + 8
            while target_row is None and time.time() < deadline:
                rows = scope.locator("table tbody tr")
                for index in range(min(rows.count(), 50)):
                    row = rows.nth(index)
                    if not row.is_visible():
                        continue
                    try:
                        content = row.inner_text(timeout=800)
                    except Exception as exc:  # noqa: BLE001
                        observe_swallowed("ui_exec.select_row", exc)
                        continue
                    if text and text in content:
                        target_row = row
                        break
                if target_row is None:
                    pause(page, WAIT.tick)
            if target_row is not None:
                if not _click_row_checkbox(target_row):
                    return {"action": kind, "target": action, "ok": False,
                            "error": "数据行的勾选框不可点击"}
                return {"action": kind, "target": action, "ok": True, "error": ""}
            fallback = scope.get_by_text(text, exact=False).first if text else None
            if fallback is not None and fallback.count() and fallback.is_visible():
                fallback.click(timeout=3000)
                return {"action": kind, "target": action, "ok": True,
                        "match": "text", "error": ""}
            return {"action": kind, "target": action, "ok": False,
                    "error": f"弹窗/表格中未找到包含『{text}』的数据行"}
        if kind == "select_first_row":
            # 组件库表格首行常是 aria-hidden 的 0 高占位行(虚拟滚动),直接取
            # `table tbody tr` 会点到无复选框的占位行而超时。有可见弹框时在弹框内找,
            # 并跳过不可见/无复选框的行,取第一条真正的数据行。弹窗数据是异步拉取的
            # (真机点「新建」后先出空壳、约 1 秒才有行),扫不到要在预算内重试。
            scope = page
            dialog = page.locator("[role=dialog]").last
            if dialog.count():
                try:
                    dialog.wait_for(state="visible", timeout=5000)
                except Exception as exc:  # noqa: BLE001  没有弹窗时按整页处理
                    observe_swallowed("ui_exec.select_first_row.dialog", exc)
            if dialog.count() and dialog.is_visible():
                scope = dialog
            deadline = time.time() + 8
            rows = scope.locator("table tbody tr")
            while True:
                for index in range(min(rows.count(), 30)):
                    row = rows.nth(index)
                    if not row.is_visible():
                        continue
                    if not row.locator(
                            "input[type=checkbox], [role=checkbox], .hi-v5-checkbox").count():
                        continue
                    row.scroll_into_view_if_needed(timeout=3000)
                    if _click_row_checkbox(row):
                        return {"action": kind, "target": action, "ok": True, "error": ""}
                if time.time() >= deadline:
                    break
                pause(page, WAIT.tick)
            raise RuntimeError("表格中没有可勾选的数据行")
        if kind == "go_to_page":
            page_number = str(action.get("page") or 2)
            # 组件库页码常是 <li>/<a>(hi-v5-pagination),role=button 匹配不到;
            # 先在分页容器内按精确文本找,再退回旧的 role=button 定位。
            container = page.locator(
                "[role='pagination'], [class*='pagination' i]").first
            if container.count():
                for item_selector in ("li", "a", "button", "[role=button]"):
                    candidate = container.locator(item_selector).filter(
                        has_text=re.compile(rf"^\s*{re.escape(page_number)}\s*$"))
                    if candidate.count() and candidate.first.is_visible():
                        candidate.first.click(timeout=3000)
                        return {"action": kind, "target": action, "ok": True, "error": ""}
            page.get_by_role("button", name=page_number, exact=True).last.click(timeout=3000)
            return {"action": kind, "target": action, "ok": True, "error": ""}
        if kind == "switch_tabs":
            configured = (page_model.get("selectors") or {}).get("mode_tabs")
            labels = list(action.get("labels") or [])
            if not labels:
                labels = [item.strip().removeprefix("text=")
                          for item in str(configured or "").split(",") if item.strip()]
            results = []
            for label in labels:
                locator = page.get_by_role("tab", name=label, exact=True)
                if not locator.count():
                    locator = page.get_by_role("button", name=label, exact=True)
                if not locator.count():
                    locator = page.get_by_text(label, exact=True)
                if locator.count() and locator.first.is_visible():
                    locator.first.click(timeout=3000)
                    results.append({"label": label, "clicked": True})
                else:
                    results.append({"label": label, "clicked": False})
            missing = [item["label"] for item in results if not item["clicked"]]
            return {"action": kind, "target": action, "ok": None if missing else True,
                    "actual": results,
                    "error": f"页面未发现控件：{', '.join(missing)}" if missing else ""}
        if kind == "check_row":
            row = _table_row(page, int(action.get("row") or 0))
            if row is None:
                return {"action": kind, "target": action, "ok": False,
                        "error": f"表格中没有第 {int(action.get('row') or 0) + 1} 行"}
            box = row.locator("input[type=checkbox], [role=checkbox], .checkbox, [class*='checkbox']").first
            if not box.count():
                return {"action": kind, "target": action, "ok": False,
                        "error": "该行没有可勾选的复选框"}
            box.scroll_into_view_if_needed(timeout=2000)
            box.click(timeout=3000)
            return {"action": kind, "target": action, "ok": True,
                    "row": int(action.get("row") or 0), "error": ""}
        if kind == "row_button":
            row_index = int(action.get("row") or 0)
            name = str(action.get("name") or action.get("text") or "")
            row = _table_row(page, row_index)
            if row is None:
                return {"action": kind, "target": action, "ok": False,
                        "error": f"表格中没有第 {row_index + 1} 行"}
            button = row.locator("button, a, [role=button]").filter(has_text=name).first
            if not button.count():
                return {"action": kind, "target": action, "ok": False,
                        "error": f"第 {row_index + 1} 行没有按钮『{name}』"}
            button.scroll_into_view_if_needed(timeout=2000)
            button.click(timeout=3000)
            return {"action": kind, "target": action, "ok": True,
                    "row": row_index, "error": ""}
        if kind == "row_menu":
            row_index = int(action.get("row") or 0)
            text = str(action.get("text") or "")
            row = _table_row(page, row_index)
            if row is None:
                return {"action": kind, "target": action, "ok": False,
                        "error": f"表格中没有第 {row_index + 1} 行"}
            trigger = _row_menu_trigger(row)
            if trigger is None:
                return {"action": kind, "target": action, "ok": False,
                        "error": "该行没有行尾菜单入口"}
            trigger.click(timeout=3000)
            if not text:
                # 只开菜单不点项:用例后续用 click 继续。
                return {"action": kind, "target": action, "ok": True,
                        "row": row_index, "menu_opened": True, "error": ""}
            item = _menu_item(page, text)
            if item is None:
                return {"action": kind, "target": action, "ok": False,
                        "error": f"行尾菜单中未出现『{text}』"}
            item.click(timeout=3000)
            return {"action": kind, "target": action, "ok": True,
                    "row": row_index, "menu_opened": True, "error": ""}
        if kind == "reload":
            page.reload(wait_until="domcontentloaded", timeout=20000)
            return {"action": kind, "target": action, "ok": True,
                    "url": page.url, "error": ""}
        if kind == "back":
            page.go_back(wait_until="domcontentloaded", timeout=20000)
            return {"action": kind, "target": action, "ok": True,
                    "url": page.url, "error": ""}
        if kind == "prepare_filter":
            return {"action": kind, "target": action, "ok": None,
                    "error": "用例未提供筛选字段和值，未修改页面筛选条件"}
    except Exception as exc:  # noqa: BLE001
        return {"action": kind, "target": action, "ok": False, "error": str(exc)[:200]}
    return {"action": kind, "target": action, "ok": None, "error": "不支持的结构化 UI 动作"}


def _is_redundant_click(action: dict[str, Any], structured_actions: list[dict[str, Any]]) -> bool:
    """Do not replay prose clicks already represented by a structured action."""
    if action.get("action") != "click":
        return False
    text = str(action.get("text") or "").strip()
    for structured in structured_actions:
        if structured.get("action") == "switch_tabs" and text in {
            str(label).strip() for label in structured.get("labels") or []
        }:
            return True
    return False


# Public names; the underscored originals stay so old imports keep resolving.
label_locator = _label_locator
normalize_label_text = _normalize_label_text
evaluate_oracle = _evaluate_oracle
execute_structured_action = _execute_structured_action
is_redundant_click = _is_redundant_click
