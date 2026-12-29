"""Phase 3 三.2:轮次命名空间 —— 每轮 run_id + 轮次序号拼出独立 AUTOTEST_ marker。"""
from __future__ import annotations

import re

import pytest

from core.marker import is_marker, make_marker, make_round_marker, run_namespace

SHAPE = re.compile(r"^AUTOTEST_[A-Za-z0-9_.:-]{1,120}$")


def test_run_namespace_starts_with_autotest_and_is_round_specific():
    assert run_namespace("run-20261229-01", 1) == "AUTOTEST_run-20261229-01_r1"
    assert run_namespace("run-20261229-01", 2) != run_namespace("run-20261229-01", 1)
    assert run_namespace("run-a", 1) != run_namespace("run-b", 1)


def test_round_marker_is_unique_per_round_and_sanitized():
    markers = {make_round_marker("feature/case 1", run_id="run-1", round_index=r)
               for r in range(1, 6)}
    assert len(markers) == 5
    for marker in markers:
        assert SHAPE.match(marker), marker
        assert is_marker(marker)
        assert "/" not in marker and " " not in marker
    assert make_round_marker("feature/case 1", run_id="run-1", round_index=2).startswith(
        "AUTOTEST_run-1_r2_")


def test_round_marker_rejects_empty_run_id():
    with pytest.raises(ValueError):
        make_round_marker("case", run_id="", round_index=1)
    with pytest.raises(ValueError):
        make_round_marker("case", run_id="run", round_index=0)


def test_legacy_make_marker_shape_unchanged():
    marker = make_marker("TC01")
    assert marker.startswith("AUTOTEST_TC01_")
    assert SHAPE.match(marker)


def test_repeat_cleanup_markers_differ_per_round():
    from core.write_cleanup import marker_for

    case = {"case_id": "TC01", "cleanup": {"marker": "AUTOTEST_${run}_${case_id}"}}
    first = marker_for(case, "rep-001-TC01")
    second = marker_for(case, "rep-001-TC01-r2")
    assert first != second
    assert first == "AUTOTEST_rep-001-TC01_TC01"
    assert second == "AUTOTEST_rep-001-TC01-r2_TC01"
    assert is_marker(first) and is_marker(second)
