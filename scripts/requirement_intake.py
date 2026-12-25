"""crosscheck requirement-intake —— PRD/需求文本 → 结构化条目、未决问题、v2 用例草稿与覆盖报告。

  python scripts/requirement_intake.py --prd docs/prd.md --out workspace/reports/requirement-intake
  python scripts/requirement_intake.py --prd docs/prd.md --candidates llm-candidates.json \\
      --cases workspace/cases/generated/cost-baseline --out workspace/reports/requirement-intake

输入:
  --prd          PRD/需求文本文件(.md/.txt,UTF-8)
  --candidates   外部(LLM)候选 JSON(list 或 {"candidates": [...]}),每条必须带 source_quote
                 且去首尾空白后是 PRD 子串;不合法候选记入 rejected
  --cases        已有 v2 用例文件/目录;给出时覆盖统计基于已有用例(缺省用本次草稿)
输出:
  --out          目录:写 intake.json / coverage.json / coverage.md / drafts.yaml(有草稿时)
  --cases-out    单独写用例草稿(.yaml 或 .json)
  --json         在 stdout 打印完整结果 JSON

行为与 core.requirement_intake 一致:缺页面事实或角色 → NEEDS_INPUT + blocking 未决问题;
只有 ready 条目才转成 v2 用例草稿;覆盖统计按 P0/P1 条目对账。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_execution import load_compiled_cases  # noqa: E402
from core.requirement_intake import (  # noqa: E402
    RULE_PATTERNS,
    coverage_report,
    draft_cases,
    extract_requirements,
    ingest_candidates,
    render_coverage_markdown,
    write_coverage_report,
)


def _intake_from_ingested(ingested: dict, *, source: str = "prd",
                          module: str = "") -> dict:
    """把 ingest_candidates 的结果组装成与 extract_requirements 同形的 intake。"""
    items = ingested["accepted"]
    open_questions: list[dict] = []
    needs_input: list[str] = []
    rule_counts: dict[str, int] = {rule: 0 for rule in RULE_PATTERNS}
    for item in items:
        if module and not item.get("module"):
            item["module"] = module
        req_id = str(item.get("req_id") or "")
        rule_counts[str(item.get("rule") or "")] = rule_counts.get(str(item.get("rule") or ""), 0) + 1
        if not item.get("page_facts"):
            open_questions.append({
                "req_id": req_id, "kind": "question", "severity": "blocking",
                "text": "缺少页面事实：材料未指明条目所在页面或页面展示位置",
            })
        if not item.get("role"):
            open_questions.append({
                "req_id": req_id, "kind": "question", "severity": "blocking",
                "text": "缺少角色：材料未指明该条目的执行角色",
            })
        if not item.get("data_preconditions"):
            open_questions.append({
                "req_id": req_id, "kind": "question", "severity": "info",
                "text": "未声明数据前提：执行前需确认所需测试数据",
            })
        if str(item.get("status") or "") != "ready":
            needs_input.append(req_id)
    return {
        "schema_version": 1,
        "source": source,
        "total": len(items),
        "items": items,
        "open_questions": open_questions,
        "needs_input": needs_input,
        "rule_counts": rule_counts,
    }


def _write_drafts(drafts: list[dict], target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".json":
        target.write_text(json.dumps(drafts, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    else:
        target.write_text(yaml.safe_dump(drafts, allow_unicode=True, sort_keys=False),
                          encoding="utf-8")
    return target


def run(prd: str | Path, *, candidates: str | Path | None = None,
        cases: str | Path | None = None, source: str = "prd", module: str = "",
        out: str | Path | None = None, cases_out: str | Path | None = None) -> dict:
    prd_path = Path(prd)
    if not prd_path.is_file():
        raise FileNotFoundError(f"PRD 文件不存在: {prd_path}")
    prd_text = prd_path.read_text(encoding="utf-8-sig")

    rejected: list[dict] = []
    if candidates:
        raw = json.loads(Path(candidates).read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            raw = raw.get("candidates") or []
        if not isinstance(raw, list):
            raise ValueError("--candidates 必须是 JSON 数组或 {\"candidates\": [...]}")
        ingested = ingest_candidates(raw, prd_text=prd_text)
        rejected = list(ingested["rejected"])
        intake = _intake_from_ingested(ingested, source=source, module=module)
    else:
        intake = extract_requirements(prd_text, source=source, module=module)

    drafts = draft_cases(intake)
    if cases:
        case_list = load_compiled_cases(cases)
    else:
        case_list = drafts
    coverage = coverage_report(intake, case_list)

    written: dict[str, str] = {}
    if out:
        out_dir = Path(out)
        out_dir.mkdir(parents=True, exist_ok=True)
        intake_path = out_dir / "intake.json"
        intake_path.write_text(json.dumps(intake, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        written["intake"] = str(intake_path)
        written["coverage"] = str(write_coverage_report(coverage, out_dir / "coverage.json"))
        markdown_path = out_dir / "coverage.md"
        markdown_path.write_text(render_coverage_markdown(coverage), encoding="utf-8")
        written["coverage_markdown"] = str(markdown_path)
        if drafts:
            written["drafts"] = str(_write_drafts(drafts, out_dir / "drafts.yaml"))
    if cases_out:
        written["cases_out"] = str(_write_drafts(drafts, Path(cases_out)))

    return {
        "schema_version": 1,
        "source": source,
        "prd": str(prd_path),
        "intake": intake,
        "rejected": rejected,
        "drafts": drafts,
        "coverage": coverage,
        "written": written,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PRD/需求文本 → 结构化条目、用例草稿与覆盖报告")
    parser.add_argument("--prd", required=True, help="PRD/需求文本文件(.md/.txt)")
    parser.add_argument("--source", default="prd", help="来源标识(默认 prd)")
    parser.add_argument("--module", default="", help="模块名(写入条目)")
    parser.add_argument("--candidates", help="外部候选 JSON(list 或 {\"candidates\": [...]})")
    parser.add_argument("--cases", help="已有 v2 用例文件/目录(缺省用本次草稿统计覆盖)")
    parser.add_argument("--cases-out", dest="cases_out", help="用例草稿输出路径(.yaml/.json)")
    parser.add_argument("--out", help="输出目录(intake.json/coverage.json/coverage.md/drafts.yaml)")
    parser.add_argument("--json", action="store_true", help="在 stdout 打印完整结果 JSON")
    args = parser.parse_args(argv)
    try:
        result = run(args.prd, candidates=args.candidates, cases=args.cases,
                     source=args.source, module=args.module, out=args.out,
                     cases_out=args.cases_out)
    except (FileNotFoundError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    intake, coverage = result["intake"], result["coverage"]
    blocking = sum(1 for q in intake.get("open_questions") or []
                   if str(q.get("severity") or "") == "blocking")
    print(f"条目总数 {intake['total']}：ready {coverage['ready']} / "
          f"NEEDS_INPUT {coverage['needs_input']}（blocking 问题 {blocking}）")
    print("规则分布: " + "、".join(f"{key}={value}"
                                   for key, value in (intake.get("rule_counts") or {}).items()))
    print(f"用例草稿 {len(result['drafts'])} 条（仅 ready 条目）；候选拒绝 {len(result['rejected'])} 条")
    print(f"P0 覆盖 {coverage['p0_covered']}/{coverage['p0_total']}，"
          f"P1 覆盖 {coverage['p1_covered']}/{coverage['p1_total']}，"
          f"覆盖率 {coverage['coverage']}")
    if coverage.get("uncovered"):
        print("未覆盖 P0/P1: " + "、".join(str(item) for item in coverage["uncovered"]))
    for key, path in result["written"].items():
        print(f"已写入 {key}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
