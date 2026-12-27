"""crosscheck scenario —— 场景分类矩阵 / 边界值生成 / 执行集推荐 / 人工覆盖 / 调度(方案 v1.6 §3.6 二.2)。

用法:
  # 覆盖矩阵(模块 × 8 类场景)+ 缺口
  python scripts/scenario_taxonomy.py matrix --cases cases/ [--out report.md|matrix.json] [--json]
  # 从 requirement_model(或 PRD 文本)批量生成边界值 v2 草稿用例
  python scripts/scenario_taxonomy.py boundary --model model.json [--module m] [--out boundary.yaml]
  # 风险分 × 覆盖缺口 × 历史缺陷 × 变更影响 → 推荐执行集/回归范围
  python scripts/scenario_taxonomy.py select --cases cases/ [--coverage matrix.json]
         [--change-impact order,pay] [--risk-config risk.yaml] [--top N] [--min-priority P1]
         [--out selection.json] [--json]
  # 人工 level 覆盖(必须填理由与操作人,追加审计 risk_override_audit.jsonl)
  python scripts/scenario_taxonomy.py override --case-id CASE-1 --level P0
         --reason "线上资损" --actor tester [--cases cases/a.yaml] [--out ...] [--audit ...]
  # 按风险排序后分批(写用例独占批次)
  python scripts/scenario_taxonomy.py schedule --cases cases/ [--workers 2] [--json]
  # 一键:矩阵 + 缺口 + 执行集 + 调度(+ 可选边界用例),输出到目录
  python scripts/scenario_taxonomy.py plan --cases cases/ [--model model.json]
         [--change-impact ...] [--risk-config ...] [--top N] [--min-priority P1]
         [--workers 2] --out workspace/reports/scenario-plan [--json]

退出码:0 成功;2 输入/校验错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import requirement_model as rm  # noqa: E402
from core import risk_score as rs  # noqa: E402
from core import scenario_selector as ss  # noqa: E402
from core import scenario_taxonomy as st  # noqa: E402

DEFAULT_OVERRIDE_AUDIT = ss.DEFAULT_OVERRIDE_AUDIT


def _read_structured(path: Path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    return yaml.safe_load(text)


def _cases_from_payload(payload) -> list[dict]:
    if isinstance(payload, list):
        return [case for case in payload if isinstance(case, dict)]
    if isinstance(payload, dict):
        if isinstance(payload.get("cases"), list):
            return [case for case in payload["cases"] if isinstance(case, dict)]
        if "case_id" in payload or "id" in payload:
            return [payload]
    return []


def _load_cases(path: str | Path) -> list[dict]:
    """加载用例(兼容 v1/v2 与 core.case_execution.load_compiled_cases 不返回 v1 的差异)。"""
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"用例路径不存在: {source}")
    if source.is_dir():
        cases: list[dict] = []
        for child in sorted(source.rglob("*")):
            if child.is_file() and child.suffix.lower() in (".yaml", ".yml", ".json"):
                try:
                    cases.extend(_cases_from_payload(_read_structured(child)))
                except (ValueError, yaml.YAMLError) as exc:
                    raise ValueError(f"无法解析用例文件 {child}: {exc}") from exc
        return cases
    return _cases_from_payload(_read_structured(source))


def _write_cases(cases: list[dict], target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".json":
        target.write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    else:
        target.write_text(yaml.safe_dump(cases, allow_unicode=True, sort_keys=False),
                          encoding="utf-8")
    return target


def _write_json(payload, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target


def _load_matrix(coverage: str | Path | None):
    if not coverage:
        return None
    path = Path(coverage)
    if not path.is_file():
        raise FileNotFoundError(f"覆盖矩阵文件不存在: {path}")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, (dict, list)):
        raise ValueError("--coverage 必须是 coverage_matrix 输出的 JSON")
    return data


def _parse_change_impact(raw: str | Path | None):
    if raw in (None, ""):
        return None
    if isinstance(raw, Path) or Path(str(raw)).is_file():
        data = json.loads(Path(raw).read_text(encoding="utf-8-sig"))
        return data
    tokens = [token.strip() for token in str(raw).split(",") if token.strip()]
    return tokens or None


def _load_risk_config(path: str | Path | None) -> dict:
    if path and not Path(path).is_file():
        raise FileNotFoundError(f"风险配置文件不存在: {path}")
    return rs.load_risk_config(path)


def run_matrix(*, cases: str | Path, out: str | Path | None = None) -> dict:
    case_list = _load_cases(cases)
    matrix = st.coverage_matrix(case_list)
    written = None
    if out:
        written = str(st.write_matrix(matrix, out))
    return {"schema_version": 1, "cases": str(cases), "matrix": matrix,
            "gaps": st.coverage_gaps(matrix), "written": written}


def run_boundary(*, model_path: str | Path | None = None, prd: str | Path | None = None,
                 module: str = "", id_prefix: str = "BND",
                 out: str | Path | None = None) -> dict:
    if model_path:
        model = json.loads(Path(model_path).read_text(encoding="utf-8-sig"))
        if not isinstance(model, (dict, list)):
            raise ValueError("--model 必须是 requirement_model JSON")
    elif prd:
        prd_path = Path(prd)
        if not prd_path.is_file():
            raise FileNotFoundError(f"PRD 文件不存在: {prd_path}")
        model = rm.extract_items(prd_path.read_text(encoding="utf-8-sig"),
                                 source_type="prd", module=module)
    else:
        raise ValueError("boundary 需要 --model 或 --prd")
    cases = st.boundary_cases_from_model(model, module=module, id_prefix=id_prefix)
    written = str(_write_cases(cases, Path(out))) if out else None
    return {"schema_version": 1, "total": len(cases), "cases": cases, "written": written}


def run_select(*, cases: str | Path, coverage: str | Path | None = None,
               change_impact=None, risk_config: str | Path | None = None,
               top: int | None = None, min_priority: str | None = None,
               out: str | Path | None = None) -> dict:
    case_list = _load_cases(cases)
    matrix = _load_matrix(coverage)
    config = _load_risk_config(risk_config)
    selection = ss.select_execution_set(
        case_list, risk_config=config, coverage_matrix=matrix,
        change_impact=_parse_change_impact(change_impact), top=top,
        min_priority=min_priority)
    written = str(_write_json(selection, Path(out))) if out else None
    return {"schema_version": 1, "cases": str(cases), "selection": selection,
            "written": written}


def run_override(*, case_id: str, level: str, reason: str, actor: str,
                 cases: str | Path | None = None, out: str | Path | None = None,
                 audit: str | Path | None = None, now: str | None = None) -> dict:
    audit_path = Path(audit) if audit else None
    if not cases:
        record = ss.record_risk_override(case_id, level=level, reason=reason, actor=actor,
                                         audit_path=audit_path, now=now)
        return {"schema_version": 1, "mode": "record_only", "case_id": case_id,
                "record": record, "written": None,
                "audit": str(audit_path or Path(DEFAULT_OVERRIDE_AUDIT))}
    source = Path(cases)
    if source.is_dir():
        raise ValueError("override --cases 需要单个用例文件(目录不支持原位写回)")
    case_list = _load_cases(source)
    target = None
    for case in case_list:
        if str(case.get("case_id") or case.get("id") or "") == str(case_id):
            target = case
            break
    if target is None:
        raise ValueError(f"未找到用例 {case_id}({source})")
    result = ss.apply_risk_override(target, level=level, reason=reason, actor=actor,
                                    audit_path=audit_path, now=now)
    target_path = Path(out) if out else source
    written = str(_write_cases(case_list, target_path))
    return {"schema_version": 1, "mode": "apply", "case_id": case_id,
            "result": result, "written": written,
            "audit": str(audit_path or Path(DEFAULT_OVERRIDE_AUDIT))}


def run_schedule(*, cases: str | Path, workers: int = 1,
                 coverage: str | Path | None = None, change_impact=None,
                 risk_config: str | Path | None = None) -> dict:
    case_list = _load_cases(cases)
    plan = ss.plan_schedule(case_list, workers=workers,
                            risk_config=_load_risk_config(risk_config),
                            coverage_matrix=_load_matrix(coverage),
                            change_impact=_parse_change_impact(change_impact))
    return {"schema_version": 1, "cases": str(cases), "workers": workers, "schedule": plan}


def run_plan(*, cases: str | Path, model_path: str | Path | None = None,
             change_impact=None, risk_config: str | Path | None = None,
             top: int | None = None, min_priority: str | None = None,
             workers: int = 1, out: str | Path | None = None) -> dict:
    case_list = _load_cases(cases)
    matrix = st.coverage_matrix(case_list)
    config = _load_risk_config(risk_config)
    selection = ss.select_execution_set(
        case_list, risk_config=config, coverage_matrix=matrix,
        change_impact=_parse_change_impact(change_impact), top=top,
        min_priority=min_priority)
    schedule = ss.plan_schedule(case_list, workers=workers, risk_config=config,
                                coverage_matrix=matrix,
                                change_impact=_parse_change_impact(change_impact))
    boundary: list[dict] = []
    if model_path:
        model = json.loads(Path(model_path).read_text(encoding="utf-8-sig"))
        if not isinstance(model, (dict, list)):
            raise ValueError("--model 必须是 requirement_model JSON")
        boundary = st.boundary_cases_from_model(model)
    written: dict[str, str] = {}
    if out:
        out_dir = Path(out)
        written["matrix_json"] = str(_write_json(matrix, out_dir / "scenario_matrix.json"))
        written["matrix_md"] = str(st.write_matrix(matrix, out_dir / "scenario_matrix.md"))
        written["selection"] = str(_write_json(selection, out_dir / "selection.json"))
        written["schedule"] = str(_write_json(schedule, out_dir / "schedule.json"))
        if model_path:
            written["boundary"] = str(_write_cases(boundary, out_dir / "boundary.yaml"))
    return {"schema_version": 1, "cases": str(cases), "matrix": matrix,
            "gaps": st.coverage_gaps(matrix), "selection": selection,
            "schedule": schedule, "boundary_cases": boundary, "written": written}


def _print_matrix(matrix: dict) -> None:
    print(f"用例 {matrix['valid_cases']}/{matrix['total_cases']} 合法；"
          f"整体覆盖率 {matrix['overall_coverage']:.0%}；缺口 {len(matrix['gaps'])} 项")
    for gap in matrix["gaps"][:20]:
        print(f"  缺口: {gap['module']} × {gap['scenario_type']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="场景分类矩阵 / 边界值 / 执行集推荐 / 人工覆盖 / 调度")
    sub = parser.add_subparsers(dest="command", required=True)

    matrix = sub.add_parser("matrix", help="输出模块 × 场景类型覆盖矩阵与缺口")
    matrix.add_argument("--cases", required=True, help="用例文件或目录(yaml/json)")
    matrix.add_argument("--out", default=None, help="输出 .md 或 .json")
    matrix.add_argument("--json", action="store_true")

    boundary = sub.add_parser("boundary", help="从 requirement_model 生成边界值 v2 草稿")
    boundary.add_argument("--model", dest="model_path", default=None)
    boundary.add_argument("--prd", default=None)
    boundary.add_argument("--module", default="")
    boundary.add_argument("--id-prefix", dest="id_prefix", default="BND")
    boundary.add_argument("--out", default=None, help="输出 .yaml/.json")
    boundary.add_argument("--json", action="store_true")

    select = sub.add_parser("select", help="推荐执行集/回归范围")
    select.add_argument("--cases", required=True)
    select.add_argument("--coverage", default=None, help="coverage_matrix JSON")
    select.add_argument("--change-impact", dest="change_impact", default=None,
                        help="逗号分隔的变更范围,或 JSON 文件")
    select.add_argument("--risk-config", dest="risk_config", default=None)
    select.add_argument("--top", type=int, default=None)
    select.add_argument("--min-priority", dest="min_priority", default=None,
                        choices=list(ss.PRIORITIES))
    select.add_argument("--out", default=None)
    select.add_argument("--json", action="store_true")

    override = sub.add_parser("override", help="人工 level 覆盖(必须填理由与操作人)")
    override.add_argument("--case-id", dest="case_id", required=True)
    override.add_argument("--level", required=True, choices=list(ss.PRIORITIES))
    override.add_argument("--reason", required=True)
    override.add_argument("--actor", required=True)
    override.add_argument("--cases", default=None, help="单个用例文件;给出时原位写回")
    override.add_argument("--out", default=None, help="写回到指定文件(缺省原位写回)")
    override.add_argument("--audit", default=None, help=f"审计 JSONL(默认 {DEFAULT_OVERRIDE_AUDIT})")
    override.add_argument("--json", action="store_true")

    schedule = sub.add_parser("schedule", help="按风险排序后分批")
    schedule.add_argument("--cases", required=True)
    schedule.add_argument("--workers", type=int, default=1)
    schedule.add_argument("--coverage", default=None)
    schedule.add_argument("--change-impact", dest="change_impact", default=None)
    schedule.add_argument("--risk-config", dest="risk_config", default=None)
    schedule.add_argument("--json", action="store_true")

    plan = sub.add_parser("plan", help="一键:矩阵 + 缺口 + 执行集 + 调度")
    plan.add_argument("--cases", required=True)
    plan.add_argument("--model", dest="model_path", default=None)
    plan.add_argument("--change-impact", dest="change_impact", default=None)
    plan.add_argument("--risk-config", dest="risk_config", default=None)
    plan.add_argument("--top", type=int, default=None)
    plan.add_argument("--min-priority", dest="min_priority", default=None,
                      choices=list(ss.PRIORITIES))
    plan.add_argument("--workers", type=int, default=1)
    plan.add_argument("--out", default=None, help="输出目录")
    plan.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "matrix":
            result = run_matrix(cases=args.cases, out=args.out)
        elif args.command == "boundary":
            result = run_boundary(model_path=args.model_path, prd=args.prd, module=args.module,
                                  id_prefix=args.id_prefix, out=args.out)
        elif args.command == "select":
            result = run_select(cases=args.cases, coverage=args.coverage,
                                change_impact=args.change_impact, risk_config=args.risk_config,
                                top=args.top, min_priority=args.min_priority, out=args.out)
        elif args.command == "override":
            result = run_override(case_id=args.case_id, level=args.level, reason=args.reason,
                                  actor=args.actor, cases=args.cases, out=args.out,
                                  audit=args.audit)
        elif args.command == "schedule":
            result = run_schedule(cases=args.cases, workers=args.workers,
                                  coverage=args.coverage, change_impact=args.change_impact,
                                  risk_config=args.risk_config)
        else:
            result = run_plan(cases=args.cases, model_path=args.model_path,
                              change_impact=args.change_impact, risk_config=args.risk_config,
                              top=args.top, min_priority=args.min_priority,
                              workers=args.workers, out=args.out)
    except (FileNotFoundError, ValueError, KeyError, json.JSONDecodeError,
            yaml.YAMLError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(message, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "matrix":
        _print_matrix(result["matrix"])
    elif args.command == "boundary":
        print(f"边界值草稿用例 {result['total']} 条(全部 draft)")
        for case in result["cases"][:10]:
            print(f"  {case.get('case_id')} | {case.get('title')}")
    elif args.command in ("select", "plan"):
        selection = result["selection"]
        print(f"推荐执行集 {selection['selected_count']}/{selection['total']}；"
              f"门禁 passed={selection['gate']['passed']}")
        for entry in selection["selected"][:10]:
            print(f"  #{entry['rank']} {entry['case_id']} {entry['effective_priority']} "
                  f"score={entry['score']}")
        if args.command == "plan":
            _print_matrix(result["matrix"])
            print(f"调度批次 {len(result['schedule']['batches'])}")
    elif args.command == "override":
        level = result.get("level") or (result.get("result") or {}).get("level", "")
        print(f"已记录 level 覆盖: {result['case_id']} → {level}"
              f"(审计: {result['audit']})")
    elif args.command == "schedule":
        print(f"调度批次 {len(result['schedule']['batches'])}，顺序 {result['schedule']['order']}")
    for key, path in (result.get("written") or {}).items() if isinstance(result.get("written"), dict) else []:
        print(f"已写入 {key}: {path}")
    if result.get("written") and isinstance(result.get("written"), str):
        print(f"已写入: {result['written']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
