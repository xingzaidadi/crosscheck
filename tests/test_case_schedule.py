"""阶段 D:只读用例并发排程 + --workers 执行。

规则:只读用例可并发(各自独立浏览器 context + 独立 run 目录),写用例强制串行;
并发不改变报告里的用例顺序与计数。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import yaml

from core.case_schedule import is_write_case, schedule
from scripts import case_run


def _read(cid: str) -> dict:
    return {"case_id": cid, "risk": "read_only", "write_risk": False}


def _write(cid: str) -> dict:
    return {"case_id": cid, "risk": "write", "write_risk": True}


def test_workers_one_keeps_every_case_serial():
    cases = [_read("A"), _read("B"), _read("C")]
    assert schedule(cases, 0) == [[0], [1], [2]]
    assert schedule(cases, 1) == [[0], [1], [2]]
    assert schedule(cases, -2) == [[0], [1], [2]]


def test_read_only_cases_are_chunked_in_order():
    cases = [_read(str(index)) for index in range(5)]
    assert schedule(cases, 2) == [[0, 1], [2, 3], [4]]
    assert schedule(cases, 3) == [[0, 1, 2], [3, 4]]


def test_write_case_is_a_barrier():
    cases = [_read("A"), _read("B"), _write("W"), _read("C"), _read("D")]
    assert schedule(cases, 3) == [[0, 1], [2], [3, 4]]
    # 写用例紧挨着也只和自己成批,不会跨过去与只读用例并发
    assert schedule([_write("W1"), _write("W2")], 4) == [[0], [1]]


def test_batches_flatten_back_to_input_order():
    cases = [_read("A"), _write("W"), _read("B"), _read("C"), _read("D")]
    for workers in (1, 2, 3, 8):
        flat = [index for batch in schedule(cases, workers) for index in batch]
        assert flat == list(range(len(cases))), workers


def test_write_detection_is_conservative():
    assert is_write_case(_write("W")) is True
    assert is_write_case({"risk": "read_only"}) is False
    assert is_write_case({"risk": "READ_ONLY"}) is False
    assert is_write_case({"risk": ""}) is False
    # 认不出的风险按串行处理
    assert is_write_case({"risk": "delete"}) is True
    # 写了动作标记或带清理契约的一律串行
    assert is_write_case({"risk": "read_only", "write_risk": True}) is True
    assert is_write_case({"risk": "read_only", "cleanup": {"marker": "x"}}) is True
    # 散文路径的 CasePlan
    plan = SimpleNamespace(risk="", plan={"write_risk": True})
    assert is_write_case(plan) is True
    assert is_write_case(SimpleNamespace(risk="", plan={"write_risk": False})) is False


def test_v2_string_write_risk_read_is_not_a_write_case():
    """v2 落盘用例的 write_risk 是 'read'/'write' 字符串,不能当布尔 True 处理。"""
    assert is_write_case({"risk": "read_only", "write_risk": "read"}) is False
    assert is_write_case({"risk": "read_only", "write_risk": "READ"}) is False
    assert is_write_case({"risk": "read_only", "write_risk": "read_only"}) is False
    assert is_write_case({"risk": "write", "write_risk": "write"}) is True
    assert is_write_case({"risk": "read_only", "write_risk": "write"}) is True
    # 带字符串 write_risk 的只读用例可以并发成批,写用例仍独占
    cases = [{"risk": "read_only", "write_risk": "read"},
             {"risk": "read_only", "write_risk": "read"},
             {"risk": "write", "write_risk": "write"}]
    assert schedule(cases, 2) == [[0, 1], [2]]


def test_compiled_plan_write_risk_string_read_is_false():
    from core.case_execution import build_plan_from_case

    case = {"case_id": "C1", "title": "t", "write_risk": "read", "risk": "read_only",
            "steps": [{"action": "page", "target": "http://example.test/"}],
            "oracles": [{"id": "A-001", "subject": "s", "operator": "equals",
                         "expected": True, "proof": "ui", "strength": "L2",
                         "exec": {"kind": "page_health"}}]}
    assert build_plan_from_case(case).write_risk is False
    case["write_risk"] = "write"
    assert build_plan_from_case(case).write_risk is True


def _compiled_case(case_id: str, *, risk: str = "read_only", write_risk: bool = False) -> dict:
    return {
        "schema_version": 2, "case_id": case_id, "title": f"{case_id}-标题",
        "risk": risk, "write_risk": write_risk,
        "steps": [{"action": "page", "target": "http://example.test/list"}],
        "oracles": [{"id": "A-001", "subject": "page", "operator": "equals",
                     "expected": 1, "proof": "ui", "strength": "L1",
                     "kind": "pagination_page",
                     "exec": {"kind": "pagination_page", "value": "1", "expected": True,
                              "source": "分页重置"}}],
    }


def test_execute_compiled_runs_read_only_concurrently_and_writes_serially(
        tmp_path: Path, monkeypatch):
    cases = [_compiled_case("TC01"), _compiled_case("TC02"), _compiled_case("TC03"),
             _compiled_case("W1", risk="write", write_risk=True), _compiled_case("TC04")]
    cases_file = tmp_path / "compiled.yaml"
    cases_file.write_text(yaml.safe_dump(cases, allow_unicode=True), encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report_dir = workspace / "reports" / "r1"

    lock = threading.Lock()
    state = {"active": set(), "max_active": 0, "threads": {}, "run_ids": [],
             "active_by_case": {}, "refresh": {}}

    def fake_run(request):
        case_id = request.plan.plan_id.removeprefix("compiled-")
        with lock:
            state["active"].add(case_id)
            state["max_active"] = max(state["max_active"], len(state["active"]))
            state["threads"].setdefault(case_id, set()).add(threading.current_thread().name)
            state["run_ids"].append(request.run_id)
            state["active_by_case"][case_id] = set(state["active"])
            state["refresh"][case_id] = request.no_session_refresh
        time.sleep(0.05)
        with lock:
            state["active"].discard(case_id)
        return {"status": "PASSED", "execution": {"status": "PASSED", "assertions": [],
                                                  "actions": [], "duration_s": 0.05}}

    monkeypatch.setattr(case_run, "run_agent_test", fake_run)
    args = SimpleNamespace(
        cases=str(cases_file), url="http://example.test", workspace=str(workspace),
        compiled=True, only=None, source=None, role="default", session="",
        risk_policy="read_only", allow_write=False, write_scope="", allow_destructive=False,
        run_id="r1", workers=3, max_steps=30, headed=False, no_persist=True,
        no_session_refresh=False, interactive_login=False, plan_only=False,
        allow_unresolved=True, confirmations=None)

    summary = case_run.execute(args, report_dir=report_dir)

    saved = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    # 报告顺序与用例输入顺序一致,与并发调度无关
    assert [row["case_id"] for row in saved["cases"]] == ["TC01", "TC02", "TC03", "W1", "TC04"]
    # 只读确实并发执行
    assert state["max_active"] >= 2
    # 写用例执行期间没有任何其他用例在跑
    assert state["active_by_case"]["W1"] == {"W1"}
    # 每个用例独立 run 目录 / run_id
    assert len(set(state["run_ids"])) == len(cases)
    # 并发批次统一用主线程预取的登录态:不各自刷新 session;串行用例不受影响
    assert state["refresh"]["TC01"] is True and state["refresh"]["TC03"] is True
    assert state["refresh"]["W1"] is False and state["refresh"]["TC04"] is False
    parallel = summary["parallel"]
    assert parallel["workers"] == 3 and parallel["concurrent_batches"] == 1
    assert parallel["serial_cases"] == 2 and parallel["cases"] == 5
    assert saved["parallel"]["workers"] == 3


def test_execute_compiled_default_is_still_serial(tmp_path: Path, monkeypatch):
    cases = [_compiled_case("TC01"), _compiled_case("TC02")]
    cases_file = tmp_path / "compiled.yaml"
    cases_file.write_text(yaml.safe_dump(cases, allow_unicode=True), encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    lock = threading.Lock()
    state = {"max_active": 0, "active": 0}

    def fake_run(request):
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        time.sleep(0.02)
        with lock:
            state["active"] -= 1
        return {"status": "PASSED", "execution": {"status": "PASSED", "assertions": [],
                                                  "actions": [], "duration_s": 0.02}}

    monkeypatch.setattr(case_run, "run_agent_test", fake_run)
    args = SimpleNamespace(
        cases=str(cases_file), url="http://example.test", workspace=str(workspace),
        compiled=True, only=None, source=None, role="default", session="",
        risk_policy="read_only", allow_write=False, write_scope="", allow_destructive=False,
        run_id="serial", workers=1, max_steps=30, headed=False, no_persist=True,
        no_session_refresh=False, interactive_login=False, plan_only=False,
        allow_unresolved=True, confirmations=None)

    summary = case_run.execute(args, report_dir=workspace / "reports" / "serial")

    assert state["max_active"] == 1
    assert summary["parallel"]["workers"] == 1
    saved = json.loads((workspace / "reports" / "serial" / "summary.json").read_text(
        encoding="utf-8"))
    assert [row["case_id"] for row in saved["cases"]] == ["TC01", "TC02"]


def test_failing_case_does_not_take_down_its_batch(tmp_path: Path, monkeypatch):
    cases = [_compiled_case("TC01"), _compiled_case("TC02")]
    cases_file = tmp_path / "compiled.yaml"
    cases_file.write_text(yaml.safe_dump(cases, allow_unicode=True), encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def fake_run(request):
        case_id = request.plan.plan_id.removeprefix("compiled-")
        if case_id == "TC01":
            raise RuntimeError("浏览器崩了")
        return {"status": "PASSED", "execution": {"status": "PASSED", "assertions": [],
                                                  "actions": [], "duration_s": 0}}

    monkeypatch.setattr(case_run, "run_agent_test", fake_run)
    args = SimpleNamespace(
        cases=str(cases_file), url="http://example.test", workspace=str(workspace),
        compiled=True, only=None, source=None, role="default", session="",
        risk_policy="read_only", allow_write=False, write_scope="", allow_destructive=False,
        run_id="boom", workers=2, max_steps=30, headed=False, no_persist=True,
        no_session_refresh=False, interactive_login=False, plan_only=False,
        allow_unresolved=True, confirmations=None)

    summary = case_run.execute(args, report_dir=workspace / "reports" / "boom")

    saved = json.loads((workspace / "reports" / "boom" / "summary.json").read_text(
        encoding="utf-8"))
    statuses = {row["case_id"]: row["status"] for row in saved["cases"]}
    assert statuses["TC01"] == "ENV_ERROR" and statuses["TC02"] == "PASSED"
    assert "浏览器崩了" in next(row for row in saved["cases"]
                                if row["case_id"] == "TC01")["reason"]
