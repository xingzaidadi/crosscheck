"""Phase 3 三.1:core/dom_snapshot —— 可见元素树快照 + 多策略选择器候选 + 按版本存基线。"""
from __future__ import annotations

import json

import pytest

from core import dom_snapshot as ds


ELEMENTS = [
    {
        "tag": "button",
        "attrs": {"data-testid": "create", "class": "btn primary"},
        "text": "新建",
        "path": "div.toolbar>button:nth-of-type(1)",
        "rect": {"x": 10, "y": 20, "width": 80, "height": 32},
        "role": "button",
        "label": "新建",
        "visible": True,
    },
    {
        "tag": "input",
        "attrs": {"id": "name", "name": "name", "placeholder": "请输入名称"},
        "text": "",
        "path": "form>div:nth-of-type(1)>input",
        "rect": {"x": 10, "y": 60, "width": 200, "height": 32},
        "role": "textbox",
        "label": "名称",
        "visible": True,
    },
    {
        "tag": "span",
        "attrs": {"class": "hidden"},
        "text": "不可见",
        "path": "div>span",
        "rect": {"x": 0, "y": 0, "width": 0, "height": 0},
        "role": "",
        "label": "",
        "visible": False,
    },
]


def test_build_snapshot_keeps_only_visible_elements():
    snapshot = ds.build_dom_snapshot(ELEMENTS, page="list", url="https://demo.test/orders/list")
    tags = [item["tag"] for item in snapshot["elements"]]
    assert tags == ["button", "input"], snapshot["elements"]
    assert snapshot["schema_version"] == ds.SCHEMA_VERSION
    assert snapshot["page"] == "list"
    assert snapshot["route"] == "/orders/list"
    assert snapshot["element_count"] == 2


def test_selector_candidates_are_ordered_by_stability_with_confidence():
    snapshot = ds.build_dom_snapshot(ELEMENTS, page="list", url="/orders/list")
    button = snapshot["elements"][0]
    strategies = [item["strategy"] for item in button["selectors"]]
    assert strategies[0] == "data-testid"
    assert strategies == [item["strategy"] for item in
                          sorted(button["selectors"], key=lambda i: -i["confidence"])]
    assert button["selectors"][0]["selector"] == '[data-testid="create"]'
    assert all(0.0 < item["confidence"] <= 1.0 for item in button["selectors"])
    assert button["primary_selector"] == button["selectors"][0]["selector"]


def test_selector_candidates_fall_back_to_text_then_path():
    plain = {"tag": "button", "attrs": {"class": "x"}, "text": "保存",
             "path": "div>button", "visible": True}
    snapshot = ds.build_dom_snapshot([plain], page="p", url="/p")
    strategies = [item["strategy"] for item in snapshot["elements"][0]["selectors"]]
    assert "text" in strategies
    assert strategies[-1] == "css-path"
    assert snapshot["elements"][0]["selectors"][-1]["selector"] == "div>button"


def test_snapshot_is_deterministic_and_fingerprinted():
    first = ds.build_dom_snapshot(ELEMENTS, page="list", url="/orders/list", version="v1")
    second = ds.build_dom_snapshot(ELEMENTS, page="list", url="/orders/list", version="v1")
    assert first == second
    assert first["fingerprint"] and first["fingerprint"] == second["fingerprint"]
    assert first["version"] == "v1"


def test_fingerprint_changes_when_element_changes():
    base = ds.build_dom_snapshot(ELEMENTS, page="list", url="/orders/list")
    changed = [dict(item) for item in ELEMENTS]
    changed[0] = {**changed[0], "attrs": {"data-testid": "create-v2", "class": "btn primary"}}
    other = ds.build_dom_snapshot(changed, page="list", url="/orders/list")
    assert other["fingerprint"] != base["fingerprint"]


def test_save_and_load_baseline_roundtrip(tmp_path):
    snapshot = ds.build_dom_snapshot(ELEMENTS, page="list", url="/orders/list", version="v1")
    path = ds.save_baseline(tmp_path, snapshot)
    assert path.name.endswith(".json")
    loaded = ds.load_baseline(path)
    assert loaded == snapshot
    latest = ds.latest_baseline(tmp_path, page="list")
    assert latest is not None and latest["fingerprint"] == snapshot["fingerprint"]


def test_load_baseline_rejects_broken_file(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        ds.load_baseline(path)


def test_element_index_maps_identity_keys_to_elements():
    snapshot = ds.build_dom_snapshot(ELEMENTS, page="list", url="/orders/list")
    index = ds.element_index(snapshot)
    assert any("新建" in json.dumps(value, ensure_ascii=False) for value in index.values())
    assert len(index) == snapshot["element_count"]
