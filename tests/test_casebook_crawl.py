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


# ── 接口清单 / 链接候选(采集时自动识别页面与接口的种子)───────────────
from scripts.casebook_crawl import (  # noqa: E402
    _api_inventory, _dedupe_apis, _page_candidates,
)


def test_dedupe_apis_by_method_path_status():
    items = [
        {"method": "post", "url": "https://x/api/list?a=1", "path": "/api/list", "status": 200},
        {"method": "POST", "url": "https://x/api/list?a=2", "path": "/api/list", "status": 200},
        {"method": "GET", "url": "https://x/api/dict", "path": "/api/dict", "status": 200},
    ]
    out = _dedupe_apis(items)
    assert [(a["method"], a["path"]) for a in out] == [("GET", "/api/dict"), ("POST", "/api/list")]
    assert out[0]["url"] == "https://x/api/dict"


def test_api_inventory_merges_pages_and_keeps_first_sample():
    model = {
        "PG01": {"apis": [{"method": "GET", "url": "https://x/api/a?p=1", "path": "/api/a", "status": 200}]},
        "PG02": {"apis": [{"method": "GET", "url": "https://x/api/a?p=2", "path": "/api/a", "status": 200},
                          {"method": "POST", "url": "https://x/api/b", "path": "/api/b", "status": 201}]},
    }
    out = _api_inventory(model)
    assert [(a["method"], a["path"], a["page_id"]) for a in out] == [
        ("GET", "/api/a", "PG01"), ("POST", "/api/b", "PG02")]


def test_page_candidates_dedupes_across_pages():
    model = {
        "PG01": {"links": [{"href": "/x/new", "text": "新建"}, {"href": "/x/list", "text": "列表"}]},
        "PG02": {"links": [{"href": "/x/new", "text": "新建"}]},
    }
    out = _page_candidates(model)
    assert [c["href"] for c in out] == ["/x/new", "/x/list"]
    assert out[0]["from_page"] == "PG01"


# ── 菜单接口 → 页面地图 ──────────────────────────────────────────────
from scripts.casebook_crawl import _extract_menu_routes  # noqa: E402


def test_extract_menu_routes_walks_tree_and_dedupes():
    payload = {"code": 0, "data": [
        {"menuTitle": "首页", "menuRoute": "/home_purchase", "children": [
            {"menuTitle": "需求管理", "menuRoute": "/purchase/demand/management"},
        ]},
        {"menuTitle": "重复", "menuRoute": "/home_purchase"},
        {"menuTitle": "无路由"},
        {"menuRoute": "not-a-route"},
    ]}
    import json
    out = _extract_menu_routes(json.dumps(payload, ensure_ascii=False))
    assert out == [
        {"href": "/home_purchase", "text": "首页"},
        {"href": "/purchase/demand/management", "text": "需求管理"},
    ]


def test_extract_menu_routes_tolerates_bad_json():
    assert _extract_menu_routes("<html>login</html>") == []
    assert _extract_menu_routes("") == []
