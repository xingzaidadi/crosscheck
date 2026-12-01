"""批量 autodrive 编排（步骤收尾 #3）：一个用例清单跑 N 条 + 聚合诚实就绪度报告。

单条编排在 core.autodrive（给 url+用例 → 缺口/候选/诚实就绪度）。本模块把它扩成批量：
逐条 autodrive，聚合成一张总表——每条的 readiness/gap + 分桶计数 + 就绪率。

铁律与单条一致：**不假通过**（非 READY 绝不聚合成 READY）、候选恒 candidate、非法项报
BLOCKED 不崩、确定性可复现、core 零业务（领域模式仍在 workspace）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.agent_test_intake import AgentTestRequest
from core.autodrive import autodrive

_BUCKETS = ("READY", "NEEDS_ASSERTION", "NEEDS_INPUT", "BLOCKED")


@dataclass
class BatchReport:
    total: int
    buckets: dict[str, int]
    ready_rate: float
    results: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "buckets": dict(self.buckets),
            "ready_rate": self.ready_rate,
            "results": list(self.results),
        }


def autodrive_batch(items: list[dict]) -> BatchReport:
    """对每个 {id?, url, instruction, role?, risk_policy?} 跑 autodrive，聚合诚实就绪度。

    逐条产出：id(若有)/url/instruction/readiness/gap/checkable_oracles/candidate_oracles/
    unresolved_expectations。分桶计数 + 就绪率 = READY / total。空清单安全（rate=0）。
    """
    results: list[dict] = []
    buckets = {k: 0 for k in _BUCKETS}

    for raw in items or []:
        raw = raw or {}
        request = AgentTestRequest(
            url=str(raw.get("url") or ""),
            instruction=str(raw.get("instruction") or ""),
            role=str(raw.get("role") or "default"),
            risk_policy=str(raw.get("risk_policy") or "read_only"),
        )
        report = autodrive(request)
        readiness = report.readiness if report.readiness in buckets else "NEEDS_INPUT"
        buckets[readiness] += 1
        results.append({
            "id": raw.get("id", ""),
            "url": request.url,
            "instruction": request.instruction,
            "readiness": readiness,
            "gap": report.gap,
            "checkable_oracles": report.checkable_oracles,
            "candidate_oracles": report.candidate_oracles,
            "unresolved_expectations": report.unresolved_expectations,
        })

    total = len(results)
    ready_rate = (buckets["READY"] / total) if total else 0.0
    return BatchReport(total=total, buckets=buckets, ready_rate=ready_rate, results=results)
