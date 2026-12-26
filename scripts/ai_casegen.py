"""AI 写用例产品化通道:casegen 草案 → 受护栏 AI 提案 → validate_v2 + 审计 → 待人工确认。

  python scripts/ai_casegen.py \\
    --cases workspace/cases/成本测算·基线测算_测试用例.xlsx \\
    --profile workspace/profiles/migou-cost-baseline.page.yaml \\
    --out workspace/cases/generated/cost-baseline-ai [--llm] [--model ...]

不加 --llm 时与 casegen 等价(确定性草案 + provenance + 审计 + approval=draft),
不调用模型、不发网络请求。加 --llm 时读取 VTA_LLM_BASE_URL / VTA_LLM_API_KEY /
VTA_LLM_MODEL(或 --model),模型只输出受限枚举提案,非法提案进 rejected 审计。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.ai_casegen import draft_case_with_ai  # noqa: E402
from core.case_source import read_cases  # noqa: E402
from core.casegen import PageProfile, generate_all  # noqa: E402
from core.llm_compile import llm_from_env  # noqa: E402
from core.provenance import git_commit  # noqa: E402


def run(cases_file: str | Path, profile_file: str | Path, out_dir: str | Path,
        *, llm=None, model: str = "", only: str | None = None) -> dict:
    cases_path = Path(cases_file)
    profile = PageProfile.load(str(profile_file))
    raws = read_cases(cases_path)
    if only:
        wanted = {item.strip() for item in str(only).split(",") if item.strip()}
        raws = [raw for raw in raws if raw.case_id in wanted]
    results = generate_all(raws, profile, source_file=str(cases_path), commit=git_commit(ROOT))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    by_status: dict[str, int] = {}
    rows: list[dict] = []
    total_applied = total_rejected = total_proposals = 0
    audit_ready = schema_invalid = 0
    for gen in results:
        draft = draft_case_with_ai(gen.case, llm=llm, model=model)
        case = draft["case"]
        audit = draft["audit"]
        ai_audit = draft["ai_audit"]
        (out / f"{case['case_id']}.yaml").write_text(
            yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
        status = str((case.get("generator") or {}).get("status") or gen.status)
        by_status[status] = by_status.get(status, 0) + 1
        total_applied += ai_audit["applied"]
        total_rejected += len(ai_audit["rejected"])
        total_proposals += ai_audit["proposals"]
        if audit["ready"]:
            audit_ready += 1
        if ai_audit["schema_errors"]:
            schema_invalid += 1
        rows.append({
            "case_id": case["case_id"],
            "title": case.get("title", ""),
            "status": status,
            "generated_by": (case.get("provenance") or {}).get("generated_by", ""),
            "ai_applied": ai_audit["applied"],
            "ai_rejected": len(ai_audit["rejected"]),
            "audit_ready": audit["ready"],
            "audit_score": audit["score"],
            "audit_issues": audit["issues"],
            "open_questions": list(case.get("open_questions") or []),
        })
    report = {
        "total": len(results),
        "by_status": by_status,
        "ai": {"enabled": llm is not None, "model": str(model or ""),
               "proposals": total_proposals, "applied": total_applied,
               "rejected": total_rejected},
        "audit_ready": audit_ready,
        "schema_invalid": schema_invalid,
        "out": str(out.resolve()),
        "cases": rows,
    }
    (out / "_ai-casegen-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="AI 写用例产品化通道(受护栏草案 + 审计)")
    parser.add_argument("--cases", required=True, help="xlsx/csv/json 散文用例文件")
    parser.add_argument("--profile", required=True, help="页面模型 YAML")
    parser.add_argument("--out", required=True, help="草案输出目录")
    parser.add_argument("--only", help="只处理指定 case_id,逗号分隔")
    parser.add_argument("--llm", action="store_true", help="启用 LLM 提案(默认关闭)")
    parser.add_argument("--model", default="", help="模型名(缺省读 VTA_LLM_MODEL)")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    llm = None
    model = args.model
    if args.llm:
        llm = lambda messages: llm_from_env(messages, model=args.model)  # noqa: E731
        model = (args.model or __import__("os").environ.get("VTA_LLM_MODEL", "")
                 or __import__("os").environ.get("ANTHROPIC_MODEL", ""))
    summary = run(args.cases, args.profile, args.out, llm=llm, model=model, only=args.only)
    if not args.quiet:
        print(json.dumps({key: summary[key] for key in
                          ("total", "by_status", "ai", "audit_ready", "schema_invalid", "out")},
                         ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
