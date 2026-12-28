"""crosscheck requirement intake —— PRD/需求文本 → 结构化条目、未决问题、v2 用例草稿与覆盖报告。

  python scripts/requirement_intake.py --prd docs/prd.md --out workspace/reports/requirement-intake
  python scripts/requirement_intake.py --prd docs/prd.md --candidates llm-candidates.json \\
      --cases workspace/cases/generated/cost-baseline --out workspace/reports/requirement-intake
  # Phase 1 需求端(方案 v1.6 §3.3):LLM 抽取(G1–G9 护栏)+ intent_planner v2 草稿 + 疑问清单
  python scripts/requirement_intake.py --prd docs/prd.md --llm --draft \\
      --out workspace/reports/requirement-intake --workspace workspace

输入:
  --prd          PRD/需求文本文件(.md/.txt,UTF-8)
  --candidates   外部(LLM)候选 JSON(list 或 {"candidates": [...]}),每条必须带 source_quote
                 且去首尾空白后是 PRD 子串;不合法候选记入 rejected
  --cases        已有 v2 用例文件/目录;给出时覆盖统计基于已有用例(缺省用本次草稿)
  --llm          走 core.llm_requirement 受护栏的 LLM 抽取(未启用/未配置/超预算时降级为确定性结果)
  --llm-config   LLM 配置文件(YAML/JSON);缺省读环境变量 VTA_LLM_* / ANTHROPIC_*
  --draft        产出 requirement_model 条目模型 + intent_planner v2 草稿(一律 draft)+ 覆盖门禁
                 + remediation task + clarification_loop 疑问清单
输出:
  --out          目录:写 intake.json / coverage.json / coverage.md / drafts.yaml(有草稿时);
                 --llm/--draft 时另写 model.json / plan.json / drafts_v2.yaml / boundary.yaml /
                 requirement_coverage.json / coverage_gate.json / remediation.json / clarifications.md
  --cases-out    单独写用例草稿(.yaml 或 .json;--draft 时写 v2 草稿,否则写 v1 草稿)
  --store        clarification_loop 存储目录(默认 <workspace>/clarifications)
  --json         在 stdout 打印完整结果 JSON

行为与 core.requirement_intake 一致:缺页面事实或角色 → NEEDS_INPUT + blocking 未决问题;
只有 ready 条目才转成 v2 用例草稿;覆盖统计按 P0/P1 条目对账。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import intent_planner as ip  # noqa: E402
from core import llm_requirement as lr  # noqa: E402
from core import requirement_model as rm  # noqa: E402
from core import scenario_taxonomy as st  # noqa: E402
from core.case_execution import load_compiled_cases  # noqa: E402
from core.clarification_loop import ClarificationLoop  # noqa: E402
from core.requirement_intake import (  # noqa: E402
    RULE_PATTERNS,
    coverage_report,
    draft_cases,
    extract_requirements,
    ingest_candidates,
    render_coverage_markdown,
    write_coverage_report,
)

DEFAULT_WORKSPACE = "workspace"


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


def _write_json(payload: object, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target


def _max_req_number(items: list[dict]) -> int:
    best = 0
    for item in items or []:
        match = re.match(r"REQ-(\d+)$", str(item.get("id") or ""))
        if match:
            best = max(best, int(match.group(1)))
    return best


def merge_llm_items(model: dict, accepted: list[dict]) -> list[dict]:
    """把 LLM 接受条目并入条目模型:顺延 REQ 编号、去重、重算 hash,保持 draft。"""
    items = model.setdefault("items", [])
    seen = {(str(item.get("kind") or ""), rm.normalize_ws(item.get("text")))
            for item in items if isinstance(item, dict)}
    next_no = _max_req_number(items) + 1
    added: list[dict] = []
    for raw in accepted or []:
        if not isinstance(raw, dict):
            continue
        key = (str(raw.get("kind") or ""), rm.normalize_ws(raw.get("text")))
        if key in seen:
            continue
        seen.add(key)
        item = dict(raw)
        item["id"] = item["req_id"] = f"REQ-{next_no:03d}"
        item["status"] = "draft"
        item["hash"] = rm.item_hash(item)
        items.append(item)
        added.append(item)
        next_no += 1
    model["total"] = len(items)
    counts = model.get("counts")
    if isinstance(counts, dict):
        for kind in list(counts):
            counts[kind] = sum(1 for item in items if item.get("kind") == kind)
    model["needs_input"] = [item.get("id") for item in items
                            if item.get("status") not in ("ready", "rejected")]
    return added


def _run_llm(prd_text: str, *, module: str, llm_config, workspace, llm_callable,
             env, now) -> tuple[dict, list[dict]]:
    audit_path = cache_dir = None
    if workspace:
        base_dir = Path(workspace) / ".crosscheck"
        audit_path = base_dir / "llm_audit.jsonl"
        cache_dir = base_dir / "llm_cache"
    res = lr.extract_with_llm(prd_text, llm=llm_callable, config=llm_config, env=env,
                              module=module, audit_path=audit_path, cache_dir=cache_dir,
                              now=now)
    block = {
        "enabled": bool(res["enabled"]),
        "reason": res.get("reason", ""),
        "accepted": len(res.get("accepted") or []),
        "rejected": len(res.get("rejected") or []),
        "rejected_codes": [entry.get("code") for entry in res.get("rejected") or []],
        "cache_hit": bool(res.get("cache_hit")),
        "attempts": int(res.get("attempts") or 0),
        "model": res.get("model", ""),
        "audit_path": res.get("audit_path", ""),
        "tokens": res.get("tokens") or {},
        "open_questions": res.get("open_questions") or [],
    }
    return block, list(res.get("accepted") or [])


def run(prd: str | Path, *, candidates: str | Path | None = None,
        cases: str | Path | None = None, source: str = "prd", module: str = "",
        out: str | Path | None = None, cases_out: str | Path | None = None,
        llm: bool = False, llm_config: str | Path | dict | None = None,
        draft: bool = False, workspace: str | Path | None = None,
        store: str | Path | None = None, knowledge_root: str | Path | None = None,
        llm_callable=None, env: dict | None = None, now: str | None = None) -> dict:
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
    out_dir = Path(out) if out else None
    if out_dir:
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

    result: dict = {
        "schema_version": 1,
        "source": source,
        "prd": str(prd_path),
        "intake": intake,
        "rejected": rejected,
        "drafts": drafts,
        "coverage": coverage,
        "written": written,
    }

    v2_cases: list[dict] = []
    if llm or draft:
        model = rm.extract_items(prd_text, source_type="prd", module=module)
        if llm:
            block, accepted = _run_llm(prd_text, module=module, llm_config=llm_config,
                                       workspace=workspace, llm_callable=llm_callable,
                                       env=env, now=now)
            merged = merge_llm_items(model, accepted) if block["enabled"] else []
            block["merged"] = len(merged)
            result["llm"] = block
        result["model"] = model
        if out_dir:
            written["model"] = str(rm.write_model(model, out_dir / "model.json"))
        if draft:
            planned = ip.plan_cases(model, module=module)
            boundary = st.boundary_cases_from_model(model, module=module)
            v2_cases = list(planned["cases"]) + list(boundary)
            report = planned["coverage"]
            gate = planned["gate"]
            remediation = rm.remediation_tasks(report)
            store_dir = Path(store) if store else \
                Path(workspace or DEFAULT_WORKSPACE) / "clarifications"
            loop = ClarificationLoop(store_dir, knowledge_root=knowledge_root).load()
            added_questions = loop.add_questions(model, module=module, ts=now)
            result["plan"] = {"intents": planned["intents"], "cases": planned["cases"],
                              "skipped": planned["skipped"]}
            result["boundary_cases"] = boundary
            result["cases_v2"] = v2_cases
            result["requirement_coverage"] = report
            result["gate"] = gate
            result["remediation"] = remediation
            result["clarifications"] = {
                "store": str(store_dir),
                "added": len(added_questions),
                "summary": loop.summary(),
            }
            if out_dir:
                written["plan"] = str(_write_json(
                    {"intents": planned["intents"], "skipped": planned["skipped"]},
                    out_dir / "plan.json"))
                written["cases_v2"] = str(_write_drafts(v2_cases, out_dir / "drafts_v2.yaml"))
                written["boundary"] = str(_write_drafts(boundary, out_dir / "boundary.yaml"))
                written["requirement_coverage"] = str(_write_json(
                    report, out_dir / "requirement_coverage.json"))
                written["gate"] = str(_write_json(gate, out_dir / "coverage_gate.json"))
                written["remediation"] = str(_write_json(
                    remediation, out_dir / "remediation.json"))
                clar_md = out_dir / "clarifications.md"
                loop.export_markdown(clar_md)
                written["clarifications_markdown"] = str(clar_md)
    if cases_out:
        target = _write_drafts(v2_cases if (draft and v2_cases) else drafts, Path(cases_out))
        written["cases_out"] = str(target)

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PRD/需求文本 → 结构化条目、用例草稿与覆盖报告")
    parser.add_argument("--prd", required=True, help="PRD/需求文本文件(.md/.txt)")
    parser.add_argument("--source", default="prd", help="来源标识(默认 prd)")
    parser.add_argument("--module", default="", help="模块名(写入条目)")
    parser.add_argument("--candidates", help="外部候选 JSON(list 或 {\"candidates\": [...]})")
    parser.add_argument("--cases", help="已有 v2 用例文件/目录(缺省用本次草稿统计覆盖)")
    parser.add_argument("--cases-out", dest="cases_out", help="用例草稿输出路径(.yaml/.json)")
    parser.add_argument("--out", help="输出目录(intake.json/coverage.json/coverage.md/drafts.yaml)")
    parser.add_argument("--llm", action="store_true",
                        help="启用受护栏的 LLM 需求抽取(未启用/未配置时降级为确定性结果)")
    parser.add_argument("--llm-config", dest="llm_config",
                        help="LLM 配置 YAML/JSON(缺省读 VTA_LLM_* / ANTHROPIC_* 环境变量)")
    parser.add_argument("--draft", action="store_true",
                        help="生成 requirement_model + intent_planner v2 草稿 + 覆盖门禁 + 疑问清单")
    parser.add_argument("--workspace", default=None,
                        help="workspace 目录(默认 workspace;LLM 审计/缓存放 <workspace>/.crosscheck)")
    parser.add_argument("--store", default=None,
                        help="clarification_loop 存储目录(默认 <workspace>/clarifications)")
    parser.add_argument("--knowledge-root", dest="knowledge_root", default=None,
                        help="知识库根目录(默认与 store 相同)")
    parser.add_argument("--json", action="store_true", help="在 stdout 打印完整结果 JSON")
    args = parser.parse_args(argv)
    try:
        result = run(args.prd, candidates=args.candidates, cases=args.cases,
                     source=args.source, module=args.module, out=args.out,
                     cases_out=args.cases_out, llm=args.llm, llm_config=args.llm_config,
                     draft=args.draft, workspace=args.workspace, store=args.store,
                     knowledge_root=args.knowledge_root)
    except (FileNotFoundError, ValueError, KeyError, json.JSONDecodeError,
            yaml.YAMLError) as exc:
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
    if "llm" in result:
        llm = result["llm"]
        print(f"LLM 抽取: enabled={llm['enabled']} accepted={llm['accepted']} "
              f"merged={llm.get('merged', 0)} rejected={llm['rejected']} "
              f"cache_hit={llm['cache_hit']}"
              + (f" reason={llm['reason']}" if llm.get("reason") else ""))
    if "model" in result:
        model = result["model"]
        print(f"条目模型 {model['total']} 条；需要人工确认 {len(model.get('needs_input') or [])} 条")
    if "cases_v2" in result:
        print(f"v2 用例草稿 {len(result['cases_v2'])} 条（含边界 {len(result['boundary_cases'])} 条，"
              f"全部 draft）")
        gate = result["gate"]
        print(f"覆盖闭环 {result['requirement_coverage']['covered']}/"
              f"{result['requirement_coverage']['total']}；门禁 passed={gate['passed']}；"
              f"remediation {result['remediation']['task_count']} 项")
        clar = result["clarifications"]
        print(f"疑问清单 {clar['summary']['total']} 条（本次新增 {clar['added']}，"
              f"blocking open {clar['summary']['blocking_open']}）")
    for key, path in result["written"].items():
        print(f"已写入 {key}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
