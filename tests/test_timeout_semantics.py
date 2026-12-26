"""三.4 超时语义表 + 自适应等待单测。

覆盖:
- TIMEOUT_SEMANTICS 四类超时(NAV/ELEMENT/API/ASYNC)的终态映射:
  环境/加载类 → INCONCLUSIVE / ENV_ERROR(可重试);业务期望不满足 → FAILED;
- timeout_verdict 输出字段(等了多久 / 等什么 / 为何超时 / 必需证据);
- 未知 kind 抛 ValueError;
- AdaptiveWait: P50/P95、预算钳制、指数退避 + jitter、序列化;
- 等待纪律:本模块不引入字面 sleep(由 test_wait_discipline 扫描)。
"""
from __future__ import annotations

import random

import pytest

from core.wait_policy import (
    TIMEOUT_API,
    TIMEOUT_ASYNC,
    TIMEOUT_ELEMENT,
    TIMEOUT_NAV,
    TIMEOUT_SEMANTICS,
    WAIT,
    AdaptiveWait,
    next_poll_delay_ms,
    timeout_verdict,
)


def test_timeout_semantics_table_covers_four_kinds():
    assert set(TIMEOUT_SEMANTICS) == {TIMEOUT_NAV, TIMEOUT_ELEMENT, TIMEOUT_API, TIMEOUT_ASYNC}
    assert TIMEOUT_NAV == "WAIT_TIMEOUT_NAV"
    assert TIMEOUT_ELEMENT == "WAIT_TIMEOUT_ELEMENT"
    assert TIMEOUT_API == "WAIT_TIMEOUT_API"
    assert TIMEOUT_ASYNC == "WAIT_TIMEOUT_ASYNC"
    for kind, spec in TIMEOUT_SEMANTICS.items():
        assert spec["verdict"] in {"INCONCLUSIVE", "ENV_ERROR", "FAILED"}, kind
        assert isinstance(spec["retryable"], bool), kind
        assert spec["reason"], kind
        assert spec["evidence_required"], kind


def test_environment_timeouts_are_never_product_failures():
    nav = timeout_verdict(TIMEOUT_NAV, elapsed_ms=5000, budget_ms=5000,
                          waited_for="导航到 /purchase/cost/baseline")
    assert nav["timeout_kind"] == TIMEOUT_NAV
    assert nav["verdict"] == "ENV_ERROR"
    assert nav["retryable"] is True
    assert nav["category"] == "environment"
    assert nav["elapsed_ms"] == 5000 and nav["budget_ms"] == 5000
    assert "导航" in nav["waited_for"]
    assert nav["evidence_required"]
    assert nav["retry_after_ms"] is not None

    element = timeout_verdict(TIMEOUT_ELEMENT, elapsed_ms=1200, budget_ms=1200,
                              waited_for="列表行 .ant-table-row")
    assert element["verdict"] == "INCONCLUSIVE"
    assert element["retryable"] is True and element["category"] == "environment"

    api = timeout_verdict(TIMEOUT_API, elapsed_ms=3000, budget_ms=3000,
                          waited_for="/api/cost/baseline/list")
    assert api["verdict"] == "INCONCLUSIVE"
    assert api["retryable"] is True and api["category"] == "environment"
    assert "api_call" in api["evidence_required"] or "har" in api["evidence_required"]


def test_async_expectation_timeout_is_business_failure():
    async_ = timeout_verdict(TIMEOUT_ASYNC, elapsed_ms=10000, budget_ms=10000,
                             waited_for="基线状态变为 APPROVED")
    assert async_["verdict"] == "FAILED"
    assert async_["retryable"] is False
    assert async_["category"] == "business"
    assert "业务" in async_["reason"]
    assert async_["retry_after_ms"] is None
    assert "sql" in async_["evidence_required"]


def test_timeout_verdict_rejects_unknown_kind_and_defaults_elapsed():
    with pytest.raises(ValueError):
        timeout_verdict("WAIT_TIMEOUT_SLEEP")
    with pytest.raises(ValueError):
        timeout_verdict("")
    out = timeout_verdict(TIMEOUT_ELEMENT)
    assert out["elapsed_ms"] is None and out["budget_ms"] is None
    assert out["waited_for"] == ""
    assert set(out) >= {"timeout_kind", "verdict", "retryable", "category", "reason",
                        "elapsed_ms", "budget_ms", "waited_for", "evidence_required",
                        "retry_after_ms"}


def test_adaptive_wait_percentiles_and_budget_clamp():
    aw = AdaptiveWait()
    assert aw.percentile("sel:a", 50) is None
    assert aw.budget_ms("sel:a", floor_ms=WAIT.settle, ceiling_ms=WAIT.nav) == WAIT.settle
    for value in (100, 200, 300, 400, 500, 600, 700, 800, 900, 1000):
        aw.observe("sel:a", value)
    assert aw.count("sel:a") == 10
    assert aw.percentile("sel:a", 50) == 500
    assert aw.percentile("sel:a", 95) == 1000
    # p95(1000) * 1.5 = 1500,落在 [500, 2500] 内
    assert aw.budget_ms("sel:a", floor_ms=WAIT.settle, ceiling_ms=WAIT.nav) == 1500
    # 超过上限被 wait_policy 钳制
    assert aw.budget_ms("sel:a", floor_ms=WAIT.settle, ceiling_ms=WAIT.region) == WAIT.region
    # 低于下限被抬到下限
    aw.observe("api:/x", 10)
    assert aw.budget_ms("api:/x", floor_ms=WAIT.tick, ceiling_ms=WAIT.nav) == WAIT.tick
    with pytest.raises(ValueError):
        aw.observe("sel:a", -1)
    with pytest.raises(ValueError):
        aw.observe("sel:a", True)
    with pytest.raises(ValueError):
        aw.budget_ms("sel:a", floor_ms=100, ceiling_ms=50)
    with pytest.raises(ValueError):
        aw.percentile("sel:a", 0)


def test_adaptive_wait_history_is_bounded_and_serializable():
    aw = AdaptiveWait(max_samples=5)
    for value in range(1, 11):
        aw.observe("k", value)
    assert aw.count("k") == 5
    data = aw.to_dict()
    restored = AdaptiveWait.from_dict(data)
    assert restored.to_dict() == data
    assert restored.percentile("k", 50) == aw.percentile("k", 50)
    # 污染数据被忽略而不是崩溃
    dirty = AdaptiveWait.from_dict({"samples": {"k": [1, "x", None, 5]}})
    assert dirty.count("k") == 2


def test_next_poll_delay_exponential_backoff_with_jitter_and_cap():
    assert next_poll_delay_ms(0, base_ms=500, cap_ms=4000) == 500
    assert next_poll_delay_ms(1, base_ms=500, cap_ms=4000) == 1000
    assert next_poll_delay_ms(2, base_ms=500, cap_ms=4000) == 2000
    assert next_poll_delay_ms(3, base_ms=500, cap_ms=4000) == 4000
    assert next_poll_delay_ms(10, base_ms=500, cap_ms=4000) == 4000
    rng = random.Random(42)
    seen = set()
    for _ in range(20):
        delay = next_poll_delay_ms(2, base_ms=500, cap_ms=4000, rng=rng)
        assert 1000 <= delay <= 2000
        seen.add(delay)
    assert len(seen) > 1  # 有 jitter,不是固定值
    with pytest.raises(ValueError):
        next_poll_delay_ms(-1, base_ms=500, cap_ms=4000)
    with pytest.raises(ValueError):
        next_poll_delay_ms(0, base_ms=500, cap_ms=100)


def test_wait_policy_budgets_unchanged():
    assert WAIT.micro == 150 and WAIT.tick == 250 and WAIT.login == 3000
    assert WAIT.settle == 500 and WAIT.nav == 2500
