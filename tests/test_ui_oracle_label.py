"""Label binding for compiled field oracles, checked without a browser.

Compiled cases carry the field name as written in the prose ("估算名称"),
but the DOM label usually renders as "估算名称：" or sits inside a form-item
wrapper. Binding must tolerate those decorations while still refusing to
invent a value when the field is not actually on the page.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.ui_test import _evaluate_oracle, _label_locator


class Node:
    """Minimal Playwright locator stand-in."""

    def __init__(self, text="", value=None, count=1, children=None):
        self.text = text
        self.value = value
        self._count = count
        self.children = children or {}
        self.first = self

    def count(self):
        return self._count

    def is_visible(self):
        return self._count > 0

    def inner_text(self, timeout=None):
        return self.text

    def input_value(self):
        return self.value

    def locator(self, selector):
        return self.children.get(selector, Node(count=0))


class Page:
    def __init__(self, exact=None, loose=None, containers=None):
        self.exact = exact if exact is not None else Node(count=0)
        self.loose = loose if loose is not None else Node(count=0)
        self.containers = containers if containers is not None else Node(count=0)

    def get_by_text(self, text, exact=True):
        return self.exact if exact else self.loose

    def locator(self, selector):
        return self.containers


def label_node(text, scope):
    return Node(text=text, children={
        "xpath=ancestor-or-self::*[self::label or self::td or self::th or self::div][1]": scope,
    })


def scope_with_value(value):
    control = Node(value=value)
    return Node(children={"input, textarea, select": control})


def test_label_locator_tolerates_trailing_colon():
    page = Page(containers=Node(count=0))

    class ContainerList(Node):
        def __init__(self, nodes):
            super().__init__(count=len(nodes))
            self.nodes = nodes

        def nth(self, index):
            return self.nodes[index]

    colon_label = label_node("估算名称：", Node(count=0))
    page.containers = ContainerList([colon_label])
    assert _label_locator(page, "估算名称") is colon_label


def test_field_value_equals_binds_decorated_label():
    page = Page(containers=Node(count=0))

    class ContainerList(Node):
        def __init__(self, nodes):
            super().__init__(count=len(nodes))
            self.nodes = nodes

        def nth(self, index):
            return self.nodes[index]

    page.containers = ContainerList([label_node("估算名称：", scope_with_value("测试"))])
    result = _evaluate_oracle(page, {
        "kind": "field_value_equals", "value": "估算名称", "expected": "测试",
    })
    assert result["passed"] is True, result


def test_field_value_equals_missing_field_is_inconclusive():
    page = Page(containers=Node(count=0))
    result = _evaluate_oracle(page, {
        "kind": "field_value_equals", "value": "估算名称", "expected": "测试",
    })
    assert result["passed"] is None, result


class SizePage:
    """只渲染一段分页文案的页面替身。"""

    def __init__(self, text):
        self.text = text

    def get_by_text(self, target, exact=True):
        hit = bool(target.search(self.text)) if hasattr(target, "search") else target in self.text
        return Node(count=1 if hit else 0)


def test_page_size_tolerates_missing_space():
    result = _evaluate_oracle(SizePage("10条/页"), {
        "kind": "page_size", "value": "10", "expected": True,
    })
    assert result["passed"] is True, result


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("ALL PASS")


if __name__ == "__main__":
    main()
