"""Phase 3 三.1:core/ui_heal 接入 DOM 快照的多策略选择器候选(按置信度依次尝试)。"""
from __future__ import annotations

from core import dom_snapshot as ds
from core import ui_heal


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.first = self

    def count(self):
        return 1 if self.selector in self.page.visible else 0

    def wait_for(self, state=None, timeout=None):
        return None

    def filter(self, has_text=None):
        return FakeLocator(self.page, f"{self.selector}|has_text={has_text}")

    def locator(self, sub):
        return FakeLocator(self.page, f"{self.selector}|{sub}")

    def get_attribute(self, name):
        return None


class FakePage:
    def __init__(self, visible):
        self.visible = set(visible)
        self.url = "https://demo.test/orders/list"

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_placeholder(self, label, exact=False):
        return FakeLocator(self, f"placeholder:{label}")

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, f"text:{text}")


ELEMENT = {
    "tag": "input",
    "attrs": {"data-testid": "order-title", "id": "title", "name": "title"},
    "text": "",
    "path": "form>input",
    "visible": True,
}


def test_candidates_are_tried_in_confidence_order_and_report_strategy():
    candidates = ds.selector_candidates(ELEMENT)
    assert [item["strategy"] for item in candidates[:3]] == ["data-testid", "id", "name"]
    # data-testid 失效,回退到 id
    page = FakePage(["#title"])
    locator, strategy = ui_heal.resolve_input(page, "标题", selector="[data-testid=\"order-title\"]",
                                              candidates=candidates)
    assert locator is not None
    assert locator.selector == "#title"
    assert strategy == "candidate:id"


def test_candidates_skip_non_locator_prefixes_like_label_and_text():
    candidates = ds.selector_candidates(
        {"tag": "button", "attrs": {}, "text": "保存", "path": "div>button", "visible": True})
    strategies = [item["strategy"] for item in candidates]
    assert "text" in strategies and "css-path" in strategies
    page = FakePage(["div>button"])
    locator, strategy = ui_heal.resolve_input(page, "保存", candidates=candidates)
    assert locator is not None
    assert strategy == "candidate:css-path"


def test_candidates_all_miss_falls_back_to_label_strategies_or_none():
    candidates = ds.selector_candidates(ELEMENT)
    page = FakePage([])
    locator, strategy = ui_heal.resolve_input(page, "标题", candidates=candidates)
    assert locator is None and strategy == ""


def test_source_selector_still_wins_over_candidates():
    candidates = ds.selector_candidates(ELEMENT)
    page = FakePage(["[data-testid=\"order-title\"]", "#title"])
    locator, strategy = ui_heal.resolve_input(page, "标题", selector="[data-testid=\"order-title\"]",
                                              candidates=candidates)
    assert locator is not None
    assert strategy == "source-selector"


def test_candidates_without_selector_arg_work_like_legacy_call():
    page = FakePage(["#title"])
    locator, strategy = ui_heal.resolve_input(page, "标题")
    assert locator is None  # 无候选、无 selector、标签策略全不命中 → 返回未命中
    assert strategy == ""
