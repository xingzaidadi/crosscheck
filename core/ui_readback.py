"""输入动作回读:执行后核对控件最终值,防止「点了就算成功」的假成功。

`ui_actions.replay` 过去只要动作不抛异常就记 ok=True;下拉点偏了、级联没生效、
网格没落值都看不出来。这里给每个输入类动作补一次**回读校验**:

* verified     控件最终值可读,且与期望一致
* mismatch     控件最终值可读,但与期望不一致 → 调用方应判 FAIL
* unverifiable 控件本身不暴露可读值(自定义组件只回填隐藏域等) → 诚实标记,
               不伪造通过,也不误判失败

约定:回读只做"尽力而为"的只读探测,任何异常都归入 unverifiable;
出现可读的明确不一致才归入 mismatch。
"""
from __future__ import annotations

import re
from pathlib import Path

from core.discovery.fields import DEFAULT_UI
from core.observability import observe_swallowed
from core.ui_heal import resolve_input

VERIFIED = "verified"
MISMATCH = "mismatch"
UNVERIFIABLE = "unverifiable"

# 需要回读的动作;其余动作(click/hover/wait 等)没有可回读的控件值
READBACK_ACTIONS = {
    "text", "number", "textarea", "fill", "select", "search_select", "cascader",
    "date", "radio", "grid_cell", "upload", "check", "uncheck",
}


def _norm(text: object) -> str:
    """去首尾空白、折叠内部空白、去千分位逗号,便于比较展示值与写入值。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)


def _digits(text: object) -> str:
    return re.sub(r"\D", "", str(text or ""))


def _item(page, label: str, ui: dict):
    return page.locator(ui["form_item"]).filter(has_text=label).first


def _hidden_values(page, label: str, ui: dict) -> list[str]:
    """自定义组件常把真实值回填到隐藏域 / data-value,而触发器文本不可读。

    这些值是组件自己写的当前值,可作为「已生效」的证据;但它们也可能是内部编码,
    所以只用于**正向佐证**(命中期望值才算 verified),不单独判失败。
    """
    values: list[str] = []
    if not str(label or "").strip():
        return values
    items = page.locator(ui["form_item"]).filter(has_text=label)
    for index in range(min(items.count(), 3)):
        item = items.nth(index)
        for loc in (item.locator('input[type="hidden"]'), item.locator("[data-value]")):
            try:
                for i in range(min(loc.count(), 6)):
                    node = loc.nth(i)
                    raw = node.evaluate(
                        "el => String((el.value !== undefined && el.value !== null"
                        " ? el.value : '') || el.getAttribute('data-value') || '')")
                    if str(raw or "").strip():
                        values.append(str(raw).strip())
            except Exception as exc:  # noqa: BLE001  某一类探测不可读就跳过
                observe_swallowed("ui_readback.hidden_values", exc)
                continue
    return list(dict.fromkeys(values))


def _visible_item_text(page, label: str, ui: dict) -> str:
    """表单项(含隐藏副本)里取第一个可见容器的文本,拼成一段供包含式比较。"""
    items = page.locator(ui["form_item"]).filter(has_text=label)
    for index in range(items.count()):
        item = items.nth(index)
        try:
            if item.is_visible():
                return item.inner_text(timeout=1500)
        except Exception as exc:  # noqa: BLE001  探测失败换下一个,但记账
            observe_swallowed("ui_readback.item_text", exc)
            continue
    return ""


def _compare_input_value(expected: str, got: str) -> str:
    """input 值比较:常规字段要求规范化后严格相等;日期允许格式差异(只比数字)。"""
    exp, act = _norm(expected), _norm(got)
    if exp == act:
        return VERIFIED
    exp_d, act_d = _digits(expected), _digits(got)
    if re.fullmatch(r"[\d\-/.:年月日时分秒 ]+", exp) and exp_d and exp_d == act_d:
        return VERIFIED      # 2026-11-20 vs 2026/11/20 这类等价格式
    return MISMATCH


def _read_input(page, action, ui, llm_resolver):
    label = str(action.get("label") or "")
    if action.get("action") == "fill" and not label:
        if action.get("placeholder"):
            loc = page.get_by_placeholder(str(action["placeholder"]), exact=False).first
        else:
            loc = page.locator(str(action.get("selector"))).first
    else:
        loc, _strat = resolve_input(page, label, ui, llm_resolver)
        if loc is None:
            return UNVERIFIABLE, ""
    return VERIFIED, loc.input_value(timeout=2000)


def _read_select(page, action, ui):
    label = str(action.get("label") or "")
    it = _item(page, label, ui)
    native = it.locator("select")
    if native.count():
        got = native.first.evaluate(
            "el => el.selectedIndex >= 0 ? (el.options[el.selectedIndex].textContent || el.value) : ''")
        return VERIFIED, str(got or "")
    # 自定义下拉:触发器(或表单项)可见文本里应包含选中项文案
    text = _visible_item_text(page, label, ui)
    if not text.strip():
        return UNVERIFIABLE, ""
    return VERIFIED, text


def _read_search_select(page, action, ui):
    label = str(action.get("label") or "")
    value = str(action.get("value") or "")
    if not value:
        return UNVERIFIABLE, ""      # 按 index 选择的无法用文本比对
    parts = []
    # 触发器常见于 placeholder / role=mock-input / picker;都取可见文本拼接
    for loc in (
        page.locator(f'[placeholder*="{label}"]'),
        page.locator(f'[role=mock-input]:has-text("{label}")'),
        page.locator(ui["form_item"]).filter(has_text=label),
    ):
        try:
            for index in range(min(loc.count(), 3)):
                node = loc.nth(index)
                if node.is_visible():
                    parts.append(node.inner_text(timeout=1200))
                    if node.evaluate("el => el.value !== undefined"):
                        parts.append(node.evaluate("el => el.value || ''"))
        except Exception as exc:  # noqa: BLE001  某类定位不可读就跳过,但记账
            observe_swallowed("ui_readback.search_select", exc)
            continue
    text = " ".join(parts)
    if not text.strip():
        return UNVERIFIABLE, ""
    return VERIFIED, text


def _read_cascader(page, action, ui):
    path = [str(seg) for seg in (action.get("path") or [])]
    if not path:
        return UNVERIFIABLE, ""
    label = str(action.get("label") or "")
    text = _visible_item_text(page, label, ui)
    if not text.strip():
        return UNVERIFIABLE, ""
    # 触发器常只展示末级或完整路径;要求至少末级可见,否则视为没选中
    if _norm(path[-1]) not in _norm(text):
        return MISMATCH, text
    return VERIFIED, text


def _read_radio(page, action, ui):
    label = str(action.get("label") or "")
    value = str(action.get("value") or "")
    items = page.locator(ui["form_item"]).filter(has_text=label)
    for index in range(items.count()):
        item = items.nth(index)
        try:
            if not item.is_visible():
                continue
        except Exception as exc:  # noqa: BLE001  探测失败换下一个,但记账
            observe_swallowed("ui_readback.radio_visible", exc)
            continue
        # <label>文案 + input[type=radio] 的结构
        option = item.locator("label").filter(has_text=value).first
        radio = option.locator("input[type=radio]") if option.count() else None
        if radio is not None and radio.count():
            return VERIFIED, "checked" if radio.first.is_checked() else "unchecked"
        checked = item.locator(f'[aria-checked="true"]:has-text("{value}"), '
                               f'[class*="checked"]:has-text("{value}")')
        if checked.count():
            return VERIFIED, "checked"
        option = item.get_by_text(value, exact=True).first
        if option.count():
            # 文案存在但找不到可判定 checked 的载体 → 不可读,不臆断
            return UNVERIFIABLE, option.inner_text(timeout=1200)
    return UNVERIFIABLE, ""


def _read_grid_cell(page, action):
    column = str(action.get("column") or "")
    value = str(action.get("value") or "")
    table = page.locator("table").first
    headers = table.locator("thead th")
    col_idx = None
    for i in range(headers.count()):
        if (headers.nth(i).inner_text() or "").strip() == column:
            col_idx = i
            break
    if col_idx is None:
        return MISMATCH, f"column {column!r} not found"
    cell = table.locator("tbody tr").nth(int(action.get("row", 0) or 0)).locator("td").nth(col_idx)
    editors = cell.locator("input, textarea")
    if editors.count():
        return VERIFIED, editors.first.input_value(timeout=1500)
    try:
        focused = page.locator("input:focus, textarea:focus").first
        if focused.count():
            return VERIFIED, focused.input_value(timeout=1000)
    except Exception as exc:  # noqa: BLE001  没有聚焦编辑器就回读单元格文本
        observe_swallowed("ui_readback.grid_focus", exc)
    return VERIFIED, cell.inner_text(timeout=1500)


def _read_upload(page, action, ui):
    label = str(action.get("label") or "")
    if action.get("selector"):
        loc = page.locator(str(action["selector"])).first
    elif label:
        loc = _item(page, label, ui).locator('input[type="file"]').first
    else:
        loc = page.locator('input[type="file"]').first
    got = loc.evaluate("el => el.files && el.files.length ? el.files[0].name : ''")
    expected = Path(str(action.get("path") or "")).name
    return VERIFIED, str(got or ""), expected


def readback(page, action: dict, ui: dict | None = None, llm_resolver=None):
    """回读一次输入动作的最终值,返回 (status, got)。

    只读探测;任何异常不抛出,归入 unverifiable。调用方拿到 mismatch 时应判 FAIL。
    """
    ui = ui or DEFAULT_UI
    act = str(action.get("action") or "text")
    try:
        if act in ("text", "number", "textarea", "fill", "date"):
            status, got = _read_input(page, action, ui, llm_resolver)
            if status != VERIFIED:
                return status, got
            expected = str(action.get("value", ""))
            return _compare_input_value(expected, got), got
        if act == "select":
            label = str(action.get("label") or "")
            expect = _norm(action.get("value"))
            status, got = _read_select(page, action, ui)
            if status == VERIFIED and expect in _norm(got):
                return VERIFIED, got
            hidden = _hidden_values(page, label, ui)
            if expect and any(expect in _norm(value) for value in hidden):
                return VERIFIED, " ".join([got, *hidden]).strip()
            if status == UNVERIFIABLE and not hidden:
                return UNVERIFIABLE, ""
            return MISMATCH, got or " | ".join(hidden)
        if act == "search_select":
            label = str(action.get("label") or "")
            expect = _norm(action.get("value"))
            status, got = _read_search_select(page, action, ui)
            if status == VERIFIED and expect in _norm(got):
                return VERIFIED, got
            hidden = _hidden_values(page, label, ui)
            if expect and any(expect in _norm(value) for value in hidden):
                return VERIFIED, " ".join([got, *hidden]).strip()
            if status == VERIFIED:
                return MISMATCH, got
            return status, got
        if act == "cascader":
            label = str(action.get("label") or "")
            path = [str(seg) for seg in (action.get("path") or [])]
            status, got = _read_cascader(page, action, ui)
            if status == VERIFIED or not path:
                return status, got
            hidden = _hidden_values(page, label, ui)
            leaf = _norm(path[-1])
            if leaf and any(leaf in _norm(value) for value in hidden):
                return VERIFIED, " ".join([got, *hidden]).strip()
            return status, got
        if act == "radio":
            label = str(action.get("label") or "")
            value = _norm(action.get("value"))
            status, got = _read_radio(page, action, ui)
            if status == VERIFIED:
                return (VERIFIED if got == "checked" else MISMATCH), got
            hidden = _hidden_values(page, label, ui)
            if value and any(value == _norm(item) for item in hidden):
                return VERIFIED, " | ".join(hidden)
            return status, got
        if act == "grid_cell":
            status, got = _read_grid_cell(page, action)
            if status != VERIFIED:
                return status, got
            return (VERIFIED if _norm(action.get("value")) in _norm(got) else MISMATCH), got
        if act == "upload":
            status, got, expected = _read_upload(page, action, ui)
            return (VERIFIED if got == expected else MISMATCH), got
        if act in ("check", "uncheck"):
            label = str(action.get("label") or "")
            loc, _strat = resolve_input(page, label, ui, llm_resolver)
            if loc is None:
                return UNVERIFIABLE, ""
            want = act == "check"
            return (VERIFIED if bool(loc.is_checked()) == want else MISMATCH), str(loc.is_checked())
    except Exception:  # noqa: BLE001  控件不可读:诚实标记,不伪造通过
        return UNVERIFIABLE, ""
    return UNVERIFIABLE, ""


def describe(action: dict) -> str:
    """给人看的期望值摘要,用于 mismatch 报错文案。"""
    act = str(action.get("action") or "")
    if act in ("cascader",):
        return " / ".join(str(seg) for seg in (action.get("path") or []))
    if act in ("upload",):
        return Path(str(action.get("path") or "")).name
    if act in ("check", "uncheck"):
        return "checked" if act == "check" else "unchecked"
    if act == "select" or act == "search_select":
        return str(action.get("value") or "")
    if act == "grid_cell":
        return f"{action.get('column')}={action.get('value')}"
    if act == "radio":
        return str(action.get("value") or "")
    return str(action.get("value", ""))
