"""可观测性:脱敏、JSONL 日志、上下文、被吞异常记账。"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import observability as obs  # noqa: E402


def test_redact_hides_common_secret_fields():
    assert "hunter2" not in obs.redact("password=hunter2")
    assert "abc" not in obs.redact("Authorization: Bearer abc")
    assert "token=xyz" not in obs.redact("token=xyz")
    assert obs.redact("普通日志不做改动") == "普通日志不做改动"


def test_context_and_jsonl_logging(tmp_path):
    obs.configure(tmp_path, reset=True)
    try:
        token = obs.bind_context(run_id="run-1", case_id="TC-1")
        try:
            obs.get_logger("unit").info("hello")
        finally:
            obs.reset_context(token)
        path = tmp_path / "events" / "run.log.jsonl"
        assert path.exists()
        record = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert record["msg"] == "hello"
        assert record["run_id"] == "run-1"
        assert record["case_id"] == "TC-1"
    finally:
        obs.configure(reset=True)


def test_notify_logs_and_redacts(tmp_path, capsys):
    obs.configure(tmp_path, reset=True, console=True)
    try:
        obs.notify("password=s3cret and done")
        out = capsys.readouterr().out
        assert "password=s3cret and done" in out  # 终端行为不变
        path = tmp_path / "events" / "run.log.jsonl"
        text = path.read_text(encoding="utf-8")
        assert "s3cret" not in text and "***" in text
    finally:
        obs.configure(reset=True)


def test_swallowed_accounting_is_capped_and_sorted():
    obs.reset_swallowed()
    for _ in range(8):
        obs.observe_swallowed("b.place", ValueError("bad"))
    obs.observe_swallowed("a.place", RuntimeError("other"))
    snapshot = obs.swallowed_snapshot()
    assert [row["where"] for row in snapshot] == ["a.place", "b.place"]
    bucket = {row["where"]: row for row in snapshot}
    assert bucket["b.place"]["count"] == 8
    assert len(bucket["b.place"]["samples"]) == 5
    obs.reset_swallowed()
    assert obs.swallowed_snapshot() == []


def test_context_is_isolated_per_token():
    obs.clear_context()
    obs.bind_context(run_id="outer")
    assert obs.current_context().get("run_id") == "outer"
    token = obs.bind_context(case_id="inner")
    assert obs.current_context() == {"run_id": "outer", "case_id": "inner"}
    obs.reset_context(token)
    assert obs.current_context() == {"run_id": "outer"}
    obs.clear_context()
    assert obs.current_context() == {}
