"""SQL 标识符收口:ident()/idents()/like_value() 的行为。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.sqlsafe import ident, idents, like_value  # noqa: E402


def test_plain_and_schema_qualified_identifiers_pass():
    assert ident("users") == "users"
    assert ident("public.orders") == "public.orders"
    assert ident("t_1$") == "t_1$"
    assert idents(["a", "b.c"]) == ["a", "b.c"]


@pytest.mark.parametrize("bad", [
    "users; DROP TABLE orders",
    "users --",
    "users/*x*/",
    "1users",
    "",
    "a b",
    "a.",
    ".a",
    None,
    123,
])
def test_unsafe_identifiers_are_rejected(bad):
    with pytest.raises(ValueError):
        ident(bad)


def test_label_shows_up_in_error_for_diagnostics():
    with pytest.raises(ValueError, match="cleanup table"):
        ident("x; drop", label="cleanup table")


def test_like_value_escapes_wildcards_and_escape_char():
    assert like_value("100%_ok!") == "100!%!_ok!!"
    assert like_value("plain") == "plain"
    assert like_value("a*b") == "a*b"
