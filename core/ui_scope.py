"""P5 定位健壮性：统一的作用域解析（dialog / form_item / table_row / dropdown）。

真实站点的组件库（hi-v5 等）把结构差异藏在不同容器里：弹框在 drawer/modal、
弹层挂在 body 末尾、表单标签与控件隔着 form-item、表格行有虚拟副本。动作回放
与断言共用这里的解析结果，避免各自维护一套易漂移的选择器。

定位不到一律返回 ``None``，由调用方决定 INCONCLUSIVE 或回退，绝不静默取全页。
"""
from __future__ import annotations

from typing import Any

from core.observability import observe_swallowed
from core.ui_exec import (
    _label_locator,
    _norm_text,
    _row_cells,
    _table_data_rows,
    _table_elements,
    _table_headers,
)

DIALOG_SELECTOR = (
    "[role=dialog], dialog, .hi-v5-modal, .hi-v5-modal__wrapper, "
    ".hi-v5-drawer, .hi-v5-drawer-content")

DROPDOWN_SELECTOR = (
    "[class*='picker__popper']:visible, [class*='select__dropdown']:visible, "
    ".fn-search-select-overlay:visible, [class*='popper']:visible, "
    "[role=listbox]:visible")


def _visible_nodes(locator) -> list[Any]:
    nodes = []
    try:
        count = locator.count()
    except Exception as exc:  # noqa: BLE001  探测失败按"没有可见节点"处理
        observe_swallowed("ui_scope._visible_nodes", exc)
        return nodes
    for index in range(count):
        node = locator.nth(index)
        try:
            if node.is_visible():
                nodes.append(node)
        except Exception as exc:  # noqa: BLE001  单个节点探测失败跳过
            observe_swallowed("ui_scope._visible_nodes", exc)
    return nodes


def dialog(page):
    """最后一个可见的弹框/抽屉容器；没有 → None（调用方回退 body）。"""
    visible = _visible_nodes(page.locator(DIALOG_SELECTOR))
    return visible[-1] if visible else None


def form_item(page, label: str):
    """按标签找最近的 form-item 容器；找不到容器时退化为标签本身；无标签 → None。"""
    label = str(label or "")
    if not label:
        return None
    label_locator = _label_locator(page, label)
    if not label_locator.count():
        return None
    container = label_locator.locator(
        "xpath=ancestor::*[contains(concat(' ', normalize-space(@class), ' '), '-form-item ')"
        " or contains(concat(' ', normalize-space(@class), ' '), ' form-item ')][1]")
    if container.count():
        return container.first
    return label_locator.first


def table_row(page, *, row_text: str = "", all_of: list[str] | tuple[str, ...] = (),
              columns: dict[str, str] | None = None, root=None):
    """在表格里找同时满足 行文本包含 / 多片段同列 / 列值精确 的数据行。

    ``columns`` 先按表头归一文本定位列号，再精确比对单元格；找不到返回 None。
    页面没有 table（div 虚拟网格）同样返回 None，由调用方判证据不足。
    """
    row_text_norm = _norm_text(row_text)
    fragments = [_norm_text(item) for item in all_of or () if _norm_text(item)]
    wanted = {_norm_text(name): _norm_text(value)
              for name, value in (columns or {}).items()}
    for table in _table_elements(root or page):
        headers = _table_headers(table)
        for row, text in _table_data_rows(table):
            if row_text_norm and row_text_norm not in text:
                continue
            if any(fragment not in text for fragment in fragments):
                continue
            cells: list[str] | None = None
            matched = True
            for name, value in wanted.items():
                if name not in headers:
                    matched = False
                    break
                if cells is None:
                    cells = _row_cells(row)
                index = headers.index(name)
                if index >= len(cells) or cells[index] != value:
                    matched = False
                    break
            if matched:
                return row
    return None


def dropdown(page):
    """最后一个可见的下拉/选择器弹层；没有 → None。"""
    visible = _visible_nodes(page.locator(DROPDOWN_SELECTOR))
    return visible[-1] if visible else None
