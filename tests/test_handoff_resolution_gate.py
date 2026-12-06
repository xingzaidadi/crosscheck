"""熔断交接单必须进入质量门禁:未处理的 BLOCKED_NEEDS_HUMAN 阻塞,人工解除后才放行。"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.circuit_breaker import (  # noqa: E402
    BreakerDecision,
    append_handoff,
    build_handoff,
    open_handoffs,
    read_resolutions,
    resolve_handoff,
)
from core.quality_gate import collect_open_handoffs, evaluate_quality_gate  # noqa: E402


def _decision(case_id="TC1", attempts=3):
    return BreakerDecision(True, case_id, "TARGET_FAIL", attempts, 3, "repeated")


def _product():
    return {"maturity": {"score": 90, "level": "M3", "dimensions": {
        "preparation": 1.0, "oracle": 1.0, "inconclusive_rate": 0.0, "has_run_evidence": True,
    }}}


def _write_two(tmp_path):
    first = build_handoff(_decision("TC1"), run_id="r1")
    second = build_handoff(_decision("TC2"), run_id="r1")
    append_handoff(tmp_path, first)
    append_handoff(tmp_path, second)
    return first, second


def test_open_handoffs_excludes_resolved(tmp_path):
    first, second = _write_two(tmp_path)
    resolve_handoff(tmp_path, first["content_hash"], resolved_by="alice", reason="选择器已修复")

    remaining = open_handoffs(tmp_path)
    assert [packet["content_hash"] for packet in remaining] == [second["content_hash"]]
    assert len(read_resolutions(tmp_path)) == 1
    assert read_resolutions(tmp_path)[0]["resolved_by"] == "alice"


def test_resolve_handoff_requires_existing_hash_and_named_resolver(tmp_path):
    first, _ = _write_two(tmp_path)
    with pytest.raises(ValueError, match="未找到"):
        resolve_handoff(tmp_path, "sha256:deadbeef", resolved_by="alice")
    with pytest.raises(ValueError, match="resolved_by"):
        resolve_handoff(tmp_path, first["content_hash"], resolved_by="")


def test_resolve_handoff_is_idempotent(tmp_path):
    first, _ = _write_two(tmp_path)
    resolve_handoff(tmp_path, first["content_hash"], resolved_by="alice")
    resolve_handoff(tmp_path, first["content_hash"], resolved_by="alice")
    lines = (tmp_path / "handoff_resolutions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert not any(packet["content_hash"] == first["content_hash"] for packet in open_handoffs(tmp_path))


def test_quality_gate_blocks_unresolved_handoffs(tmp_path):
    first, _ = _write_two(tmp_path)
    blocked = evaluate_quality_gate(
        _product(), {"asset_count": 0, "assets": []},
        open_handoffs=open_handoffs(tmp_path),
    )
    assert blocked["passed"] is False
    assert any(item["type"] == "open_handoffs" for item in blocked["blockers"])
    assert blocked["open_handoffs"][0]["case_id"] == "TC1"

    resolve_handoff(tmp_path, first["content_hash"], resolved_by="alice")
    resolve_handoff(tmp_path, open_handoffs(tmp_path)[0]["content_hash"], resolved_by="alice")
    passed = evaluate_quality_gate(
        _product(), {"asset_count": 0, "assets": []},
        open_handoffs=open_handoffs(tmp_path),
    )
    assert passed["passed"] is True
    assert passed["open_handoffs"] == []


def test_max_open_handoffs_policy_is_respected(tmp_path):
    _write_two(tmp_path)
    allowed = evaluate_quality_gate(
        _product(), {"asset_count": 0, "assets": []},
        open_handoffs=open_handoffs(tmp_path), max_open_handoffs=2,
    )
    assert allowed["passed"] is True


def test_collect_open_handoffs_walks_nested_run_dirs(tmp_path):
    run_a = tmp_path / "runs" / "2026-12-06_100000"
    run_b = tmp_path / "runs" / "batch" / "2026-12-06_110000"
    run_a.mkdir(parents=True)
    run_b.mkdir(parents=True)

    first = build_handoff(_decision("TC1"), run_id="a")
    second = build_handoff(_decision("TC2"), run_id="b")
    append_handoff(run_a, first)
    append_handoff(run_b, second)
    resolve_handoff(run_a, first["content_hash"], resolved_by="alice")

    collected = collect_open_handoffs(tmp_path / "runs")
    assert [packet["case_id"] for packet in collected] == ["TC2"]
    assert collected[0]["run_dir"].endswith("2026-12-06_110000")
    json.dumps(collected)  # 可直接进质量门禁 JSON


def test_cli_handoff_resolve_script(tmp_path):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    first, _ = _write_two(tmp_path)
    script = os.path.join(root, "scripts", "handoff_resolve.py")

    ok = subprocess.run(
        [sys.executable, script, "--run-dir", str(tmp_path), "--hash", first["content_hash"],
         "--resolved-by", "alice", "--reason", "选择器已修复"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert ok.returncode == 0, ok.stderr
    payload = json.loads(ok.stdout)
    assert payload["resolved"] is True
    assert payload["open_remaining"] == 1

    bad = subprocess.run(
        [sys.executable, script, "--run-dir", str(tmp_path), "--hash", "sha256:nope",
         "--resolved-by", "alice"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert bad.returncode == 2
    assert json.loads(bad.stdout)["resolved"] is False
