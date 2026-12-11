"""运行预算:时间/用例数/失败数/环境错误数四条硬线,超了确定性停止。

为什么单独一个模块:大批量回归最怕"跑飞"——比如环境挂了每个用例都超时,不设上限
会烧掉几小时。预算只负责"该停了吗",不改判、不重试、不修数据。

用法:
    budget = RunBudget(max_seconds=1800, max_cases=500, max_failures=20, max_env_errors=3)
    budget.record(FailureClass.TARGET_FAIL)   # 每跑完一条记一次
    reason = budget.exceeded()                # None 表示还有额度
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from core.failure_class import FailureClass

_ENV_CLASSES = {FailureClass.ENV_ERROR, FailureClass.AUTH_FAILED, FailureClass.PREREQUISITE_FAILED,
                FailureClass.ASSET_MISSING}
_FAIL_CLASSES = {FailureClass.TARGET_FAIL, FailureClass.CAPABILITY_DRIFT, FailureClass.SPEC_ERROR,
                 FailureClass.PLAN_ERROR, FailureClass.TIMEOUT}


@dataclass
class RunBudget:
    max_seconds: float | None = None
    max_cases: int | None = None
    max_failures: int | None = None
    max_env_errors: int | None = None
    started_at: float = field(default_factory=time.monotonic)
    cases: int = 0
    failures: int = 0
    env_errors: int = 0
    blocked: int = 0
    by_class: dict[str, int] = field(default_factory=dict)

    def record(self, failure_class: FailureClass | str | None = None) -> None:
        """记一条用例结果(failure_class 为 None/通过 时只计用例数)。"""
        self.cases += 1
        if failure_class is None:
            return
        if isinstance(failure_class, str):
            try:
                failure_class = FailureClass(failure_class)
            except ValueError:
                failure_class = FailureClass.UNKNOWN
        self.by_class[failure_class.value] = self.by_class.get(failure_class.value, 0) + 1
        if failure_class in _ENV_CLASSES:
            self.env_errors += 1
        elif failure_class in _FAIL_CLASSES:
            self.failures += 1
        elif failure_class == FailureClass.SAFETY_BLOCKED:
            self.blocked += 1

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    def exceeded(self) -> str | None:
        """超线返回原因(首个命中),否则 None。顺序:环境错误 > 失败 > 用例数 > 时间。"""
        if self.max_env_errors is not None and self.env_errors >= self.max_env_errors:
            return f"环境错误 {self.env_errors} >= {self.max_env_errors}"
        if self.max_failures is not None and self.failures >= self.max_failures:
            return f"失败 {self.failures} >= {self.max_failures}"
        if self.max_cases is not None and self.cases >= self.max_cases:
            return f"用例数 {self.cases} >= {self.max_cases}"
        if self.max_seconds is not None and self.elapsed() >= self.max_seconds:
            return f"耗时 {self.elapsed():.0f}s >= {self.max_seconds:.0f}s"
        return None

    def snapshot(self) -> dict:
        return {
            "cases": self.cases,
            "failures": self.failures,
            "env_errors": self.env_errors,
            "safety_blocked": self.blocked,
            "by_class": dict(sorted(self.by_class.items())),
            "elapsed_seconds": round(self.elapsed(), 3),
            "limits": {
                "max_seconds": self.max_seconds,
                "max_cases": self.max_cases,
                "max_failures": self.max_failures,
                "max_env_errors": self.max_env_errors,
            },
            "exceeded": self.exceeded(),
        }


def shard(items: list, index: int, count: int) -> list:
    """把用例确定性分成 count 片,返回第 index 片(1<=index<=count)。用于多机/多进程分片。"""
    if count < 1:
        raise ValueError("shard count must be >= 1")
    if not 1 <= index <= count:
        raise ValueError(f"shard index out of range: {index}/{count}")
    # 连续切片保持原始顺序;各片长度差不超过 1。
    size, extra = divmod(len(items), count)
    start = (index - 1) * size + min(index - 1, extra)
    end = start + size + (1 if index - 1 < extra else 0)
    return list(items[start:end])
