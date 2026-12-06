"""步骤收尾 #3：批量 autodrive —— 一个用例清单跑 N 条 + 聚合诚实就绪度报告。

单用例 autodrive 已有(core.autodrive)。本模块把它扩成批量:吃一组 (url, instruction)，
逐条 autodrive，聚合成一张诚实的就绪度总表:每条的 readiness/gap，加上分桶计数
(READY / NEEDS_ASSERTION / NEEDS_INPUT / BLOCKED) 与就绪率。

铁律同单条:不假通过、候选恒 candidate、非法项报 BLOCKED 不崩、确定性可复现、零业务。

跑:python tests/test_autodrive_batch.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.autodrive_batch import autodrive_batch, BatchReport  # noqa: E402


def test_batch_runs_each_and_buckets():
    items = [
        {"url": "https://example.test/orders", "instruction": "打开订单列表，确认页面正常可用"},  # READY
        {"url": "https://example.test/orders", "instruction": "点一下订单管理"},                  # NEEDS_ASSERTION
        {"url": "https://example.test/x", "instruction": "确认它看起来还行"},                       # NEEDS_INPUT
        {"url": "", "instruction": "随便"},                                                        # BLOCKED
    ]
    report = autodrive_batch(items)
    assert isinstance(report, BatchReport)
    assert report.total == 4
    assert len(report.results) == 4
    assert report.buckets["READY"] == 1
    assert report.buckets["NEEDS_ASSERTION"] == 1
    assert report.buckets["NEEDS_INPUT"] == 1
    assert report.buckets["BLOCKED"] == 1
    # 就绪率 = READY / total
    assert abs(report.ready_rate - 0.25) < 1e-9


def test_batch_each_result_carries_identity_and_readiness():
    items = [{"id": "TC-A", "url": "https://example.test/o", "instruction": "打开订单列表，确认页面正常可用"}]
    report = autodrive_batch(items)
    row = report.results[0]
    assert row["id"] == "TC-A"
    assert row["readiness"] == "READY"
    assert "gap" in row and "candidate_oracles" in row


def test_batch_empty_is_safe():
    report = autodrive_batch([])
    assert report.total == 0
    assert report.ready_rate == 0.0
    assert report.results == []


def test_batch_report_serializable():
    report = autodrive_batch([{"url": "https://example.test/o", "instruction": "打开订单列表，确认页面正常可用"}])
    data = report.to_dict()
    for key in ("total", "buckets", "ready_rate", "results"):
        assert key in data, f"报告缺字段 {key}"


def test_batch_does_not_fake_pass():
    """宁可全标缺口，也绝不把非 READY 聚合成 READY。"""
    items = [{"url": "https://example.test/x", "instruction": "点一下订单管理"}] * 3
    report = autodrive_batch(items)
    assert report.buckets["READY"] == 0
    assert report.ready_rate == 0.0


def test_batch_cli_reads_json_and_emits_aggregate():
    """CLI --batch 吃 JSON 清单 → 输出聚合就绪度 JSON（离线、不跑浏览器）。"""
    import json as _json
    import subprocess
    import tempfile
    script = os.path.join(_ROOT, "scripts", "autodrive.py")
    items = [
        {"url": "https://example.test/o", "instruction": "打开订单列表，确认页面正常可用"},
        {"url": "https://example.test/o", "instruction": "点一下订单管理"},
    ]
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        _json.dump(items, fh, ensure_ascii=False)
        path = fh.name
    try:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.run([sys.executable, script, "--batch", path],
                              capture_output=True, text=True, encoding="utf-8", cwd=_ROOT, env=env)
        assert proc.returncode == 0, f"rc={proc.returncode} stderr={proc.stderr[-400:]}"
        data = _json.loads(proc.stdout.strip())
        assert data["total"] == 2
        assert data["buckets"]["READY"] == 1
        assert data["buckets"]["NEEDS_ASSERTION"] == 1
    finally:
        os.unlink(path)


def main():
    test_batch_runs_each_and_buckets()
    test_batch_each_result_carries_identity_and_readiness()
    test_batch_empty_is_safe()
    test_batch_report_serializable()
    test_batch_does_not_fake_pass()
    test_batch_cli_reads_json_and_emits_aggregate()
    print("test_autodrive_batch: ALL PASS")


if __name__ == "__main__":
    main()
