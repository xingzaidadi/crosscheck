"""统一的 UI 稳定等待预算:让每次"等多久"有名字、可审计、可统一调整。

背景:迁移前 page.wait_for_timeout(<魔法数>) 散落在 13 个模块、几十处,
既无法统一调参,也无法在评审时一眼看出"这 3 秒是在等什么"。
这里给每个已知时长一个语义名;数值保持迁移前的原值,行为不变。

约定:
* 新代码不得直接写 wait_for_timeout(<数字>) 或 time.sleep(<数字>),
  一律走 ``pause(page, WAIT.<名字>)``;
* 需要在数据参数里传入等待时长的(如 wait_ms / poll_seconds),仍按参数使用;
* ``tests/test_wait_discipline.py`` 是护栏:出现新的裸等待会红灯。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WaitPolicy:
    """按交互语义命名的等待预算(毫秒)。调参只改这里。"""

    micro: int = 150       # 一次微交互(勾选/输入后的即时渲染)
    tick: int = 250        # 点击后一个渲染节拍
    dropdown: int = 400    # 下拉/浮层展开
    settle: int = 500      # 区域稳定(截图/读状态前)
    expand: int = 600      # 联动带出内容
    render: int = 800      # 区块渲染
    animation: int = 900   # 动画/弹层收起
    region: int = 1200     # 较大区域加载
    list: int = 1500       # 列表/详情加载
    page_boot: int = 2000  # 页面首屏
    nav: int = 2500        # 导航/登录跳转
    login: int = 3000      # 登录后首屏


WAIT = WaitPolicy()


def pause(page: Any, budget_ms: int) -> None:
    """在页面上等待一个命名预算(毫秒)。固定等待的唯一入口。"""
    page.wait_for_timeout(int(budget_ms))


# ── 三.4 超时语义表 ───────────────────────────────────────────────────
# 约定:环境/加载类超时不能判产品失败(INCONCLUSIVE / ENV_ERROR,可重试);
# 业务期望在等待窗口内未收敛(异步流程不满足)→ FAILED。两类不得混用。
TIMEOUT_NAV = "WAIT_TIMEOUT_NAV"
TIMEOUT_ELEMENT = "WAIT_TIMEOUT_ELEMENT"
TIMEOUT_API = "WAIT_TIMEOUT_API"
TIMEOUT_ASYNC = "WAIT_TIMEOUT_ASYNC"

TIMEOUT_SEMANTICS: dict[str, dict[str, Any]] = {
    TIMEOUT_NAV: {
        "verdict": "ENV_ERROR",
        "retryable": True,
        "category": "environment",
        "reason": "页面导航/跳转超时:属环境或加载问题,不能判产品失败",
        "evidence_required": ["screenshot", "dom", "har"],
    },
    TIMEOUT_ELEMENT: {
        "verdict": "INCONCLUSIVE",
        "retryable": True,
        "category": "environment",
        "reason": "等待元素出现/可交互超时:可能环境慢或元素未渲染,需补证",
        "evidence_required": ["screenshot", "dom"],
    },
    TIMEOUT_API: {
        "verdict": "INCONCLUSIVE",
        "retryable": True,
        "category": "environment",
        "reason": "接口响应超时:无响应证据,不能判业务失败",
        "evidence_required": ["har", "api_call", "log"],
    },
    TIMEOUT_ASYNC: {
        "verdict": "FAILED",
        "retryable": False,
        "category": "business",
        "reason": "业务期望在等待窗口内未收敛:业务结果不满足",
        "evidence_required": ["screenshot", "dom", "api_call", "sql"],
    },
}


def next_poll_delay_ms(attempt: int, *, base_ms: int = 500, cap_ms: int = 8000,
                       rng: Any = None) -> int:
    """指数退避 + jitter 的轮询间隔(毫秒)。

    delay = min(cap, base * 2**attempt);有 rng 时在 [50%, 100%] 区间抖动,
    结果永不超过 cap_ms。rng 需提供 ``random()``(如 ``random.Random(seed)``)。
    """
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError("attempt 必须是非负整数")
    if isinstance(base_ms, bool) or isinstance(cap_ms, bool) \
            or base_ms <= 0 or cap_ms <= 0 or cap_ms < base_ms:
        raise ValueError("base_ms 必须为正数且 cap_ms >= base_ms")
    delay = float(min(cap_ms, base_ms * (2 ** attempt)))
    if rng is not None:
        delay *= 0.5 + 0.5 * float(rng.random())
    return int(round(min(float(cap_ms), delay)))


def timeout_verdict(kind: str, *, elapsed_ms: int | None = None,
                    budget_ms: int | None = None, waited_for: str = "",
                    attempt: int = 0, rng: Any = None) -> dict[str, Any]:
    """把一次超时折算成统一终态(三.4 语义表)。

    输出说明"等了多久 / 等什么 / 为何超时 / 需要哪些证据 / 可不可以重试"。
    """
    spec = TIMEOUT_SEMANTICS.get(str(kind or ""))
    if spec is None:
        raise ValueError(f"未知超时类型: {kind!r}(支持 {sorted(TIMEOUT_SEMANTICS)})")
    retryable = bool(spec["retryable"])
    retry_after = (next_poll_delay_ms(attempt, base_ms=WAIT.settle,
                                      cap_ms=WAIT.nav * 2, rng=rng)
                   if retryable else None)
    return {
        "timeout_kind": kind,
        "verdict": spec["verdict"],
        "retryable": retryable,
        "category": spec["category"],
        "reason": spec["reason"],
        "elapsed_ms": elapsed_ms,
        "budget_ms": budget_ms,
        "waited_for": str(waited_for or ""),
        "evidence_required": list(spec["evidence_required"]),
        "retry_after_ms": retry_after,
    }


class AdaptiveWait:
    """按 key(selector / api 路径 / 流程步骤)记录历史耗时并给出自适应预算。

    - 历史 P50 / P95 采用 nearest-rank 百分位;
    - 预算 = clamp(P95 * factor, floor_ms, ceiling_ms),上限由 wait_policy 约束;
    - 样本按 key 有界保存(max_samples),可 to_dict/from_dict 落盘复用。
    """

    def __init__(self, *, max_samples: int = 50) -> None:
        self.max_samples = max(1, int(max_samples))
        self._samples: dict[str, list[float]] = {}

    def observe(self, key: str, elapsed_ms: float) -> None:
        name = str(key or "")
        if not name:
            raise ValueError("key 不能为空")
        if isinstance(elapsed_ms, bool) or not isinstance(elapsed_ms, (int, float)):
            raise ValueError("elapsed_ms 必须是数字")
        if elapsed_ms < 0:
            raise ValueError("elapsed_ms 不能为负数")
        bucket = self._samples.setdefault(name, [])
        bucket.append(float(elapsed_ms))
        if len(bucket) > self.max_samples:
            del bucket[:-self.max_samples]

    def samples(self, key: str) -> list[float]:
        return list(self._samples.get(str(key or ""), []))

    def count(self, key: str) -> int:
        return len(self._samples.get(str(key or ""), []))

    def percentile(self, key: str, q: float) -> float | None:
        if isinstance(q, bool) or not isinstance(q, (int, float)) or not (0 < q <= 100):
            raise ValueError("q 必须在 (0, 100] 区间内")
        bucket = sorted(self._samples.get(str(key or ""), []))
        if not bucket:
            return None
        rank = max(1, math.ceil(float(q) / 100.0 * len(bucket)))
        return bucket[min(rank, len(bucket)) - 1]

    def budget_ms(self, key: str, *, floor_ms: int, ceiling_ms: int,
                  factor: float = 1.5) -> int:
        if floor_ms <= 0 or ceiling_ms < floor_ms:
            raise ValueError("需要 floor_ms > 0 且 ceiling_ms >= floor_ms")
        p95 = self.percentile(key, 95)
        if p95 is None:
            return int(floor_ms)
        value = p95 * float(factor)
        return int(round(max(float(floor_ms), min(float(ceiling_ms), value))))

    def to_dict(self) -> dict[str, Any]:
        return {"max_samples": self.max_samples,
                "samples": {key: list(values) for key, values in self._samples.items()}}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AdaptiveWait":
        data = data if isinstance(data, dict) else {}
        max_samples = data.get("max_samples") or 50
        try:
            instance = cls(max_samples=int(max_samples))
        except (TypeError, ValueError):
            instance = cls()
        raw = data.get("samples") if isinstance(data.get("samples"), dict) else {}
        for key, values in raw.items():
            if not isinstance(values, list):
                continue
            for value in values:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    continue
                instance.observe(str(key), value)
        return instance
