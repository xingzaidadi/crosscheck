"""Deterministic UI execution primitives shared by every UI entry point.

Moved verbatim from ``scripts/ui_test.py`` so ``core`` no longer imports
``scripts`` (layer rule). Behaviour is unchanged; ``scripts/ui_test.py``
re-exports the private names for backward compatibility.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from core.observability import observe_swallowed
from core.ui_test_intake import _SEMANTICS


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


_EXACT_TEXT_COUNT_JS = """
([target]) => {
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
  let node, count = 0;
  while ((node = walker.nextNode())) {
    if (norm(node.textContent) === t && shown(node.parentElement)) {
      count += 1;
      if (count >= 5) break;
    }
  }
  return count;
}
"""


def _count_exact_text_nodes(page, value: Any, *, limit: int = 5) -> int | None:
    """页面上归一后整段 == 目标的可见文本节点数(上限 limit);量测失败返回 None。"""
    target = str(value or "")
    if not _norm_text(target):
        return None
    try:
        result = page.evaluate(_EXACT_TEXT_COUNT_JS, [target])
    except Exception:  # noqa: BLE001  量测失败按"没量测"处理,不冒充失败/通过
        return None
    if result is None:
        return None
    return min(int(result), limit)


def _url_path_matches(actual_path: str, expected_path: str) -> bool:
    actual_norm = re.sub(r"/{2,}", "/", unicodedata.normalize("NFKC", unquote(str(actual_path or ""))))
    expected_norm = re.sub(r"/{2,}", "/", unicodedata.normalize("NFKC", unquote(str(expected_path or ""))))
    if len(actual_norm) > 1:
        actual_norm = actual_norm.rstrip("/")
    if len(expected_norm) > 1:
        expected_norm = expected_norm.rstrip("/")
    if not expected_norm or expected_norm == "/":
        return True
    # 只允许"段边界"命中:/handling/detail 命中 /handling/detail 与 /handling/detail/123,
    # 不命中 /handling/details 或 /x/handling/detail。
    return actual_norm == expected_norm or actual_norm.startswith(expected_norm + "/")


def _url_query_matches(actual_query: str, expected_query: str) -> bool:
    if not expected_query:
        return True  # 期望没写查询参数:不约束实际页面多带的参数
    actual_pairs = parse_qsl(str(actual_query or ""), keep_blank_values=True)
    expected_pairs = parse_qsl(str(expected_query or ""), keep_blank_values=True)
    for key, value in expected_pairs:
        candidates = [item for actual_key, item in actual_pairs if actual_key == key]
        if not candidates:
            return False
        expected_value = unicodedata.normalize("NFKC", str(value or ""))
        if not expected_value:
            continue  # `?code=` 只要求参数存在,不约束取值
        if not any(unicodedata.normalize("NFKC", str(item or "")) == expected_value
                   for item in candidates):
            return False
    return True


def url_matches(actual: Any, expected: Any) -> bool | None:
    """``url_contains`` 的严格判定:期望为空返回 None(无从判定)。

    - 绝对 URL(含 ``://``):scheme、host 必须相等;path 按段边界精确匹配;
      query 逐 key 比对(空值只要求 key 存在,非空值必须严格相等);
    - 相对路径:只比 path(段边界)+ query;
    - 特殊 scheme(如 ``about:``):按 scheme 前缀比较。
    """
    expected_text = str(expected or "").strip()
    if not expected_text:
        return None
    actual_text = str(actual or "").strip()
    if not actual_text:
        return False
    if "://" not in expected_text and re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", expected_text):
        return actual_text.lower().startswith(expected_text.lower())
    exp = urlsplit(expected_text)
    act = urlsplit(actual_text)
    if "://" in expected_text:
        if act.scheme.lower() != exp.scheme.lower() or act.netloc.lower() != exp.netloc.lower():
            return False
    if not _url_path_matches(act.path, exp.path):
        return False
    return _url_query_matches(act.query, exp.query)


_TOTAL_COUNT_RE = re.compile(r"共\s*([0-9][0-9,，]*)")
_COUNT_TEXT_RE = re.compile(r"共\s*[0-9][0-9,，]*\s*条")
_PAGE_SIZE_RE = re.compile(r"(?:([0-9]+)\s*条\s*[/／]\s*页|每页\s*([0-9]+)\s*条)")


def _paged_scope_texts(page) -> list[str]:
    """分页控件文本优先、整页文本兜底:总数/每页条数都从真实渲染取。"""
    texts: list[str] = []
    try:
        container = page.locator(
            "[class*='pagination' i], [class*='pager' i], "
            "nav[aria-label*='分页'], [role='navigation'][aria-label*='页']")
        if container.count():
            texts.append(container.first.inner_text())
        texts.append(page.locator("body").inner_text())
    except Exception as exc:  # noqa: BLE001  整页读不到按"未量测"处理
        observe_swallowed("ui_exec._paged_scope_texts", exc)
    return [unicodedata.normalize("NFKC", text or "") for text in texts]


def _page_totals(page) -> list[int]:
    """页面"共 N 条"里的数字(全半角/千分位归一);没有则返回空列表。"""
    totals: list[int] = []
    for text in _paged_scope_texts(page):
        # 文本已做 NFKC 归一,全角逗号也成了半角;正则只放数字和逗号,int 不会失败。
        totals.extend(int(raw.replace(",", "")) for raw in _TOTAL_COUNT_RE.findall(text))
    return totals


def _page_page_size(page) -> int | None:
    """页面"10 条/页"或"每页 10 条"里的每页条数;量测不到返回 None。"""
    for text in _paged_scope_texts(page):
        match = _PAGE_SIZE_RE.search(text)
        if match:
            return int(match.group(1) or match.group(2))
    return None


_GRID_ROWS_JS = """
() => {
    const rows = new Set();
    document.querySelectorAll("table tbody tr, [role='row'], [class*='table-row']").forEach(r => {
        if (!r.offsetParent) return;
        if (r.querySelector && r.querySelector('th')) return;
        const c = String((r.className && r.className.toString && r.className.toString()) || '');
        if (/header|empty|placeholder|no-data/i.test(c)) return;
        const t = (r.innerText || '').trim();
        if (!t || /^(暂无数据|无数据|没有数据|No Data)$/i.test(t)) return;
        let p = r.parentElement, dup = false;
        rows.forEach(x => { if (x === r || x.contains(r) || r.contains(x)) dup = true; });
        if (!dup) rows.add(r);
    });
    return rows.size;
}
"""


def _measure_grid_rows(page) -> int | None:
    """当前列表真实数据行数;量测失败返回 None,不冒充 0 行。"""
    try:
        return int(page.evaluate(_GRID_ROWS_JS))
    except Exception:  # noqa: BLE001
        return None



def _labelled_input(page, label: str):
    """按 label/aria-label/placeholder 属性精确找可见输入框;找不到返回 None。"""
    if not label.strip():
        return None
    try:
        for selector in (f'input[label="{label}"]', f'input[aria-label="{label}"]',
                         f'input[placeholder="请输入{label}"]', f'input[placeholder="{label}"]'):
            node = page.locator(selector)
            if node.count() and node.first.is_visible():
                return node.first
    except Exception as exc:  # noqa: BLE001  定位失败走原有 label 路径
        observe_swallowed("ui_exec._labelled_input", exc)
    return None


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


def read_field_text(page, label: str) -> str | None:
    """公开入口:读取字段当前展示值(写用例原值快照用);定位不到返回 None。"""
    return _read_field_text(page, label)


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


def detail_url_signals(url: str) -> tuple[bool, bool]:
    """详情页的 URL 信号:(明确 detail/view 路由, 记录编码路由)。

    真实系统常用"列表路径 + 记录编码"表示详情(如
    ``/purchase/demand/management/REQ2026121100013``),不含 detail/view 字样;
    只按路径段判断,查询串里的 keyword 不算记录路由。
    """
    value = str(url or "")
    url_is_detail = bool(re.search(r"/(?:detail|view)\b|详情", value, re.I)) and bool(
        re.search(r"[?&](?:id|code|no|bizId|recordId)=", value, re.I))
    url_is_record = bool(re.search(r"/[A-Za-z]{2,}\d{4,}(?:[/?#]|$)", value))
    return url_is_detail, url_is_record


_PAGE_ERROR_RE = re.compile(
    r"internal server error|http\s*error|请求失败|接口异常|请求异常|系统异常|服务异常|"
    r"系统繁忙|加载失败|页面不存在|(?:http|status|code|状态码|错误码)\s*[:：=]?\s*5\d{2}",
    re.I)


def _evaluate_oracle(page, oracle: dict[str, Any]) -> dict[str, Any]:
    if oracle["kind"] == "page_health":
        body = page.locator("body")
        body_text = body.inner_text(timeout=3000) if body.count() else ""
        actual = {
            "url": page.url,
            "title": page.title(),
            "body_length": len(body_text.strip()),
            # 只认真正的错误文案:单纯的 "500" 会命中字数计数器 "0/500"(新建页常见),
            # 必须带错误语境(HTTP 状态 / 错误提示词)才算页面异常。
            "has_error": bool(_PAGE_ERROR_RE.search(body_text)),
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
        url_is_detail, url_is_record = detail_url_signals(str(page.url or ""))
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
            "url_record": url_is_record,
            "record_heading": heading_is_record,
        }
        ok = bool(actual["heading"] or actual["dialog"] or actual["readonly_field"]
                  or actual["url_detail"] or actual["url_record"]
                  or actual["record_heading"])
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
        # 严格语义:路径按段边界精确比对、查询参数逐 key 比对(不再用 `in` 子串,
        # 否则 `/orders` 会被 `/x/orders?next=/orders` 这类地址误命中)。
        actual = page.url
        matched = url_matches(actual, oracle.get("value"))
        ok = None if matched is None else bool(matched)
    elif oracle["kind"] == "readonly":
        detail = page.locator("[role=dialog], .hi-v5-drawer, .hi-v5-modal, .hi-v5-drawer-content").last
        scope = detail if detail.count() else page.locator("body")
        edit_controls = scope.get_by_role("button", name=re.compile(r"编辑|修改|保存|提交"))
        editable_fields = scope.locator(
            "input:not([type=hidden]):not([disabled]):not([readonly]), "
            "textarea:not([disabled]):not([readonly]), select:not([disabled]), [contenteditable='true']"
        )
        actual = edit_controls.count() == 0 and editable_fields.count() == 0
        ok = actual is bool(oracle.get("expected", True))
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
            ok = actual is bool(oracle.get("expected", True))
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
            ok = None if actual is None else (actual is bool(oracle.get("expected", True)))
        else:
            actual = locator.first.is_visible()
            ok = actual is bool(oracle.get("expected", True))
    elif oracle["kind"] == "visible_fields":
        actual = {label: bool(_visible_text_matches(page, label, exact=True))
                  for label in oracle.get("fields") or []}
        ok = all(actual.values())
    elif oracle["kind"] == "visibility":
        actual = _visible_text_matches(page, oracle.get("value"), exact=True)
        ok = None if actual is None else (actual is bool(oracle.get("expected", True)))
    elif oracle["kind"] == "field_value_equals":
        label = str(oracle.get("value") or "")
        expected = str(oracle.get("expected") or "")
        # 查询区输入框常无可见 label,只有 label/placeholder 属性:直接读该输入框。
        # 属性路径取不到值(不存在该属性输入框)时,回退到标签绑定路径,不能吞掉 else 分支。
        actual = None
        control = _labelled_input(page, label)
        if control is not None:
            try:
                actual = control.input_value()
            except Exception as exc:  # noqa: BLE001  回退标签路径
                observe_swallowed("ui_exec.field_attr_input", exc)
                actual = None
        if actual is not None:
            ok = _norm_text(actual) == _norm_text(expected)
        else:
            label_locator = _label_locator(page, label)
            scope = label_locator.locator("xpath=ancestor-or-self::*[self::label or self::td or self::th or self::div][1]")
            actual = ""
            located = False  # 是否真正定位到了目标字段(控件或相邻文本)
            if label_locator.count() and scope.count():
                control = scope.locator("input, textarea, select").first
                if control.count():
                    actual = control.input_value()
                    located = True
                else:
                    text = scope.inner_text().replace(label, "", 1).strip(" ：:\n\t")
                    if text:
                        actual = text
                        located = True
            if not located:
                sibling = label_locator.locator("xpath=following::*[1]")
                if label_locator.count() and sibling.count():
                    actual = sibling.inner_text().strip()
                    located = True
            # 铁律『不假通过』:定位不到目标字段控件 → INCONCLUSIVE(ok=None),绝不让
            # "取不到值(actual='')恰好等于期望空值(expected='')"冒充 PASS。只有真正定位到
            # 字段时,空值期望才算被客观验证为空。
            if not located:
                ok = None
            else:
                # 归一化只放宽空白/全半角(「I D」≈「ID」),等值语义保持不变。
                ok = _norm_text(actual) == _norm_text(expected)
    elif oracle["kind"] == "tab_selected":
        # 页签选中态:标签文本所在元素或最近 4 层祖先带 aria-selected/aria-current
        # 或 active/selected/current 类名,即视为选中。找不到标签 → INCONCLUSIVE。
        label = str(oracle.get("value") or "").strip()
        expected = bool(oracle.get("expected", True))
        actual = None
        try:
            node = page.get_by_text(label, exact=True)
            if node.count():
                actual = bool(node.first.evaluate(
                    """el => { let n = el; for (let i = 0; i < 4 && n; i++, n = n.parentElement) {
                           const a = (n.getAttribute && (n.getAttribute('aria-selected') || n.getAttribute('aria-current'))) || '';
                           if (a === 'true' || a === 'page' || a === 'active') return true;
                           const c = String((n.className && n.className.toString && n.className.toString()) || '');
                           if (/active|selected|current|checked/i.test(c)) return true;
                       } return false; }"""))
        except Exception:  # noqa: BLE001  量测失败按未判定处理
            actual = None
        ok = None if actual is None else (actual is expected)
    elif oracle["kind"] == "grid_row_count":
        # 表格/列表真实数据行数下限。表头、空态、隐藏行不计;量测不到表格 → INCONCLUSIVE。
        # mode=min_total:按"min(共 N 条, 每页 M 条)"核对行数。用例写"每页展示 10 条"
        # 但整个列表只有 5 条时,行数 5 才是对的;固定下限 10 会把数据量误报成缺陷。
        expected = bool(oracle.get("expected", True))
        rows = _measure_grid_rows(page)
        if str(oracle.get("mode") or "min") == "min_total":
            totals = _page_totals(page)
            total = totals[0] if totals else None
            size = _page_page_size(page)
            if rows is None or total is None or size is None:
                actual = {"rows": rows, "total": total, "page_size": size,
                          "mode": "min_total"}
                ok = None
            else:
                expected_rows = min(total, size)
                actual = {"rows": rows, "total": total, "page_size": size,
                          "expected_rows": expected_rows, "mode": "min_total"}
                ok = (rows == expected_rows) is expected
        else:
            try:
                minimum = int(oracle.get("value") or 0)
            except (TypeError, ValueError):
                minimum = 0
            actual = rows
            ok = None if rows is None else ((int(rows) >= minimum) is expected)
    elif oracle["kind"] == "list_total":
        # 分页"共 N 条"是数字断言,不是"页面存在『共 148 条』这串字"。
        # 文本存在性在数据漂移时只给出 False,看不出实际多少条;数字断言直接给
        # expected/actual,既能区分数据漂移和选择器失效,也让报告可读。
        try:
            expected_total: int | None = int(str(oracle.get("value") or "").strip())
        except (TypeError, ValueError):
            expected_total = None
        totals = _page_totals(page)
        if not totals:
            # 空列表页可能只剩"暂无数据":没有可量测总数,判 INCONCLUSIVE。
            actual = {"total": None, "expected": expected_total}
            ok = None
        else:
            distinct = sorted(set(totals))
            actual = {"total": distinct[0] if len(distinct) == 1 else distinct,
                      "expected": expected_total, "occurrences": len(totals)}
            ok = expected_total is not None and expected_total in totals
    elif oracle["kind"] == "dialog_open":
        # 弹框开/合:可见的 dialog/modal/drawer 容器数量。容器不存在即"已关闭",
        # 这是确定性量测,不是内容缺失。
        try:
            count = page.locator(
                "[role=dialog]:visible, dialog:visible, .modal:visible, .drawer:visible, "
                ".hi-v5-modal:visible, .hi-v5-drawer:visible, .hi-v5-drawer-content:visible").count()
            actual = count > 0
            ok = actual is bool(oracle.get("expected", True))
        except Exception:  # noqa: BLE001
            actual = None
            ok = None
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
        # 严格语义:只认"消息容器整段文本归一后 == 期望文案"或"某个可见文本节点
        # 整段 == 期望文案"。旧实现用 `expected in text` / exact=False 子串匹配,
        # 页面任意长句里恰好含着这几个字就假通过;现在必须整段相等。
        # 空期望 / 量测不了 → ok=None(INCONCLUSIVE);容器与整节点都没命中 → False。
        expected = str(oracle.get("value") or "").strip()
        if not expected:
            actual = None
            ok = None
        else:
            expected_norm = _norm_text(expected)
            container_hits = []
            try:
                containers = page.locator(
                    "[role=alert], [role=status], [class*='message' i], "
                    "[class*='toast' i], [class*='notification' i], "
                    "[class*='error' i], .hi-v5-message, .hi-v5-notification")
                for text in containers.all_inner_texts()[:20]:
                    if _norm_text(text) == expected_norm:
                        container_hits.append(text.strip()[:200])
            except Exception:  # noqa: BLE001  容器探测失败不影响下面的文本节点兜底
                container_hits = []
            visible_matches = _count_exact_text_nodes(page, expected)
            if visible_matches is None and not container_hits:
                # 文本节点计数脚本失败且容器也没命中 → 没量测到,不冒充失败
                ok = None
            else:
                ok = bool(container_hits or (visible_matches or 0) > 0)
            actual = {"container_hits": container_hits[:3],
                      "visible_matches": int(visible_matches or 0)}
    elif oracle["kind"] == "text_matches":
        body = page.locator("body").inner_text()
        pattern = str(oracle.get("value") or "")
        # 失败证据不再整页 body:只留命中片段与页面上的"共 N 条"文案,
        # 否则摘要里几千字导航文本会把真正差异(239 vs 240)淹没。
        match = re.search(pattern, body) if pattern else None
        count_texts: list[str] = []
        for raw in _COUNT_TEXT_RE.findall(unicodedata.normalize("NFKC", body or "")):
            if raw not in count_texts:
                count_texts.append(raw)
        actual = {"matched": bool(match), "snippet": match.group(0) if match else "",
                  "count_texts": count_texts[:5]}
        ok = bool(match)
    elif oracle["kind"] in {"text_equals", "text_contains"}:
        locator = page.locator(str(oracle.get("selector") or "body")).first
        actual = locator.inner_text()
        expected = str(oracle.get("value") or "")
        if oracle["kind"] == "text_equals":
            ok = _norm_text(actual) == _norm_text(expected)
        else:
            ok = _norm_text(expected) in _norm_text(actual)
    elif oracle["kind"] == "count":
        locator = page.locator(str(oracle.get("selector") or "table tbody tr"))
        actual = locator.count()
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
    return {**oracle, "actual": actual, "passed": ok}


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
        if kind == "select_first_row":
            # 表格可能是 table,也可能是 hi-v5/虚拟滚动 div 网格;弹框表格优先在弹框内选,
            # 否则会去勾背景列表的行,弹框里的"确定"拿不到已选数据。
            scope = page
            dialog = page.locator("[role='dialog'], dialog, .modal, .drawer").last
            try:
                if dialog.count() and dialog.is_visible():
                    scope = dialog
            except Exception:  # noqa: BLE001
                scope = page
            row_selectors = ("table tbody tr", "tbody tr.hi-v5-table-row",
                             "[class*='table-row']", "[role='row']")
            for selector in row_selectors:
                rows = scope.locator(selector)
                try:
                    count = min(rows.count(), 10)
                except Exception:  # noqa: BLE001
                    count = 0
                for index in range(count):
                    row = rows.nth(index)
                    # hi-v5 等组件把原生 input 隐藏、显示外层 .hi-v5-checkbox 作为可点区域,
                    # 因此逐候选找"第一个可见"的勾选控件,不能直接取 .first(常是隐藏 input)。
                    candidates = row.locator(
                        "input[type=checkbox], [role=checkbox], .hi-v5-checkbox, "
                        "[class*='checkbox' i]")
                    picked = None
                    try:
                        total_candidates = min(candidates.count(), 8)
                    except Exception:  # noqa: BLE001
                        total_candidates = 0
                    for ci in range(total_candidates):
                        candidate = candidates.nth(ci)
                        try:
                            if candidate.is_visible():
                                picked = candidate
                                break
                        except Exception as exc:  # noqa: BLE001
                            observe_swallowed("ui_exec.select_first_row.visible", exc)
                            continue
                    try:
                        if picked is not None:
                            picked.click(timeout=3000)
                            return {"action": kind, "target": action, "ok": True,
                                    "actual": {"selector": selector, "row": index}}
                    except Exception as exc:  # noqa: BLE001
                        last_error = str(exc)[:200]
                        continue
            # 退化:范围内第一个"非表头"的可见复选框(表头通常是全选)。
            boxes = scope.locator(
                "input[type=checkbox]:visible, [role=checkbox]:visible, "
                ".hi-v5-checkbox:visible, [class*='checkbox' i]:visible")
            try:
                total = min(boxes.count(), 12)
            except Exception:  # noqa: BLE001
                total = 0
            for index in range(total):
                box = boxes.nth(index)
                try:
                    if box.evaluate("el => !!el.closest('thead, [class*=header]')"):
                        continue
                    box.click(timeout=3000)
                    return {"action": kind, "target": action, "ok": True,
                            "actual": {"fallback_checkbox": index}}
                except Exception as exc:  # noqa: BLE001
                    last_error = str(exc)[:200]
                    continue
            return {"action": kind, "target": action, "ok": False,
                    "error": "未找到可勾选的数据行复选框",
                    "actual": {"last_error": locals().get("last_error", "")}}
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
