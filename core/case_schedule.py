"""用例执行排程(阶段 D):只读用例可并发,写用例强制串行。

批次按原用例顺序切分,结果回填仍按原下标 —— 并发只是改变执行节奏,
报告里的用例顺序、计数与串行时完全一致。

保守判定:认不出的风险一律按串行处理。宁可慢,也不让两条写操作并发互踩。
"""
from __future__ import annotations

from typing import Any, Iterable

READ_RISKS = {"", "read", "read_only", "readonly", "query", "observe"}


def write_risk_flag(value: Any) -> bool:
    """把 write_risk 归一成布尔:bool 原样;字符串按 READ_RISKS 口径判定。

    v2 落盘用例有 ``write_risk: read`` / ``write`` 这种字符串写法,
    ``bool("read")`` 会被误当成写用例 —— 这里统一按 READ_RISKS 解释。
    """
    if isinstance(value, str):
        return value.strip().lower() not in READ_RISKS
    return bool(value)


def is_write_case(case: Any) -> bool:
    """用例是否必须串行:显式写风险、写动作标记、或带清理契约。

    ``case`` 可以是编译用例 dict,也可以是 ``CasePlan``(散文路径)。
    """
    if isinstance(case, dict):
        risk = case.get("risk")
        write_risk = case.get("write_risk")
        cleanup = case.get("cleanup")
    else:
        plan = getattr(case, "plan", None)
        risk = getattr(case, "risk", "")
        write_risk = (plan or {}).get("write_risk") if isinstance(plan, dict) else \
            getattr(case, "write_risk", False)
        cleanup = getattr(case, "cleanup", None)
    if write_risk_flag(write_risk) or bool(cleanup):
        return True
    return str(risk or "").strip().lower() not in READ_RISKS


def schedule(cases: Iterable[Any], workers: int = 1) -> list[list[int]]:
    """按原顺序把用例下标切成执行批次。

    * ``workers <= 1``:每条用例单独成批,等价串行执行的现场行为;
    * ``workers > 1``:连续只读用例每 ``workers`` 条成一批,写用例独占一批并
      充当屏障 —— 写操作前后的只读用例不会跨过它并发。

    把各批次按序摊平后必为 ``range(len(cases))``,保证结果回填顺序稳定。
    """
    items = list(cases)
    workers = max(1, int(workers or 1))
    if workers == 1:
        return [[index] for index in range(len(items))]
    batches: list[list[int]] = []
    current: list[int] = []
    for index, item in enumerate(items):
        if is_write_case(item):
            if current:
                batches.append(current)
                current = []
            batches.append([index])
            continue
        current.append(index)
        if len(current) >= workers:
            batches.append(current)
            current = []
    if current:
        batches.append(current)
    return batches
