"""P6 效率与多账号：只读并发、写串行、失败重跑一次(flaky)、角色登录态池。"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

from scripts.case_suite import (
    SuiteCase,
    aggregate,
    case_role,
    preflight_sessions,
    run_case_with_retry,
    run_entries,
    session_for_role,
)
import scripts.case_suite as case_suite


def _entry(case_id: str, *, group: str = "read", write: bool = False,
           case: dict | None = None) -> SuiteCase:
    body = {"case_id": case_id, "title": case_id, "steps": [], "oracles": []}
    body.update(case or {})
    return SuiteCase(case=body, group=group, path=f"{group}/{case_id}.yaml",
                     write=write)


def _settings(**over):
    values = dict(workspace="", role="default", session=None,
                  no_session_refresh=True, fixtures={}, report_dir="",
                  url="https://x.test")
    values.update(over)
    return values


def _ok(entry):
    row = {"case_id": entry.case_id, "status": "PASSED",
           "suite_group": entry.group, "suite_duration_s": 0.0}
    return {"entry": entry, "row": row, "result": {"status": "PASSED"},
            "run_id": "run"}


# ── 并发执行 ────────────────────────────────────────────────────────
def test_run_entries_parallel_reads_cap_workers_and_keep_order(monkeypatch):
    lock = threading.Lock()
    state = {"active": 0, "peak": 0}

    def fake_run(entry, settings, suite_run_id):
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(0.2)
        with lock:
            state["active"] -= 1
        return _ok(entry)

    monkeypatch.setattr(case_suite, "run_case", fake_run)
    entries = [_entry(f"R{index}") for index in range(6)]
    started = time.time()
    outcomes = run_entries(entries, _settings(), "suite", workers=3)
    elapsed = time.time() - started
    assert [outcome["row"]["case_id"] for outcome in outcomes] == [
        entry.case_id for entry in entries]
    assert state["peak"] == 3
    # 6 条 × 0.2s 串行至少 1.2s；3 并发应显著低于串行
    assert elapsed < 0.9


def test_writes_run_after_reads_and_never_overlap(monkeypatch):
    lock = threading.Lock()
    events: list[tuple[str, str, int]] = []
    state = {"active": 0}

    def fake_run(entry, settings, suite_run_id):
        with lock:
            state["active"] += 1
            events.append(("start", entry.case_id, state["active"]))
        time.sleep(0.06)
        with lock:
            state["active"] -= 1
            events.append(("end", entry.case_id, 0))
        return _ok(entry)

    monkeypatch.setattr(case_suite, "run_case", fake_run)
    entries = [
        _entry("R1"), _entry("R2"),
        _entry("W1", group="write", write=True),
        _entry("R3"),
        _entry("W2", group="write", write=True),
    ]
    rows = [outcome["row"] for outcome in
            run_entries(entries, _settings(), "suite", workers=3)]
    assert [row["case_id"] for row in rows] == ["R1", "R2", "W1", "R3", "W2"]
    starts = {case_id: index for index, (kind, case_id, _) in enumerate(events)
              if kind == "start"}
    ends = {case_id: index for index, (kind, case_id, _) in enumerate(events)
            if kind == "end"}
    # 写操作开始前，前面的只读用例必须都已结束
    assert starts["W1"] > ends["R1"] and starts["W1"] > ends["R2"]
    assert starts["W2"] > ends["R3"]
    # 写操作执行期间没有其它用例并发
    assert all(active == 1 for kind, case_id, active in events
               if kind == "start" and case_id in {"W1", "W2"})


# ── flaky 重跑 ─────────────────────────────────────────────────────
def test_failed_read_case_retries_once_and_marks_flaky(monkeypatch):
    calls: list[str] = []

    def fake_run(entry, settings, suite_run_id):
        calls.append(suite_run_id)
        if len(calls) == 1:
            row = {"case_id": entry.case_id, "status": "FAILED", "reason": "断言不符",
                   "execution": {"error": "expected 3 rows, got 2"}}
            return {"entry": entry, "row": row, "result": {"status": "FAILED"},
                    "run_id": suite_run_id}
        return _ok(entry)

    monkeypatch.setattr(case_suite, "run_case", fake_run)
    outcome = run_case_with_retry(_entry("R1"), _settings(), "suite")
    row = outcome["row"]
    assert len(calls) == 2 and calls[1] == "suite-retry"
    assert row["status"] == "PASSED"
    assert row["attempt"] == 2 and row["flaky"] is True
    assert row["first_attempt"]["error"] == "expected 3 rows, got 2"


def test_write_failure_is_not_retried(monkeypatch):
    calls: list[str] = []

    def fake_run(entry, settings, suite_run_id):
        calls.append(suite_run_id)
        row = {"case_id": entry.case_id, "status": "FAILED", "reason": "boom",
               "execution": {}}
        return {"entry": entry, "row": row, "result": {"status": "FAILED"},
                "run_id": suite_run_id}

    monkeypatch.setattr(case_suite, "run_case", fake_run)
    outcome = run_case_with_retry(_entry("W1", group="write", write=True),
                                  _settings(), "suite")
    assert len(calls) == 1
    assert outcome["row"]["status"] == "FAILED"
    assert "flaky" not in outcome["row"]


def test_case_with_fixture_phase_is_not_retried(monkeypatch):
    calls: list[str] = []

    def fake_run(entry, settings, suite_run_id):
        calls.append(suite_run_id)
        row = {"case_id": entry.case_id, "status": "FAILED", "reason": "boom",
               "execution": {}}
        return {"entry": entry, "row": row, "result": {"status": "FAILED"},
                "run_id": suite_run_id}

    monkeypatch.setattr(case_suite, "run_case", fake_run)
    entry = _entry("R9", case={"setup": {"fixture": "D10"}})
    run_case_with_retry(entry, _settings(), "suite")
    assert len(calls) == 1


def test_second_failure_reports_attempt_two_without_flaky(monkeypatch):
    calls: list[str] = []

    def fake_run(entry, settings, suite_run_id):
        calls.append(suite_run_id)
        row = {"case_id": entry.case_id, "status": "FAILED", "reason": "still broken",
               "execution": {"error": "still broken"}}
        return {"entry": entry, "row": row, "result": {"status": "FAILED"},
                "run_id": suite_run_id}

    monkeypatch.setattr(case_suite, "run_case", fake_run)
    outcome = run_case_with_retry(_entry("R1"), _settings(), "suite")
    row = outcome["row"]
    assert len(calls) == 2
    assert row["status"] == "FAILED" and row["attempt"] == 2
    assert "flaky" not in row


def test_data_missing_is_not_retried(monkeypatch):
    calls: list[str] = []

    def fake_run(entry, settings, suite_run_id):
        calls.append(suite_run_id)
        row = {"case_id": entry.case_id, "status": "DATA_MISSING", "reason": "缺数据",
               "execution": {}}
        return {"entry": entry, "row": row, "result": {"status": "DATA_MISSING"},
                "run_id": suite_run_id}

    monkeypatch.setattr(case_suite, "run_case", fake_run)
    run_case_with_retry(_entry("R1"), _settings(), "suite")
    assert len(calls) == 1


def test_aggregate_counts_flaky_cases():
    entry = _entry("R1")
    executed = [{
        "entry": entry, "result": {"status": "PASSED"},
        "row": {"case_id": "R1", "status": "PASSED", "suite_group": "read",
                "suite_duration_s": 0.1, "attempt": 2, "flaky": True},
    }]
    summary = aggregate(executed, suite_meta={"run_id": "s", "suite_id": "x"})
    assert summary["flaky"] == 1


# ── 角色登录态池 ───────────────────────────────────────────────────
def test_case_role_prefers_case_declaration_over_cli_role():
    assert case_role(_entry("R1", case={"role": "approver"}),
                     {"role": "default"}) == "approver"
    assert case_role(_entry("R1"), {"role": "default"}) == "default"
    assert case_role(_entry("R1"), {"role": ""}) == "default"


def test_session_for_role_prefers_role_pool_file(tmp_path):
    auth = tmp_path / ".auth"
    auth.mkdir(parents=True)
    (auth / "approver.json").write_text("{}", encoding="utf-8")
    explicit = tmp_path / "global.json"
    explicit.write_text("{}", encoding="utf-8")
    settings = {"workspace": str(tmp_path), "session": str(explicit),
                "role": "default"}
    path, source = session_for_role("approver", settings)
    assert Path(path) == auth / "approver.json"
    assert source == "role_pool"
    path, source = session_for_role("unknown", settings)
    assert Path(path) == explicit
    assert source == "explicit"


def test_session_for_role_without_any_file_falls_back_to_auto(tmp_path):
    settings = {"workspace": str(tmp_path), "session": None, "role": "default"}
    assert session_for_role("default", settings) == ("", "auto")


def test_preflight_sessions_refreshes_each_file_once(tmp_path, monkeypatch):
    auth = tmp_path / ".auth"
    auth.mkdir(parents=True)
    (auth / "default.json").write_text("{}", encoding="utf-8")
    (auth / "approver.json").write_text("{}", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(case_suite, "_profile_for_settings",
                        lambda settings: SimpleNamespace(credential_site="migou"))
    monkeypatch.setattr(case_suite, "site_credentials", lambda site: {})
    monkeypatch.setattr(case_suite, "ensure_session",
                        lambda profile, creds, session_file: calls.append(session_file)
                        or session_file)
    settings = _settings(workspace=str(tmp_path), session=None,
                         no_session_refresh=False)
    entries = [_entry("R1", case={"role": "approver"}), _entry("R2")]
    preflight_sessions(entries, settings)
    assert sorted(calls) == sorted([str(auth / "approver.json"),
                                    str(auth / "default.json")])
    assert settings["no_session_refresh"] is True
    assert len(settings["session_preflight"]) == 2


def test_preflight_is_skipped_when_disabled_or_no_profile(tmp_path, monkeypatch):
    settings = _settings(workspace=str(tmp_path), session=None,
                         no_session_refresh=True)
    preflight_sessions([_entry("R1")], settings)
    assert "session_preflight" not in settings

    calls: list[str] = []
    monkeypatch.setattr(case_suite, "_profile_for_settings", lambda settings: None)
    monkeypatch.setattr(case_suite, "ensure_session",
                        lambda *args, **kwargs: calls.append("x") or "")
    settings = _settings(workspace=str(tmp_path), session=None,
                         no_session_refresh=False)
    preflight_sessions([_entry("R1")], settings)
    assert calls == []
    assert settings["no_session_refresh"] is False
