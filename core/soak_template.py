"""soak 模板(方案 v1.6 §3.12 ⑤):固定「3 系统 × 20 用例 × 5 次」。

每一轮的每一条用例都用 ``make_round_marker`` 生成互不相同的
``AUTOTEST_<run_id>_r<轮次>_<case>`` 命名空间,准备 → 验证 → 清理闭环后,
再在轮末做残留门禁(``residue_check``);任何用例失败或轮末残留非 0 都判 soak 失败。
编排复用 ``core.soak.run_soak``(约定 repetitions=5)。
"""
from __future__ import annotations

from typing import Any, Callable

from .marker import make_round_marker
from .soak import run_soak

TPL_SYSTEMS = 3
TPL_CASES_PER_SYSTEM = 20
TPL_ROUNDS = 5
TEMPLATE_LABEL = "3 系统 × 20 用例 × 5 次"
LEVELS = ("L2", "L3")
ROLES = ("operator", "approver", "auditor")


def build_soak_matrix(
    systems: list[str],
    *,
    cases_per_system: int = TPL_CASES_PER_SYSTEM,
    rounds: int = TPL_ROUNDS,
    roles: tuple[str, ...] = ROLES,
    levels: tuple[str, ...] = LEVELS,
) -> dict[str, Any]:
    """构建 soak 矩阵:每个系统 N 条 L2/L3 用例(按角色轮转),默认 20 条 × 5 轮。"""
    names = [str(name).strip() for name in systems if str(name).strip()]
    if len(names) != TPL_SYSTEMS:
        raise ValueError(f"soak 模板固定 {TPL_SYSTEMS} 系统,收到 {len(names)} 个")
    if cases_per_system < 1 or rounds < 1:
        raise ValueError("cases_per_system 与 rounds 必须 ≥1")
    if not roles or not levels:
        raise ValueError("roles / levels 不能为空")
    cases: list[dict[str, Any]] = []
    for system in names:
        for index in range(cases_per_system):
            cases.append({
                "system": system,
                "case_id": f"{system}-C{index + 1:02d}",
                "level": levels[index % len(levels)],
                "role": roles[index % len(roles)],
            })
    return {
        "label": TEMPLATE_LABEL,
        "systems": names,
        "cases_per_system": cases_per_system,
        "rounds": rounds,
        "cases": cases,
        "executions": len(cases) * rounds,
    }


def run_template_soak(
    matrix: dict[str, Any],
    *,
    run_id: str,
    prepare_case: Callable[[dict[str, Any], str, int], Any],
    cleanup_case: Callable[[dict[str, Any], str], Any],
    residue_check: Callable[[], list[dict[str, Any]]],
) -> dict[str, Any]:
    """按矩阵跑满 rounds 轮;每轮每用例独立 marker,失败也在 finally 里清理。"""
    cases = list(matrix.get("cases") or [])
    if not cases:
        raise ValueError("matrix 没有用例")
    rounds = int(matrix.get("rounds") or TPL_ROUNDS)

    def round_factory(round_index: int) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for case in cases:
            marker = make_round_marker(str(case["case_id"]), run_id=run_id,
                                       round_index=round_index)
            entry: dict[str, Any] = {
                "system": case.get("system", ""), "case_id": case.get("case_id", ""),
                "role": case.get("role", ""), "level": case.get("level", ""),
                "marker": marker, "passed": False,
            }
            try:
                prepare_case(case, marker, round_index)
                entry["passed"] = True
            except Exception as exc:  # noqa: BLE001 — 失败要落到报告,继续跑其余用例
                entry["error"] = str(exc)[:200] or exc.__class__.__name__
            finally:
                try:
                    cleanup_case(case, marker)
                except Exception as exc:  # noqa: BLE001
                    entry["cleanup_error"] = str(exc)[:200] or exc.__class__.__name__
                    entry["passed"] = False
            results.append(entry)
        residue = list(residue_check() or [])
        passed_cases = sum(1 for item in results if item["passed"])
        return {
            "passed": passed_cases == len(results) and not residue,
            "round_index": round_index,
            "executions": len(results),
            "passed_cases": passed_cases,
            "residue_count": len(residue),
            "residue": residue[:20],
            "cases": results,
        }

    soak = run_soak(round_factory, repetitions=rounds)
    round_results = soak["results"]
    residue_total = sum(int(item.get("residue_count") or 0) for item in round_results)
    failures = [
        {"round": item.get("round_index"), "system": case.get("system", ""),
         "case_id": case.get("case_id", ""), "role": case.get("role", ""),
         "marker": case.get("marker", ""), "error": case.get("error", ""),
         "cleanup_error": case.get("cleanup_error", "")}
        for item in round_results
        for case in item.get("cases") or [] if not case.get("passed")
    ]
    markers = [case.get("marker") for item in round_results
               for case in item.get("cases") or [] if case.get("marker")]
    return {
        "template": {"label": matrix.get("label", TEMPLATE_LABEL),
                     "systems": list(matrix.get("systems") or []),
                     "cases_per_system": matrix.get("cases_per_system"),
                     "rounds": rounds, "executions": matrix.get("executions")},
        "run_id": run_id,
        "passed": bool(soak["passed"]) and residue_total == 0 and not failures,
        "soak_runs": soak["repetitions"],
        "executions": sum(int(item.get("executions") or 0) for item in round_results),
        "distinct_markers": len(set(markers)),
        "residue_total": residue_total,
        "failures": failures,
        "rounds": round_results,
    }
