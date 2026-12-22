"""crosscheck adversarial-gen —— 负向/对抗用例扩源(约束 + 契约 + 状态机)。

  python scripts/adversarial_gen.py --constraints constraints.json --out neg.json
  python scripts/adversarial_gen.py --contract contract.json --out neg.json --cases-out dir/

--contract:contract-ingest 产出的契约 JSON(Contract.to_dict();顶层可带 state_machine);
--constraints:字段约束 JSON({column: {required, enum, type}},或
  {"constraints": {...}, "state_machine": {...}});
--out:负向清单 JSON;--cases-out:同时输出 v2 负向用例 YAML(ADV-*.yaml,可被 validate_v2 通过)。
两者可同时给出,结果合并后统一编号 ADV-001…。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.adversarial import (  # noqa: E402
    gen_from_contract,
    gen_invalid,
    gen_state_invalid,
    to_v2_case,
)
from core.case_v2 import validate_v2  # noqa: E402
from core.provenance import git_commit  # noqa: E402


def _load(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run(*, contract: str | None = None, constraints: str | None = None,
        out: str | None = None, cases_out: str | None = None) -> dict:
    items: list[dict] = []
    sources: list[str] = []
    if contract:
        data = _load(contract)
        if isinstance(data, dict):
            items.extend(gen_from_contract(data))
        sources.append(str(contract))
    if constraints:
        data = _load(constraints)
        machine = None
        if isinstance(data, dict) and "state_machine" in data:
            data = dict(data)
            machine = data.pop("state_machine")
        if isinstance(data, dict) and isinstance(data.get("constraints"), dict):
            data = data["constraints"]
        for item in gen_invalid(data if isinstance(data, dict) else {}):
            items.append({"endpoint": "", "method": "POST", "path": "",
                          "field": item["column"], "invalid_value": item["value"],
                          "kind": item["kind"], "why": item["why"]})
        if machine:
            for item in gen_state_invalid(machine):
                items.append({"endpoint": "state_machine", "method": "", "path": "", **item})
        sources.append(str(constraints))

    for index, item in enumerate(items, 1):
        item["case_id"] = f"ADV-{index:03d}"
        item.setdefault("source", sources[0] if sources else "")

    by_kind: dict[str, int] = {}
    for item in items:
        kind = str(item.get("kind") or "unknown")
        by_kind[kind] = by_kind.get(kind, 0) + 1

    report: dict = {
        "total": len(items),
        "by_kind": by_kind,
        "sources": sources,
        "out": str(Path(out).resolve()) if out else "",
        "cases_out": str(Path(cases_out).resolve()) if cases_out else "",
        "invalid_cases": [],
        "items": items,
    }

    if out:
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if cases_out:
        cases_dir = Path(cases_out)
        cases_dir.mkdir(parents=True, exist_ok=True)
        commit = git_commit(ROOT)
        source_file = sources[0] if sources else ""
        for item in items:
            case = to_v2_case(item, source_file=source_file, commit=commit)
            errors = validate_v2(case)
            if errors:
                report["invalid_cases"].append({"case_id": case["case_id"], "errors": errors})
                continue
            (cases_dir / f"{case['case_id']}.yaml").write_text(
                yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
        (cases_dir / "_adversarial-report.json").write_text(
            json.dumps({key: report[key] for key in
                        ("total", "by_kind", "sources", "cases_out", "invalid_cases")},
                       ensure_ascii=False, indent=2), encoding="utf-8")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="负向/对抗用例扩源(约束/契约/状态机)")
    parser.add_argument("--contract", help="contract-ingest 产出的契约 JSON")
    parser.add_argument("--constraints", help="字段约束 JSON(column/required/enum/type)")
    parser.add_argument("--out", help="负向用例 JSON 输出路径")
    parser.add_argument("--cases-out", dest="cases_out", help="负向 v2 用例目录(可选)")
    args = parser.parse_args()
    if not args.contract and not args.constraints:
        print("至少需要 --contract 或 --constraints 之一", file=sys.stderr)
        return 2
    report = run(contract=args.contract, constraints=args.constraints,
                 out=args.out, cases_out=args.cases_out)
    print(json.dumps({key: report[key] for key in
                      ("total", "by_kind", "sources", "out", "cases_out", "invalid_cases")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
