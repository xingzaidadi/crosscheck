"""运行预算:四类硬线(时间/用例/失败/环境错误)与确定性分片。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.failure_class import FailureClass  # noqa: E402
from core.run_budget import RunBudget, shard  # noqa: E402


def test_no_limits_never_exceeds():
    budget = RunBudget()
    for _ in range(100):
        budget.record(FailureClass.TARGET_FAIL)
    assert budget.exceeded() is None


def test_env_errors_trip_first():
    budget = RunBudget(max_failures=10, max_env_errors=2)
    budget.record(FailureClass.TARGET_FAIL)
    assert budget.exceeded() is None
    budget.record(FailureClass.ENV_ERROR)
    budget.record(FailureClass.AUTH_FAILED)
    assert budget.exceeded().startswith("环境错误")


def test_failures_and_case_count_and_time():
    assert RunBudget(max_failures=2).__class__ is RunBudget
    b = RunBudget(max_failures=2)
    b.record(FailureClass.TARGET_FAIL); b.record(FailureClass.TIMEOUT)
    assert b.exceeded().startswith("失败")

    c = RunBudget(max_cases=2)
    c.record(); c.record()
    assert c.exceeded().startswith("用例数")

    t = RunBudget(max_seconds=0)
    assert t.exceeded().startswith("耗时")


def test_string_and_unknown_classes_are_tolerated():
    b = RunBudget()
    b.record("ENV_ERROR")
    b.record("NOT_A_CLASS")
    assert b.env_errors == 1
    assert b.by_class["UNKNOWN"] == 1


def test_snapshot_is_json_friendly():
    b = RunBudget(max_cases=5)
    b.record(FailureClass.SAFETY_BLOCKED)
    snap = b.snapshot()
    assert snap["cases"] == 1 and snap["safety_blocked"] == 1
    assert snap["limits"]["max_cases"] == 5
    assert isinstance(snap["by_class"], dict)


@pytest.mark.parametrize("count", [1, 2, 3, 5, 7])
def test_shards_cover_all_items_without_overlap(count):
    items = list(range(23))
    parts = [shard(items, i, count) for i in range(1, count + 1)]
    assert [x for part in parts for x in part] == items
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


def test_shard_rejects_bad_arguments():
    with pytest.raises(ValueError):
        shard([1], 0, 2)
    with pytest.raises(ValueError):
        shard([1], 3, 2)
    with pytest.raises(ValueError):
        shard([1], 1, 0)
    assert shard([], 1, 3) == []
