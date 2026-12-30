"""20 条 L2/L3 用例「自动准备前置」× 5 轮 soak(方案 v1.6 §3.12 验收线,零业务)。

* ``select_l2l3_cases``:从用例目录按 ``product_readiness.assess_case_complexity`` 的复杂度
  级别筛出 L2/L3,case_id 去重后取前 N 条;
* ``assign_roles``:按 ``soak_template.ROLES`` 轮转指派角色(多角色场景),原目录名记为 system;
* ``build_seed_recipe``:一条用例的前置造数 → ``db_seed`` fixture recipe(表
  ``precondition_rows``,marker 列带 ``{marker}`` 占位,行预算内);
* ``seed_capability_spec``:同一份造数升格成 capability 契约(db_write + 只读 db_verify 回读 +
  delete_by_marker 清理),经 ``capability_contract.run_capability`` 执行,
  失败时 error 里直接带 capability 名与 ``failed_action``(index/type/name);
* ``run_precondition_soak``:复用 ``soak_template.run_template_soak`` 跑满 rounds 轮,每轮
  每用例独立 ``AUTOTEST_`` marker → capability 造数 → 回读校验角色 → 清理 → 轮末残留门禁;
* ``failure_localization_drill``:负向演练 —— 写护栏拒绝(表不在白名单)与回读行数不符两种
  失败都要能定位到 capability 与具体 action,演练后按 marker 清理,残留归零。
"""
from __future__ import annotations

import contextlib
import copy
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from .capability_contract import run_capability
from .db_guard import DbWriteGuard
from .fixture_registry import cleanup_seeded
from .marker import make_round_marker
from .observability import observe_swallowed
from .product_readiness import assess_case_complexity
from .residue import scan_residue
from .sqlsafe import ident
from .soak_template import ROLES, run_template_soak

L2L3_LEVELS = ("L2", "L3")
PRECONDITION_TABLE = "precondition_rows"
MAX_ROWS = 5


def _iter_cases(case_dirs: list[str | Path]):
    for raw in case_dirs:
        base = Path(raw)
        if not base.is_dir():
            continue
        for path in sorted(base.glob("*.yaml")):
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError) as exc:
                observe_swallowed("precondition_soak._iter_cases", exc)
                continue
            if isinstance(data, dict) and data.get("case_id"):
                yield base.name, data


def _precondition_text(preconditions: Any) -> str:
    items = preconditions if isinstance(preconditions, list) else [preconditions]
    parts = []
    for item in items:
        if isinstance(item, dict):
            parts.append(str(item.get("capability") or item.get("text") or ""))
        elif item not in (None, ""):
            parts.append(str(item))
    return " | ".join(part for part in parts if part)


def select_l2l3_cases(case_dirs: list[str | Path], *, limit: int = 20) -> list[dict[str, Any]]:
    """按复杂度级别筛 L2/L3 用例,case_id 去重,最多取 limit 条。"""
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source, case in _iter_cases(case_dirs):
        case_id = str(case.get("case_id") or "")
        if not case_id or case_id in seen:
            continue
        level = str(assess_case_complexity(case).get("level") or "")
        if level not in L2L3_LEVELS:
            continue
        seen.add(case_id)
        action = case.get("action") if isinstance(case.get("action"), dict) else {}
        selected.append({
            "case_id": case_id,
            "title": str(case.get("title") or ""),
            "level": level,
            "capability": str(action.get("capability") or ""),
            "precondition": _precondition_text(case.get("preconditions")),
            "source": source,
        })
        if len(selected) >= int(limit):
            break
    return selected


def assign_roles(cases: list[dict[str, Any]],
                 roles: tuple[str, ...] = ROLES) -> list[dict[str, Any]]:
    """按 roles 轮转给每条用例指派角色;source 记为 system(不改原输入)。"""
    names = [str(role) for role in roles if str(role)]
    if not names:
        raise ValueError("roles 不能为空")
    out: list[dict[str, Any]] = []
    for index, case in enumerate(cases):
        item = dict(case)
        item["role"] = names[index % len(names)]
        item["system"] = str(case.get("source") or case.get("system") or "")
        out.append(item)
    return out


def _seed_rows(case: dict[str, Any]) -> list[dict[str, Any]]:
    return [{
        "case_id": str(case.get("case_id") or ""),
        "level": str(case.get("level") or ""),
        "role": str(case.get("role") or ""),
        "capability": str(case.get("capability") or ""),
        "status": "prepared",
        "marker": "{marker}",
    }]


def build_seed_recipe(case: dict[str, Any]) -> dict[str, Any]:
    """挂给用例的 ``db_seed`` fixture recipe(前置造数声明)。"""
    return {
        "kind": "db_seed",
        "db": "aux",
        "table": PRECONDITION_TABLE,
        "allowed_tables": [PRECONDITION_TABLE],
        "marker_column": "marker",
        "rows": _seed_rows(case),
        "max_rows": MAX_ROWS,
        "ref_column": "case_id",
        "value_column": "id",
    }


def seed_capability_spec(case: dict[str, Any]) -> dict[str, Any]:
    """把一条用例的前置造数表达成 capability 契约(失败可定位到 capability/action)。"""
    recipe = build_seed_recipe(case)
    return {
        "capability": f"precondition.{case.get('case_id') or 'unknown'}",
        "domain": "precondition",
        "version": "1.0",
        "preconditions": ["测试库可写且只落 AUTOTEST_ 命名空间", "目标表在 allowed_tables 白名单内"],
        "idempotency": "round_scoped",
        "allowed_tables": [PRECONDITION_TABLE],
        "actions": [
            {"type": "db_write", "name": "seed_precondition",
             "table": PRECONDITION_TABLE, "marker_column": "marker",
             "rows": recipe["rows"], "max_rows": MAX_ROWS},
            {"type": "db_verify", "name": "readback", "table": PRECONDITION_TABLE,
             "query": f"SELECT case_id, role FROM {ident(PRECONDITION_TABLE, label='table')} "
                     f"WHERE marker = :marker",
             "expect": {"rows": 1}},
        ],
        "outputs": ["row_id"],
        "cleanup": [{"type": "delete_by_marker", "table": PRECONDITION_TABLE,
                     "column": "marker"}],
        "evidence": ["db_rows", "residue_scan"],
    }


def _guard(client: Any, allowed_tables: list[str]) -> DbWriteGuard:
    return DbWriteGuard(client, allowed_tables=allowed_tables,
                        marker_columns={PRECONDITION_TABLE: "marker"},
                        max_rows=MAX_ROWS, environment="test")


def run_precondition_soak(cases: list[dict[str, Any]], *, run_id: str, rounds: int = 5,
                          factory: Any, readonly: Any) -> dict[str, Any]:
    """cases(已 assign_roles) × rounds 轮:capability 造数 → 回读角色 → 清理 → 残留门禁。"""
    if not cases:
        raise ValueError("没有可用的 L2/L3 用例")
    if int(rounds) < 1:
        raise ValueError("rounds 必须 ≥1")
    ledgers: dict[str, dict[str, Any]] = {}

    def prepare(case: dict[str, Any], marker: str, round_index: int) -> None:
        spec = seed_capability_spec(case)
        client = factory()
        try:
            guard = _guard(client, [PRECONDITION_TABLE])
            result = run_capability(spec, inputs={"marker": marker}, db=client, guard=guard)
        finally:
            with contextlib.suppress(Exception):
                client.close()
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error") or "capability 造数失败"))
        sample = (result.get("outputs", {}).get("readback") or {}).get("sample") or []
        roles = {str(row.get("role") or "") for row in sample if isinstance(row, dict)}
        if str(case.get("role") or "") not in roles:
            raise RuntimeError(
                f"capability {spec['capability']} 回读角色不符: 期望 {case.get('role')!r}, "
                f"实际 {sorted(roles)}")
        ledgers[marker] = {"fixtures": {"precondition": {
            "source": {"type": "db_seed", "db": "aux", "table": PRECONDITION_TABLE},
            "cleanup": [{"table": PRECONDITION_TABLE, "column": "marker", "marker": marker}],
        }}}

    def cleanup(case: dict[str, Any], marker: str) -> None:
        entry = ledgers.pop(marker, None)
        if entry is None:
            return
        outcome = cleanup_seeded(entry, db_factory=lambda *_a, **_k: factory())
        if outcome.get("errors"):
            raise RuntimeError("; ".join(str(item) for item in outcome["errors"]))

    def residue_check() -> list[dict[str, Any]]:
        return scan_residue(readonly, [(PRECONDITION_TABLE, "marker")])

    matrix = {
        "label": f"{len(cases)} 条 L2/L3 用例 × {int(rounds)} 次",
        "systems": sorted({str(case.get("system") or "") for case in cases}),
        "cases_per_system": len(cases),
        "rounds": int(rounds),
        "cases": cases,
        "executions": len(cases) * int(rounds),
    }
    return run_template_soak(matrix, run_id=run_id, prepare_case=prepare,
                             cleanup_case=cleanup, residue_check=residue_check)


def _localized(result: dict[str, Any], capability: str) -> bool:
    error = str(result.get("error") or "")
    action = result.get("failed_action") if isinstance(result.get("failed_action"), dict) else {}
    return bool(not result.get("ok") and action and capability in error
                and str(action.get("type") or "") in error)


def failure_localization_drill(case: dict[str, Any], *, run_id: str, rounds: int = 5,
                               factory: Any) -> dict[str, Any]:
    """负向演练:两种造数失败都必须带 capability 名 + failed_action;演练后清理归零。"""
    marker = make_round_marker(str(case.get("case_id") or "drill"), run_id=run_id,
                               round_index=int(rounds) + 1)
    spec = seed_capability_spec(case)

    def _run(spec_override: dict[str, Any], allowed_tables: list[str]) -> dict[str, Any]:
        client = factory()
        try:
            guard = _guard(client, allowed_tables)
            return run_capability(spec_override, inputs={"marker": marker},
                                  db=client, guard=guard)
        finally:
            with contextlib.suppress(Exception):
                client.close()

    def _cleanup() -> int:
        client = factory()
        try:
            guard = _guard(client, [PRECONDITION_TABLE])
            return int(guard.delete(PRECONDITION_TABLE, marker=marker))
        finally:
            with contextlib.suppress(Exception):
                client.close()

    rejected = _run(spec, ["other_table"])
    mismatched_spec = copy.deepcopy(spec)
    mismatched_spec["actions"][1]["expect"] = {"rows": 2}
    mismatched = _run(mismatched_spec, [PRECONDITION_TABLE])
    with contextlib.suppress(Exception):
        _cleanup()

    def _brief(result: dict[str, Any]) -> dict[str, Any]:
        return {"ok": bool(result.get("ok")),
                "failed_action": result.get("failed_action"),
                "error": str(result.get("error") or ""),
                "localized": _localized(result, str(spec["capability"]))}

    write = _brief(rejected)
    read = _brief(mismatched)
    return {"capability": spec["capability"], "marker": marker,
            "localized": bool(write["localized"] and read["localized"]),
            "db_write_rejected": write, "readback_mismatch": read}


def summarize_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "levels": dict(sorted(Counter(str(c.get("level") or "") for c in cases).items())),
        "roles": dict(sorted(Counter(str(c.get("role") or "") for c in cases).items())),
    }
