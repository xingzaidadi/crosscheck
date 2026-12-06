"""接口级差分:旧/新输出对比要稳定、可定位、可配置,不把噪声当差异。"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.differential import diff  # noqa: E402


def _kinds(result):
    return [item["kind"] for item in result["differences"]]


def test_identical_outputs_pass():
    payload = {"code": 0, "data": {"items": [{"id": 1, "name": "a"}]}}
    result = diff(payload, json.loads(json.dumps(payload)))
    assert result["passed"] is True
    assert result["differences"] == []
    assert result["counts"]["total"] == 0


def test_value_change_is_located_by_path():
    result = diff({"a": {"b": [10, 20]}}, {"a": {"b": [10, 21]}})
    assert result["passed"] is False
    assert result["differences"] == [
        {"path": "$.a.b[1]", "kind": "value_changed", "old": 20, "new": 21}
    ]


def test_missing_and_extra_keys_are_distinguished():
    result = diff({"a": 1, "b": 2}, {"a": 1, "c": 3})
    by_path = {item["path"]: item for item in result["differences"]}
    assert by_path["$.b"]["kind"] == "missing_in_new"
    assert by_path["$.c"]["kind"] == "missing_in_old"


def test_type_change_stops_recursion_and_does_not_confuse_bool_and_int():
    swapped = diff({"a": [1, 2]}, {"a": {"0": 1, "1": 2}})
    assert [item["kind"] for item in swapped["differences"]] == ["type_changed"]

    boolean = diff({"flag": True}, {"flag": 1})
    assert _kinds(boolean) == ["type_changed"]
    assert boolean["passed"] is False


def test_numeric_tolerance_absorbs_float_noise():
    strict = diff({"price": 10.0}, {"price": 10.004})
    assert strict["passed"] is False
    loose = diff({"price": 10.0}, {"price": 10.004}, tolerance=0.01)
    assert loose["passed"] is True


def test_ignore_paths_support_wildcards_and_subtrees():
    old = {"request_id": "abc", "data": {"items": [{"id": 1, "updated_at": "t1"}]}}
    new = {"request_id": "xyz", "data": {"items": [{"id": 1, "updated_at": "t2"}]}}
    untouched = diff(old, new)
    assert len(untouched["differences"]) == 2

    ignored = diff(old, new, ignore_paths=("$.request_id", "$.data.items[*].updated_at"))
    assert ignored["passed"] is True
    assert ignored["ignored"] == 2

    subtree = diff({"data": old["data"]}, {"data": new["data"]}, ignore_paths=("$.data",))
    assert subtree["passed"] is True
    assert subtree["ignored"] >= 1


def test_list_length_change_reports_both_extra_items():
    result = diff({"items": [1, 2]}, {"items": [1, 2, 3]})
    assert _kinds(result) == ["length_changed"]
    assert result["differences"][0]["path"] == "$.items"
    assert result["differences"][0]["old"] == [1, 2]
    assert result["differences"][0]["new"] == [1, 2, 3]


def test_unordered_lists_compare_as_multisets():
    ordered = diff({"tags": ["a", "b"]}, {"tags": ["b", "a"]})
    assert ordered["passed"] is False

    unordered = diff({"tags": ["a", "b"]}, {"tags": ["b", "a"]}, unordered_paths=("$.tags",))
    assert unordered["passed"] is True

    duplicates = diff({"tags": ["a", "a", "b"]}, {"tags": ["a", "b", "b"]}, unordered_paths=("$.tags",))
    assert duplicates["passed"] is False
    assert duplicates["differences"][0]["path"] == "$.tags"
    assert duplicates["differences"][0]["kind"] == "list_changed"


def test_none_is_a_value_not_a_missing_key():
    result = diff({"a": None}, {"a": 0})
    assert _kinds(result) == ["type_changed"]
    same = diff({"a": None}, {"a": None})
    assert same["passed"] is True


def test_report_is_json_serializable_and_deterministic():
    old = {"z": 1, "a": {"y": [3, 4], "x": "q"}, "m": None}
    new = {"z": 2, "a": {"y": [3, 5], "x": "r"}, "m": None, "extra": True}
    first = diff(old, new)
    second = diff(old, new)
    assert first == second
    json.dumps(first, ensure_ascii=False)
    paths = [item["path"] for item in first["differences"]]
    assert paths == sorted(paths)


def test_cli_diff_outputs_script(tmp_path):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    old = tmp_path / "old.json"
    new = tmp_path / "new.json"
    out = tmp_path / "report.json"
    old.write_text(json.dumps({"code": 0, "name": "旧"}), encoding="utf-8")
    new.write_text(json.dumps({"code": 0, "name": "新"}), encoding="utf-8")
    script = os.path.join(root, "scripts", "diff_outputs.py")

    failed = subprocess.run([sys.executable, script, "--old", str(old), "--new", str(new),
                             "--output", str(out)],
                            capture_output=True, text=True, encoding="utf-8")
    assert failed.returncode == 2, failed.stderr
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert report["differences"][0]["path"] == "$.name"

    passed = subprocess.run([sys.executable, script, "--old", str(old), "--new", str(new),
                             "--ignore", "$.name"],
                            capture_output=True, text=True, encoding="utf-8")
    assert passed.returncode == 0, passed.stderr
    assert json.loads(passed.stdout)["passed"] is True


def test_ignore_pattern_requires_full_path_match():
    result = diff({"a": {"b": 1}}, {"a": {"b": 2}}, ignore_paths=("$.a",))
    assert result["passed"] is True
    not_prefix = diff({"a": {"b": 1}}, {"a": {"b": 2}}, ignore_paths=("$.a.b.c",))
    assert not_prefix["passed"] is False
    with pytest.raises(ValueError):
        diff({}, {}, ignore_paths=("a.b",))
