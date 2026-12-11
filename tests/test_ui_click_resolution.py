"""点击目标解析:用例写「搜索」、站点按钮叫「查询」时,按可配置同义词落地,
且全程用归一文本匹配(DOM 插入空格/全半角不影响)。WS-144 TC02 真机证据。"""
from __future__ import annotations

from core.ui_exec import resolve_click_label


def test_synonym_maps_search_to_query_button():
    assert resolve_click_label("搜索", "查询 重置 展开") == "查询"


def test_verbatim_label_wins_over_synonym():
    assert resolve_click_label("搜索", "搜索 查询") == "搜索"


def test_matching_is_whitespace_and_width_normalized():
    assert resolve_click_label("查询", "查 询\n重置") == "查询"


def test_unresolvable_label_returns_none():
    assert resolve_click_label("导出", "查询 重置") is None
    assert resolve_click_label("", "查询") is None
    assert resolve_click_label("查询", "") is None
