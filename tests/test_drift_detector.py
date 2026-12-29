"""Phase 3 三.1:core/drift_detector —— 基线 vs 当前 DOM 差异 → 受影响资产 + 修复候选草稿。"""
from __future__ import annotations

import json

import pytest

from core import dom_snapshot as ds
from core import drift_detector as dd


def _element(tag, *, attrs=None, text="", path="div>button", rect=None, role="", label="",
             visible=True):
    return {
        "tag": tag,
        "attrs": dict(attrs or {}),
        "text": text,
        "path": path,
        "rect": dict(rect or {"x": 0, "y": 0, "width": 10, "height": 10}),
        "role": role,
        "label": label,
        "visible": visible,
    }


BASE = [
    _element("button", attrs={"data-testid": "create"}, text="新建", path="div.toolbar>button"),
    _element("button", attrs={"id": "save"}, text="保存", path="div.toolbar>button:nth-of-type(2)"),
    _element("input", attrs={"id": "name", "name": "name"}, path="form>input", label="名称"),
    _element("span", attrs={"class": "total"}, text="共 10 条", path="div>span"),
]

ASSETS = [
    {"asset_id": "fixture:create", "kind": "fixture",
     "selectors": ['[data-testid="create"]'], "texts": ["新建"]},
    {"asset_id": "oracle:total", "kind": "oracle",
     "selectors": [], "texts": ["共 10 条"]},
    {"asset_id": "fixture:save", "kind": "fixture",
     "selectors": ["#save"], "texts": ["保存"]},
]


def _snapshot(elements, url="/orders/list", page="list"):
    return ds.build_dom_snapshot(elements, page=page, url=url, version="v1")


def test_identical_snapshots_report_no_drift():
    report = dd.detect_drift(_snapshot(BASE), _snapshot(BASE), assets=ASSETS)
    assert report["changes"] == []
    assert report["impacted_assets"] == []
    assert report["severity"] == "none"
    assert report["repair_candidates"] == []
    assert report["baseline_id"] and report["current_id"]


def test_selector_change_is_detected_with_from_to_and_repair_draft():
    current = [dict(item) for item in BASE]
    current[0] = _element("button", attrs={"data-testid": "create-v2"}, text="新建",
                          path="div.toolbar>button")
    report = dd.detect_drift(_snapshot(BASE), _snapshot(current), assets=ASSETS)
    kinds = [change["type"] for change in report["changes"]]
    assert "selector_changed" in kinds
    change = next(c for c in report["changes"] if c["type"] == "selector_changed")
    assert change["from"] == '[data-testid="create"]'
    assert change["to"] == '[data-testid="create-v2"]'
    assert "fixture:create" in report["impacted_assets"]
    candidate = next(c for c in report["repair_candidates"] if c["asset"] == "fixture:create")
    assert candidate["change"] == "selector_replace"
    assert candidate["from"] == '[data-testid="create"]'
    assert candidate["to"] == '[data-testid="create-v2"]'
    assert candidate["status"] == "draft"
    assert 0.0 < candidate["confidence"] <= 1.0


def test_text_change_impact_is_tracked_without_selector_repair():
    current = [dict(item) for item in BASE]
    current[3] = _element("span", attrs={"class": "total"}, text="共 20 条", path="div>span")
    report = dd.detect_drift(_snapshot(BASE), _snapshot(current), assets=ASSETS)
    change = next(c for c in report["changes"] if c["type"] == "text_changed")
    assert change["from"] == "共 10 条"
    assert change["to"] == "共 20 条"
    assert "oracle:total" in report["impacted_assets"]
    assert all(candidate["asset"] != "oracle:total" or candidate["change"] != "selector_replace"
               for candidate in report["repair_candidates"])


def test_removed_and_added_elements_are_reported():
    current = [item for item in BASE if item["attrs"].get("id") != "save"]
    current.append(_element("button", attrs={"data-testid": "export"}, text="导出",
                            path="div.toolbar>button:nth-of-type(3)"))
    report = dd.detect_drift(_snapshot(BASE), _snapshot(current), assets=ASSETS)
    types = {change["type"] for change in report["changes"]}
    assert "removed" in types and "added" in types
    assert "fixture:save" in report["impacted_assets"]
    assert report["severity"] in {"major", "critical"}


def test_structure_move_and_style_change_are_detected():
    current = [dict(item) for item in BASE]
    current[1] = _element("button", attrs={"id": "save", "class": "btn-danger"}, text="保存",
                          path="footer>button")
    report = dd.detect_drift(_snapshot(BASE), _snapshot(current), assets=ASSETS)
    types = {change["type"] for change in report["changes"]}
    assert "structure_moved" in types
    assert "style_changed" in types


def test_route_change_is_reported_at_page_level():
    report = dd.detect_drift(_snapshot(BASE, url="/orders/list"),
                             _snapshot(BASE, url="/orders/manage"), assets=ASSETS)
    change = next(c for c in report["changes"] if c["type"] == "route_changed")
    assert change["from"] == "/orders/list"
    assert change["to"] == "/orders/manage"
    assert report["severity"] == "critical"


def test_page_drift_rate_is_ratio_of_changed_elements():
    current = [dict(item) for item in BASE]
    current[3] = _element("span", attrs={"class": "total"}, text="共 20 条", path="div>span")
    report = dd.detect_drift(_snapshot(BASE), _snapshot(current), assets=ASSETS)
    assert report["drift_rate"] == pytest.approx(1 / 4, abs=1e-4)
    assert 0.0 <= report["drift_rate"] <= 1.0


def test_unrelated_asset_is_not_impacted():
    current = [dict(item) for item in BASE]
    current[0] = _element("button", attrs={"data-testid": "create-v2"}, text="新建",
                          path="div.toolbar>button")
    report = dd.detect_drift(_snapshot(BASE), _snapshot(current), assets=ASSETS)
    assert "fixture:save" not in report["impacted_assets"]
    assert "oracle:total" not in report["impacted_assets"]


def test_report_is_json_serializable_and_readable():
    current = [dict(item) for item in BASE]
    current[0] = _element("button", attrs={"data-testid": "create-v2"}, text="新建",
                          path="div.toolbar>button")
    report = dd.detect_drift(_snapshot(BASE), _snapshot(current), assets=ASSETS)
    payload = json.dumps(report, ensure_ascii=False)
    assert "selector_changed" in payload
    assert dd.render_report(report).strip()
    assert "selector_changed" in dd.render_report(report)


def test_detect_drift_rejects_non_snapshot_inputs():
    with pytest.raises(ValueError):
        dd.detect_drift({"elements": []}, _snapshot(BASE))
