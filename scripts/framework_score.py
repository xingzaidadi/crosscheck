"""Score framework maturity separately from business-suite readiness.

框架分 = 五项均分,每项都取自 onboarding 产物里的实测结果,不认"文件存在"即得分:
  completeness   每条非 manual 用例都有 canonical/binding/oracle/readiness 记录,缺口可解释
  gap_closure    计划项(binding/oracle/有前置的 fixture)中被证据自动闭合的比例(连续值)
  migration      cross_system_report 经实测对比且通过(PENDING_COMPARE 记 0)
  determinism    同输入重复规划指纹一致
  boundary       边界审计实际跑过且通过(未跑记 0)
未实测的项计 0 并列入 unmeasured,不默认给分。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


_OPEN_BINDING = {"REVIEW_REQUIRED", "CANDIDATE"}


def _closure(bindings, oracles, fixtures) -> dict:
    """被证据闭合的计划项占比。manual 层不计;无前置条件的 fixture 不计。
    CANDIDATE(只有未核验的候选目标,缺口仍在)不算闭合。"""
    items = [b.get("status") not in _OPEN_BINDING for b in bindings or [] if b.get("layer") != "manual"]
    items += [o.get("status") != "REVIEW_REQUIRED" for o in oracles or [] if o.get("layer") != "manual"]
    items += [bool(f.get("preferred_strategy")) for f in fixtures or []
              if (f.get("source_condition") or "none") != "none"]
    return {"planned": len(items), "closed": sum(items),
            "rate": round(sum(items) / len(items), 4) if items else 0.0}


def score_onboarding(path: str | Path) -> dict:
    root = Path(path)

    def _load(name: str):
        p = root / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    intake = _load("intake.json") or {}
    readiness = _load("readiness.json") or []
    gaps = _load("gap_report.json") or {}
    audit = _load("audit.json") or {}
    cases = max(1, int(intake.get("case_count", 0)))
    ready = sum(item.get("status") == "READY" for item in readiness)

    matrix = _load("intent_matrix.json") or []
    needed = {c.get("case_id") for c in matrix
              if isinstance(c, dict) and set(c.get("required_layers") or []) != {"manual"}}

    def _cover(items) -> bool:
        ids = {i.get("case_id") for i in items if isinstance(i, dict)} if isinstance(items, list) else set()
        return bool(needed) and needed <= ids if matrix else len(ids) >= cases

    canon_dir = root / "canonical_suite"
    canon_files = list(canon_dir.glob("*.json")) if canon_dir.is_dir() else []
    bindings = _load("binding_candidates/all.json")
    oracles = _load("oracle_plan.json")
    fixtures = _load("fixture_requirements.json")
    completeness_checks = {
        "canonical_model": len(canon_files) == cases == len(matrix or canon_files),
        "capability_discovery": bool((_load("capability_graph.json") or {}).get("capabilities")),
        "fixture_planning": isinstance(fixtures, list),
        "binding_planning": _cover(bindings),
        "oracle_planning": _cover(oracles),
        "readiness": _cover(readiness) and all(i.get("status") for i in readiness),
        "gap_explainability": all(item.get("type") and item.get("reason") for item in gaps.get("gaps", [])),
    }
    closure = _closure(bindings, oracles, fixtures)
    migration = _load("cross_system_report.json") or {}
    boundary = _load("framework_boundary_audit.json") or _load("business_leakage_report.json") or {}
    framework = {
        "completeness": round(sum(completeness_checks.values()) / len(completeness_checks), 4),
        "gap_closure": closure["rate"],
        "migration": 1.0 if migration.get("status") == "COMPARED" and migration.get("passed") else 0.0,
        "determinism": 1.0 if audit.get("deterministic") else 0.0,
        "boundary": 1.0 if boundary.get("passed") and "checked" in boundary else 0.0,
    }
    unmeasured = [name for name, ok in (("migration", migration.get("status") == "COMPARED"),
                                        ("boundary", "checked" in boundary)) if not ok]
    business = {
        "case_import_completeness": 1.0 if len(readiness) == cases else 0.0,
        "ready_rate": ready / cases,
        "blocked_rate": (cases - ready) / cases,
        "gap_count": gaps.get("total", 0),
    }
    return {"schema_version": 2, "framework_score": round(sum(framework.values()) / len(framework) * 100, 1),
            "framework_dimensions": framework, "completeness_checks": completeness_checks,
            "gap_closure": closure, "unmeasured": unmeasured,
            "business_score": round(ready / cases * 100, 1), "business_dimensions": business}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("onboarding_dir")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()
    result = score_onboarding(args.onboarding_dir)
    output = Path(args.output) if args.output else Path(args.onboarding_dir) / "dual_score.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
