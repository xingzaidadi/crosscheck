"""Phase 2 二.3 async_completion:业务异步完成判定 + 超时 FAILED/INCONCLUSIVE 二分。"""
from __future__ import annotations

from core import async_completion as ac


class _Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


def test_strategies_and_loading_state():
    assert ac.STRATEGIES == ("api_poll", "event_table", "ui_flag", "eventually")
    assert ac.evaluate("ui_flag", {"loading": True, "flag": "done"},
                       {"equals": "done"})["status"] == "PENDING"
    assert ac.evaluate("unknown", {}, {})["status"] == "INCONCLUSIVE"


def test_ui_flag_completion_pending_failed():
    exp = {"equals": "done", "pending": ["pending", "processing"]}
    assert ac.evaluate("ui_flag", {"flag": "done"}, exp)["status"] == "COMPLETED"
    assert ac.evaluate("ui_flag", {"flag": "processing"}, exp)["status"] == "PENDING"
    assert ac.evaluate("ui_flag", {"flag": "rejected"}, exp)["status"] == "FAILED"
    assert ac.evaluate("ui_flag", {"flag": None}, exp)["status"] == "PENDING"
    assert ac.evaluate("ui_flag", {"spinner": True, "flag": "done"}, exp)["status"] == "PENDING"


def test_api_poll_completed_failed_and_environment_split():
    exp = {"path": "/order/api/selectPage", "status": 200, "json": {"state": "OK"}}
    calls = [{"path": "/order/api/selectPage", "status": 200, "body": {"state": "OK"}}]
    assert ac.evaluate("api_poll", {"calls": calls}, exp)["status"] == "COMPLETED"
    bad = [{"path": "/order/api/selectPage", "status": 200, "body": {"state": "ERR"}}]
    assert ac.evaluate("api_poll", {"calls": bad}, exp)["status"] == "FAILED"
    assert ac.evaluate("api_poll", {"calls": []}, exp)["status"] == "PENDING"
    server = [{"path": "/order/api/selectPage", "status": 502, "body": {}}]
    assert ac.evaluate("api_poll", {"calls": server}, exp)["status"] == "INCONCLUSIVE"
    reject = [{"path": "/order/api/selectPage", "status": 400, "body": {}}]
    assert ac.evaluate("api_poll", {"calls": reject}, exp)["status"] == "FAILED"
    assert ac.evaluate("api_poll", {"error": "net::ERR"}, exp)["status"] == "INCONCLUSIVE"
    seq = [{"path": "/x/selectPage?t=2", "status": 200, "body": {"state": "OK"}}]
    assert ac.evaluate("api_poll", {"calls": seq},
                       {"path": "selectPage", "status": 200})["status"] == "COMPLETED"


def test_event_table_and_eventually_aggregate():
    exp = {"match": {"type": "done"}, "count": 1}
    assert ac.evaluate("event_table", {"events": [{"type": "done"}]}, exp)["status"] == "COMPLETED"
    assert ac.evaluate("event_table", {"events": []}, exp)["status"] == "PENDING"
    assert ac.evaluate("event_table", {"events": [], "failed": True}, exp)["status"] == "FAILED"
    assert ac.evaluate("event_table", {"error": "db"}, exp)["status"] == "INCONCLUSIVE"

    observed = {"ui": {"flag": "done"}, "api": {"calls": [{"path": "/a", "status": 200}]}}
    expect = {"checks": {
        "ui": {"strategy": "ui_flag", "expect": {"equals": "done"}},
        "api": {"strategy": "api_poll", "expect": {"path": "/a", "status": 200}},
    }}
    assert ac.evaluate("eventually", observed, expect)["status"] == "COMPLETED"
    observed["ui"]["flag"] = None
    assert ac.evaluate("eventually", observed, expect)["status"] == "PENDING"
    observed["ui"]["flag"] = "rejected"
    assert ac.evaluate("eventually", observed, expect)["status"] == "FAILED"


def test_wait_for_completion_polls_until_complete():
    clock = _Clock()
    seq = [{"flag": None}, {"flag": "pending"}, {"flag": "done"}]
    calls = {"n": 0}

    def probe():
        item = seq[min(calls["n"], len(seq) - 1)]
        calls["n"] += 1
        return item

    res = ac.wait_for_completion(
        probe, strategy="ui_flag", expect={"equals": "done", "pending": ["pending"]},
        timeout_s=10, interval_s=1, clock=clock, sleep=clock.sleep)
    assert res["status"] == "COMPLETED"
    assert res["attempts"] == 3 and res["timeout"] is False
    assert clock.sleeps == [1, 1]


def test_wait_timeout_splits_failed_vs_inconclusive():
    clock = _Clock()
    loading = ac.wait_for_completion(
        lambda: {"spinner": True, "flag": None}, strategy="ui_flag",
        expect={"equals": "done"}, timeout_s=3, interval_s=1, clock=clock, sleep=clock.sleep)
    assert loading["status"] == "INCONCLUSIVE" and loading["timeout"] is True
    assert loading["attempts"] >= 2

    clock = _Clock()
    terminal = ac.wait_for_completion(
        lambda: {"flag": None, "complete": True}, strategy="ui_flag",
        expect={"equals": "done"}, timeout_s=2, interval_s=1, clock=clock, sleep=clock.sleep)
    assert terminal["status"] == "FAILED" and terminal["timeout"] is True

    clock = _Clock()
    err = ac.wait_for_completion(
        lambda: {"error": "timeout"}, strategy="api_poll",
        expect={"path": "/a", "status": 200}, timeout_s=2, interval_s=1,
        clock=clock, sleep=clock.sleep)
    assert err["status"] == "INCONCLUSIVE"

    clock = _Clock()
    fail = ac.wait_for_completion(
        lambda: {"flag": "rejected"}, strategy="ui_flag",
        expect={"equals": "done"}, timeout_s=30, interval_s=1, clock=clock, sleep=clock.sleep)
    assert fail["status"] == "FAILED" and fail["timeout"] is False and fail["attempts"] == 1
