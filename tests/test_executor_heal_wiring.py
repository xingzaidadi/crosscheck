"""Phase 3 三.1:core/executor 自愈写回 —— retry_pending 前置 + binding_patch 草稿待审 + HEALED_SUSPECT。"""
from __future__ import annotations

import json

from core.executor import Executor
from core.interfaces import ActionResult, Expected, TestCase, Verdict
from core.knowledge import KnowledgeBase


class FakeAdapter:
    def __init__(self, heal_events=None, calls=None):
        self.heal_events = list(heal_events or [])
        self.calls = calls if calls is not None else []

    def setup(self, case):
        self.calls.append("setup")

    def perform(self, case, marker):
        self.calls.append("perform")
        return ActionResult(ok=True, api_status=200, page_texts=["校验通过"])

    def teardown(self):
        self.calls.append("teardown")


class FakeGuard:
    def __init__(self, calls):
        self.calls = calls

    def snapshot_before(self, expected):
        self.calls.append("snapshot_before")

    def snapshot_after(self, expected, marker):
        self.calls.append("snapshot_after")
        return Verdict.PASS, []


class FakeVerifier:
    def __init__(self, calls):
        self.calls = calls

    def verify(self, case, marker, action):
        self.calls.append("verify")
        return Verdict.PASS, ["校验通过"]


class FakeCleaner:
    def __init__(self, calls, cleanup_ok=True, retry_error=None):
        self.calls = calls
        self.cleanup_ok = cleanup_ok
        self.retry_error = retry_error

    def retry_pending(self):
        self.calls.append("retry_pending")
        if self.retry_error:
            raise self.retry_error
        return []

    def register(self, case, marker):
        self.calls.append("register")

    def cleanup(self, marker):
        self.calls.append("cleanup")
        return self.cleanup_ok


class FakeReporter:
    run_id = "run-1"
    run_dir = None

    def __init__(self):
        self.results = []

    def add(self, result):
        self.results.append(result)


def _case():
    return TestCase(case_id="c1", feature="orders", account_ref="acct", data_prep=None,
                    steps=["打开页面"], expected=Expected())


def _heal_event(**over):
    event = {"step": "填写名称", "asset": "fixture:name", "change": "selector_replace",
             "strategy": "candidate:id", "from": "#name", "to": '[name="name"]',
             "confidence": 0.9, "evidence": {"value": "a"}, "behavior_changed": False}
    event.update(over)
    return event


def _build(tmp_path, *, adapter=None, cleaner=None):
    calls = []
    adapter = adapter or FakeAdapter(calls=calls)
    cleaner = cleaner or FakeCleaner(calls)
    kb = KnowledgeBase(tmp_path / "ws")
    executor = Executor(kb=kb, adapter=adapter, guard=FakeGuard(calls),
                        verifier=FakeVerifier(calls), cleaner=cleaner,
                        reporter=FakeReporter())
    return executor, kb, calls


def test_retry_pending_runs_before_register_and_cleanup_after(tmp_path):
    executor, _kb, calls = _build(tmp_path)
    executor.run_case(_case())
    assert calls == ["retry_pending", "register", "snapshot_before", "setup", "perform",
                     "verify", "snapshot_after", "teardown", "cleanup"]


def test_retry_pending_failure_does_not_break_case(tmp_path):
    calls = []
    cleaner = FakeCleaner(calls, retry_error=RuntimeError("registry 读不了"))
    executor, _kb, _calls = _build(tmp_path, cleaner=cleaner)
    result = executor.run_case(_case())
    assert result.verdict is Verdict.PASS
    assert result.failure_class == ""
    assert "retry_pending" in calls


def test_adapter_heal_events_write_back_pending_binding_patch_draft(tmp_path):
    adapter = FakeAdapter(heal_events=[_heal_event()])
    executor, _kb, _calls = _build(tmp_path, adapter=adapter)
    result = executor.run_case(_case())
    assert result.verdict is Verdict.PASS
    assert any("自愈" in item for item in result.details)
    files = list((tmp_path / "ws" / "knowledge_base" / "decisions").glob("K-HB-*.json"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8"))
    assert record["type"] == "binding_patch"
    assert record["statement"]["status"] == "draft"
    assert record["statement"]["from"] == "#name"
    assert record["statement"]["to"] == '[name="name"]'
    assert record["governance"]["approval_status"] == "pending"
    assert record["source"]["type"] == "auto_discovered"
    assert record["scope"]["feature"] == "orders"


def test_heal_without_evidence_partial_and_healed_suspect(tmp_path):
    adapter = FakeAdapter(heal_events=[_heal_event(evidence=None)])
    executor, _kb, _calls = _build(tmp_path, adapter=adapter)
    result = executor.run_case(_case())
    assert result.verdict is Verdict.PARTIAL
    assert result.failure_class == "HEALED_SUSPECT"
    assert result.details[0].startswith("HEALED_SUSPECT")
    files = list((tmp_path / "ws" / "knowledge_base" / "decisions").glob("K-HB-*.json"))
    assert len(files) == 1


def test_behavior_changed_heal_is_suspect(tmp_path):
    adapter = FakeAdapter(heal_events=[_heal_event(behavior_changed=True)])
    executor, _kb, _calls = _build(tmp_path, adapter=adapter)
    result = executor.run_case(_case())
    assert result.verdict is Verdict.PARTIAL
    assert result.failure_class == "HEALED_SUSPECT"


def test_cleanup_failure_overrides_healed_suspect(tmp_path):
    calls = []
    adapter = FakeAdapter(heal_events=[_heal_event(evidence=None)], calls=calls)
    cleaner = FakeCleaner(calls, cleanup_ok=False)
    executor, _kb, _calls = _build(tmp_path, adapter=adapter, cleaner=cleaner)
    result = executor.run_case(_case())
    assert result.verdict is Verdict.PARTIAL
    assert result.failure_class == "CLEANUP_FAILED"
    assert result.cleanup_ok is False


def test_no_heal_events_writes_nothing(tmp_path):
    executor, _kb, _calls = _build(tmp_path)
    result = executor.run_case(_case())
    assert result.verdict is Verdict.PASS
    assert result.failure_class == ""
    assert result.details == ["校验通过"]
    decisions = tmp_path / "ws" / "knowledge_base" / "decisions"
    assert not decisions.exists() or not list(decisions.glob("*.json"))
