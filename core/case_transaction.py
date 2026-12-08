"""写操作事务化：用例级 setup/teardown、fixture 幂等准备、状态快照与变更记账。

约定：

* 用例可选声明 ``setup`` / ``teardown``（或简写 ``data_setup`` / ``data_teardown``）::

      setup:    {fixture: D10}          # 执行 fixture 的 prepare 步骤
      setup:    [{action: click, ...}]  # 内联步骤，与 steps 同一语法
      teardown: {fixture: D10}          # 执行 fixture 的 cleanup 步骤
      teardown: [{action: row_click, ...}]

* setup 幂等：fixture 已经 provisioned 且数据签名一致时跳过，避免重复造数。
* teardown 由调用方放在 ``finally`` 里；它失败只记 ``cleanup_pending``，
  不翻转主用例结论。
* 事务报告包含 setup/teardown 的决策与实际结果，以及 fixture 状态快照差异
  （created/updated/cleaned），便于报告审计"测试环境真实写了什么"。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

PHASE_KEYS = {
    "setup": ("setup", "data_setup"),
    "teardown": ("teardown", "data_teardown"),
}


@dataclass
class PhasePlan:
    """一个阶段的执行决策：引用 fixture 或内联步骤。"""

    phase: str
    source: str = "inline"          # fixture | inline
    fixture_id: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    skip: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"phase": self.phase, "source": self.source,
                "fixture": self.fixture_id, "steps": len(self.steps),
                "skip": self.skip, "reason": self.reason}


def values_hash(values: dict[str, Any] | None) -> str:
    payload = json.dumps(values or {}, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def parse_phase(case: dict[str, Any], phase: str) -> list[dict[str, Any]]:
    """把用例里的一个阶段声明规范化成 [{fixture}|{steps}] 列表。"""
    raw: Any = None
    for key in PHASE_KEYS[phase]:
        if case.get(key) not in (None, "", [], {}):
            raw = case[key]
            break
    if raw in (None, "", [], {}):
        return []
    if isinstance(raw, str):
        return [{"fixture": raw}]
    if isinstance(raw, dict):
        if raw.get("fixture"):
            return [dict(raw)]
        if isinstance(raw.get("steps"), list):
            return [{"steps": [dict(step) for step in raw["steps"]]}]
        return []
    if isinstance(raw, list):
        return [{"steps": [dict(step) for step in raw]}]
    return []


def _fixture_steps(fixture: dict[str, Any], phase: str) -> list[dict[str, Any]]:
    key = "prepare" if phase == "setup" else "cleanup"
    return [dict(step) for step in (fixture.get(key) or [])]


def _idempotent_skip(fixture: dict[str, Any]) -> str:
    """fixture 已按相同数据造过数时返回跳过原因，否则返回空串。"""
    if str(fixture.get("status") or "") != "provisioned":
        return ""
    declared = fixture.get("declared_values")
    state_values = fixture.get("state_values")
    if declared is None or state_values is None:
        return ""
    if values_hash(declared) == values_hash(state_values):
        return "fixture 已按相同数据准备过（幂等跳过）"
    return ""


def plan_phases(case: dict[str, Any], phase: str,
                fixtures: dict[str, dict[str, Any]]) -> list[PhasePlan]:
    plans: list[PhasePlan] = []
    for spec in parse_phase(case, phase):
        if spec.get("fixture"):
            fixture_id = str(spec["fixture"])
            fixture = fixtures.get(fixture_id)
            if fixture is None:
                plans.append(PhasePlan(phase=phase, source="fixture",
                                       fixture_id=fixture_id, skip=True,
                                       reason=f"fixture 不存在: {fixture_id}"))
                continue
            plan = PhasePlan(phase=phase, source="fixture", fixture_id=fixture_id,
                             steps=_fixture_steps(fixture, phase))
            if phase == "setup":
                reason = _idempotent_skip(fixture)
                if reason:
                    plan.skip, plan.reason = True, reason
            else:
                # 只有确实由本流程 provision 过、且尚未清理时才需要 teardown；
                # 已在 cleaned 状态再删一次只会制造假失败。
                status = str(fixture.get("status") or "")
                if status == "cleaned" and not spec.get("force"):
                    plan.skip, plan.reason = True, "fixture 已是 cleaned，跳过重复清理"
            if not plan.steps and not plan.skip:
                plan.skip, plan.reason = True, f"{fixture_id} 未定义 {phase} 步骤"
            plans.append(plan)
        elif isinstance(spec.get("steps"), list):
            plans.append(PhasePlan(phase=phase, source="inline",
                                   steps=[dict(step) for step in spec["steps"]]))
    return plans


def snapshot(fixtures: dict[str, dict[str, Any]],
             fixture_ids: list[str]) -> dict[str, dict[str, Any]]:
    """记录 fixture 的事务前状态，供执行后做差异对比。"""
    before: dict[str, dict[str, Any]] = {}
    for fixture_id in fixture_ids:
        fixture = fixtures.get(fixture_id) or {}
        before[fixture_id] = {
            "status": str(fixture.get("status") or ""),
            "values": dict(fixture.get("state_values")
                           or fixture.get("declared_values")
                           or fixture.get("values") or {}),
        }
    return before


def diff_snapshots(before: dict[str, dict[str, Any]],
                   after: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for fixture_id in sorted(set(before) | set(after)):
        was = before.get(fixture_id) or {}
        now = after.get(fixture_id) or {}
        if was.get("status") != now.get("status"):
            changes.append({"data_id": fixture_id, "change": "status",
                            "from": was.get("status") or "",
                            "to": now.get("status") or ""})
        if (was.get("values") or {}) != (now.get("values") or {}):
            keys = sorted({*(was.get("values") or {}), *(now.get("values") or {})})
            changes.append({"data_id": fixture_id, "change": "values",
                            "keys": keys})
    return changes


def phase_mutations(transaction: dict[str, Any]) -> list[dict[str, Any]]:
    """把实际执行成功的阶段整理成"真实写入清单"。

    快照差异是净变化（created → cleaned 会相互抵消），审计还需要逐条记录
    本用例在测试环境真实执行了哪些写动作。
    """
    mutations: list[dict[str, Any]] = []
    for phase in ("setup", "teardown"):
        for item in transaction.get(phase) or []:
            if item.get("skip") or not item.get("ok"):
                continue
            mutations.append({
                "phase": phase,
                "fixture": str(item.get("fixture") or ""),
                "actions": list(item.get("actions") or []),
                "state_file": str(item.get("state_file") or ""),
            })
    return mutations


def transaction_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总所有用例的 transaction 段，供套件报告顶层展示。"""
    summary = {
        "setup": {"executed": 0, "skipped": 0, "failed": 0, "cached": 0},
        "teardown": {"executed": 0, "skipped": 0, "failed": 0, "pending": 0},
        "data_changes": [],
        "mutations": [],
    }
    for row in rows:
        tx = row.get("transaction") or {}
        summary["mutations"].extend(tx.get("mutations")
                                    or phase_mutations(tx))
        for phase in ("setup", "teardown"):
            bucket = summary[phase]
            for item in tx.get(phase) or []:
                if item.get("skip"):
                    bucket["skipped"] += 1
                    if item.get("reason", "").startswith("fixture 已按相同数据"):
                        bucket["cached"] += 1
                elif item.get("ok"):
                    bucket["executed"] += 1
                else:
                    bucket["failed"] += 1
                    if phase == "teardown":
                        bucket["pending"] += 1
        summary["data_changes"].extend(tx.get("data_changes") or [])
    return summary
