"""Compile a prose case file into v2 cases plus a typed unresolved report.

确定性编译;LLM 提案与合同校验均为可选开关,默认不调用模型、不发网络请求。
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_compile import compile_case  # noqa: E402
from core.case_contract import load_schema, validate_contract  # noqa: E402
from core.case_source import read_cases  # noqa: E402
from core.case_v2 import STRICT_OPERATORS  # noqa: E402
from core.expectation_ledger import (  # noqa: E402
    aggregate_expectation_ledgers,
    build_expectation_ledger,
)
from core.llm_compile import (  # noqa: E402
    apply_proposals, compile_case_with_llm, openai_compatible_llm)


def run(cases_file: Path, url: str, out: Path, cases_out: Path,
        llm=None, proposals: dict[str, list] | None = None,
        sources: list[str] | None = None) -> dict:
    raws = read_cases(cases_file)
    out.mkdir(parents=True, exist_ok=True)
    cases_out.mkdir(parents=True, exist_ok=True)
    # 前端源码 → 选择器绑定:编译期直接写进步骤,执行端无需再猜标签。
    bindings: list[dict] = []
    unresolved_labels: list[dict] = []
    if sources:
        from core.source_bindings import extract_bindings
        extracted = extract_bindings(list(sources))
        bindings = extracted["bindings"]
        unresolved_labels = list(extracted.get("unresolved_labels") or [])
    issue_counts: collections.Counter = collections.Counter()
    rows = []
    ledgers: list[dict] = []
    invalid: list[dict] = []
    llm_applied = llm_rejected = llm_already = 0
    binding_steps = 0
    for raw in raws:
        case, issues, audit = compile_case_with_llm(raw, url, llm)
        llm_applied += audit["applied"]
        llm_rejected += len(audit["rejected"])
        llm_already += len(audit.get("already_resolved") or [])
        if proposals and raw.case_id in proposals:
            applied = apply_proposals(case, case["issues"], proposals[raw.case_id])
            case = applied["case"]
            issues = case["issues"]
            llm_applied += len(applied["applied"])
            llm_rejected += len(applied["rejected"])
            llm_already += len(applied["already_resolved"])
        if bindings:
            from core.source_bindings import apply_bindings_to_steps
            case["steps"] = apply_bindings_to_steps(case["steps"], bindings)
            binding_steps += sum(1 for step in case["steps"]
                                 if step.get("selector_source") == "frontend_source")
        errors = validate_contract(case)
        if errors:
            invalid.append({"case_id": raw.case_id, "errors": errors})
            continue
        (cases_out / f"{raw.case_id}.yaml").write_text(
            yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
        for issue in issues:
            issue_counts[issue["code"]] += 1
        strict = [o for o in case["oracles"]
                  if o["proof"] == "ui" and o["operator"] in STRICT_OPERATORS]
        ledger = build_expectation_ledger(case)
        ledgers.append(ledger)
        rows.append({
            "case_id": raw.case_id,
            "title": raw.name,
            "risk": case["risk"],
            "steps": len(case["steps"]),
            "oracles": len(case["oracles"]),
            "strict_oracles": len(strict),
            "proofs": [oracle["proof"] for oracle in case["oracles"]],
            "issues": [issue["code"] for issue in issues],
            "unresolved": [issue["line"] for issue in issues
                           if issue["code"] in {"NOT_OBSERVABLE", "NEEDS_VALUE"}],
            "expectation_total": ledger["total"],
            "expectation_covered": ledger["covered"],
            "expectation_judgeable": ledger["judgeable"],
            "expectation_unresolved": ledger["unresolved"],
            "expectation_coverage": ledger["coverage"],
            "capability_classes": [item["class"] for item in ledger["capability_demand"]],
        })
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": str(cases_file),
        "url": url,
        "cases_total": len(raws),
        "cases_with_oracles": sum(1 for row in rows if row["oracles"]),
        "cases_with_strict_oracles": sum(1 for row in rows if row["strict_oracles"]),
        "write_cases": sum(1 for row in rows if row["risk"] == "write"),
        "oracles_total": sum(row["oracles"] for row in rows),
        "strict_oracles_total": sum(row["strict_oracles"] for row in rows),
        "llm": {"enabled": llm is not None or bool(proposals),
                "applied": llm_applied, "rejected": llm_rejected,
                "already_resolved": llm_already},
        "invalid_cases": invalid,
        "ui_bindings": len(bindings),
        "ui_binding_steps": binding_steps,
        "ui_binding_gaps": {"count": len(unresolved_labels),
                            "items": unresolved_labels[:20]},
        "issue_counts": dict(issue_counts.most_common()),
        "expectations": aggregate_expectation_ledgers(ledgers),
        "cases": rows,
    }
    (out / "compile-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _load_proposals(path: Path) -> dict[str, list]:
    """人工复核过的提案文件:{case_id: [proposal, ...]} 或平铺数组(按 line 归属)。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return {str(key): list(value or []) for key, value in data.items()}
    return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="散文用例 → v2 标准结构 + 未解析清单")
    parser.add_argument("--cases")
    parser.add_argument("--url", default="")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--out")
    parser.add_argument("--cases-out")
    parser.add_argument("--schema", action="store_true", help="打印 v2 合同 JSON Schema 后退出")
    parser.add_argument("--validate", help="校验已编译合同(.json/.yaml)后退出")
    parser.add_argument("--llm", action="store_true",
                        help="启用 LLM 编译 pass(读取 VTA_LLM_BASE_URL/VTA_LLM_API_KEY/VTA_LLM_MODEL)")
    parser.add_argument("--proposals", help="人工复核后的提案文件,离线应用")
    parser.add_argument("--source", action="append", default=[],
                        help="前端源码路径(可重复):抽出选择器绑定并写进编译步骤")
    args = parser.parse_args()

    if args.schema:
        print(json.dumps(load_schema(), ensure_ascii=False, indent=2))
        return 0
    if args.validate:
        path = Path(args.validate).resolve()
        text = path.read_text(encoding="utf-8")
        spec = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
        errors = validate_contract(spec)
        print(json.dumps({"valid": not errors, "errors": errors}, ensure_ascii=False, indent=2))
        return 0 if not errors else 1
    if not args.cases or not args.url:
        parser.error("--cases 与 --url 必填(除非使用 --schema / --validate)")

    workspace = Path(args.workspace).resolve()
    llm = openai_compatible_llm if args.llm else None
    proposals = _load_proposals(Path(args.proposals).resolve()) if args.proposals else None
    report = run(Path(args.cases).resolve(), args.url,
                 Path(args.out).resolve() if args.out else workspace / "reports" / "case-compile",
                 Path(args.cases_out).resolve() if args.cases_out else workspace / "cases" / "compiled",
                 llm=llm, proposals=proposals, sources=args.source)
    print(json.dumps({key: report[key] for key in
                      ("cases_total", "cases_with_oracles", "cases_with_strict_oracles",
                       "write_cases", "oracles_total", "strict_oracles_total",
                       "invalid_cases", "ui_bindings", "issue_counts", "llm",
                       "expectations")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
