'''Compare two onboarding runs of the same core and emit a measured migration report.

passed 由实测决定:产物齐全、目录与字段结构一致、两次运行均确定性、输入确为两个不同系统、
两次运行使用同一份 core(core_fingerprint 相等)。缺口类型分布与就绪率只记录,不参与判定。
'''
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

REQUIRED = ['capability_graph.json', 'coverage_matrix.json', 'fixture_requirements.json',
            'binding_candidates/all.json', 'oracle_plan.json', 'readiness.json', 'gap_report.json']
FIELD_SOURCES = ('readiness.json', 'oracle_plan.json', 'binding_candidates/all.json')
GENERATED = {'cross_system_report.json', 'seven_stage_audit.json', 'dual_score.json',
             'framework_boundary_audit.json'}


def _load(root: Path, name: str):
    p = root / name
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else None


def _keys(items) -> set:
    out: set = set()
    for item in items or []:
        if isinstance(item, dict):
            out |= set(item)
    return out


def _layout(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*')
                  if p.is_file() and p.parent.name != 'canonical_suite' and p.name not in GENERATED)


def _stats(root: Path) -> dict:
    readiness = _load(root, 'readiness.json') or []
    gaps = (_load(root, 'gap_report.json') or {}).get('gaps', [])
    n = len(readiness)
    ready = sum(i.get('status') == 'READY' for i in readiness)
    return {'path': str(root), 'case_count': n, 'ready_rate': round(ready / n, 4) if n else 0.0,
            'gap_total': len(gaps),
            'gap_types': dict(sorted(Counter(str(g.get('type')) for g in gaps).items()))}


def compare(first: str | Path, second: str | Path) -> dict:
    first, second = Path(first), Path(second)
    missing = {'first': [n for n in REQUIRED if not (first / n).exists()],
               'second': [n for n in REQUIRED if not (second / n).exists()]}
    audit_a, audit_b = _load(first, 'audit.json') or {}, _load(second, 'audit.json') or {}
    intake_a, intake_b = _load(first, 'intake.json') or {}, _load(second, 'intake.json') or {}
    field_diff = {}
    for name in FIELD_SOURCES:
        ka, kb = _keys(_load(first, name)), _keys(_load(second, name))
        if ka and kb and ka != kb:
            field_diff[name] = {'only_first': sorted(ka - kb), 'only_second': sorted(kb - ka)}
    gk_a = _keys((_load(first, 'gap_report.json') or {}).get('gaps'))
    gk_b = _keys((_load(second, 'gap_report.json') or {}).get('gaps'))
    if gk_a and gk_b and gk_a != gk_b:
        field_diff['gap_report.json'] = {'only_first': sorted(gk_a - gk_b), 'only_second': sorted(gk_b - gk_a)}
    core_a, core_b = audit_a.get('core_fingerprint', ''), audit_b.get('core_fingerprint', '')
    checks = {
        'outputs_present': not missing['first'] and not missing['second'],
        'layout_equal': _layout(first) == _layout(second),
        'field_schema_equal': not field_diff,
        'both_deterministic': bool(audit_a.get('deterministic')) and bool(audit_b.get('deterministic')),
        'systems_distinct': bool(intake_a.get('fingerprint')) and intake_a.get('fingerprint') != intake_b.get('fingerprint'),
        'same_core': bool(core_a) and core_a == core_b,
    }
    result = {'schema_version': 1, 'status': 'COMPARED', 'passed': all(checks.values()), 'checks': checks,
              'systems': [_stats(first), _stats(second)], 'field_diff': field_diff,
              'core_fingerprint': core_a if core_a == core_b else [core_a, core_b],
              'required_outputs': REQUIRED, 'missing': missing}
    for root in (first, second):
        (root / 'cross_system_report.json').write_text(json.dumps(result, ensure_ascii=False, indent=2,
                                                                  sort_keys=True), encoding='utf-8')
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('first')
    parser.add_argument('second')
    args = parser.parse_args()
    result = compare(args.first, args.second)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
