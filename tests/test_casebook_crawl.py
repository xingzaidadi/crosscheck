# -*- coding: utf-8 -*-
"""页面采集：虚拟滚动表格的表头合并。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.casebook_crawl import _merge_indexed_headers  # noqa: E402


def test_merge_indexed_headers_keeps_column_index_order():
    parts = [
        {"0": "供应商名称", "1": "供应商编码"},
        {"1": "供应商编码", "2": "供应商风险等级"},
        {"2": "供应商风险等级", "3": "风险事件"},
    ]
    assert _merge_indexed_headers(parts) == [
        "供应商名称", "供应商编码", "供应商风险等级", "风险事件"]


def test_merge_indexed_headers_skips_duplicates_and_bad_values():
    parts = [
        {"0": "A", "x": "忽略", "2": ""},
        {"0": "A2", "1": "B", "3": None},
    ]
    assert _merge_indexed_headers(parts) == ["A", "B"]


def test_merge_indexed_headers_empty():
    assert _merge_indexed_headers([]) == []
    assert _merge_indexed_headers([None, {}]) == []
