"""crosscheck generate-and-run —— 一键闭环:生成 → 审计 → 执行 → 归因回流 → 报告。

  python scripts/generate_and_run.py --url https://... --cases 用例.xlsx \\
      --profile workspace/profiles/x.page.yaml --workspace workspace \\
      --out workspace/reports/generate-and-run/<run-id> [--source 前端源码] [--read-only]

产物(默认 <workspace>/reports/generate-and-run/<run-id>/):
  cases/<case_id>.yaml   v2 用例(含 needs_review/blocked 的全部,供人审)
  casegen-report.json    生成质量(by_status / by_issue / strict_ratio)
  audit-report.json      审计(case_auditor:ready / score / issues)
  feedback-report.json   执行失败归因回流到用例 issues(P2-10)
  report.json            闭环汇总(生成 → 审计 → 执行 → 回流 各阶段结果 + 报告路径)

只执行 status=executable 的用例;没有可执行用例时跳过执行(execution.status=SKIPPED),
不启动浏览器。写操作默认放开,--read-only / --no-allow-write 显式关闭。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from argparse import Namespace
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_auditor import audit_cases  # noqa: E402
from core.case_feedback import apply_feedback  # noqa: E402
from core.case_source import read_cases  # noqa: E402
from core.casegen import PageProfile, _lines, generate_all, report, write_outputs  # noqa: E402
from core.provenance import git_commit  # noqa: E402
from core.vocabulary import (  # noqa: E402
    learn_from_run as learn_vocabulary_from_run,
    load_vocabulary,
    update_vocabulary_file,
)
from core.write_policy import normalize_write_args  # noqa: E402


def _execution_namespace(args: Namespace, *, cases_dir: Path, only: str, run_id: str) -> Namespace:
    ns = Namespace(
        cases=str(cases_dir), url=str(args.url or ""), workspace=str(args.workspace),
        source=list(args.source or []), run_id=run_id, only=only, role="default",
        session="", site=None, max_steps=30, workers=1, browser="chromium", profiles="",
        headed=bool(getattr(args, "headed", False)), plan_only=False, compiled=True,
        risk_policy=None, allow_write=getattr(args, "allow_write", True),
        read_only=bool(getattr(args, "read_only", False)), write_scope="",
        allow_destructive=False, no_persist=False, no_session_refresh=False,
        interactive_login=False, confirmations=None, allow_unresolved=False,
        min_quality=90.0, min_strict_ratio=getattr(args, "min_strict_ratio", None),
        repeat=getattr(args, "repeat", None), ui_only=False, include_non_ui=False,
    )
    return normalize_write_args(ns)


def _default_runner(ns: Namespace) -> dict[str, Any]:
    from scripts.acceptance_run import run_acceptance

    return run_acceptance(ns)


def _execution_summary(result: dict[str, Any]) -> dict[str, Any]:
    report_dir = Path(str(result.get("report_dir") or ""))
    summary_path = report_dir / "summary.json"
    summary: dict[str, Any] = {}
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    total = int(summary.get("total") or 0)
    passed = int(summary.get("pass") or 0)
    return {
        "verdict": result.get("verdict") or ("INCONCLUSIVE" if not summary else
                                              "PASS" if total and passed == total else "FAIL"),
        "execution_status": result.get("execution_status") or summary.get("status"),
        "total": total, "pass": passed, "fail": int(summary.get("fail") or 0),
        "pass_rate": round(passed / total, 4) if total else None,
        "report_dir": str(report_dir),
        "summary": str(summary_path) if summary_path.is_file() else None,
        "report": summary.get("report"),
    }


def run(args: Namespace, *, runner: Callable[[Namespace], dict[str, Any]] | None = None) -> dict[str, Any]:
    """生成 → 审计 → 执行(仅 executable)→ 失败归因回流 → 报告。"""
    runner = runner or _default_runner
    workspace = Path(str(args.workspace)).resolve()
    run_id = str(getattr(args, "run_id", "") or f"genrun_{time.strftime('%Y%m%d_%H%M%S')}")
    out = Path(str(getattr(args, "out", "") or
                   (workspace / "reports" / "generate-and-run" / run_id))).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cases_dir = out / "cases"

    # 1) 生成
    profile = PageProfile.load(args.profile)
    raws = read_cases(args.cases)
    only = str(getattr(args, "only", "") or "")
    if only:
        wanted = {item.strip() for item in only.split(",") if item.strip()}
        raws = [raw for raw in raws if raw.case_id in wanted or raw.name in wanted]
    results = generate_all(raws, profile, source_file=str(Path(args.cases)),
                           commit=git_commit(ROOT))
    write_outputs(results, cases_dir)
    generation = report(results)
    (out / "casegen-report.json").write_text(
        json.dumps(generation, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2) 审计
    audit = audit_cases([item.case for item in results])
    (out / "audit-report.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3) 执行(只跑 executable)
    executable = [item.case["case_id"] for item in results if item.status == "executable"]
    execution: dict[str, Any]
    feedback: dict[str, Any] | None = None
    if executable:
        ns = _execution_namespace(args, cases_dir=cases_dir,
                                  only=",".join(executable), run_id=run_id)
        result = runner(ns)
        execution = _execution_summary(result)
        execution["executed_case_ids"] = executable
        # 4) 失败归因回流(写回 out/cases 下的用例 issues)
        summary_path = execution.get("summary")
        if summary_path and Path(summary_path).is_file():
            feedback = apply_feedback(cases_dir, summary_path,
                                      out=out / "feedback-report.json")
    else:
        execution = {"status": "SKIPPED", "verdict": None, "total": 0, "pass": 0,
                     "fail": 0, "pass_rate": None, "executed_case_ids": [],
                     "reason": "没有 status=executable 的用例,跳过执行"}

    # 5) 词表学习(只认本次 run 落盘的渲染证据):预期里未登记的页面文案 term 若在
    #    after.html 里有"整段文本节点严格相等"的命中,幂等写进 profile 声明的词表文件;
    #    下次重新生成自动闭合为严格 visibility。本次 cases 不重写(与 execution/feedback 对齐)。
    vocabulary_info: dict[str, Any] | None = None
    vocab_files = profile.vocabulary_files()
    report_dir = execution.get("report_dir") if isinstance(execution, dict) else None
    if vocab_files and report_dir and Path(report_dir).is_dir():
        lines_by_case = {item.case["case_id"]: _lines(
            str((item.case.get("source") or {}).get("expected") or "")) for item in results}
        learned = learn_vocabulary_from_run(lines_by_case, profile.known_texts(), report_dir)
        info = update_vocabulary_file(vocab_files[0], learned)
        vocabulary_info = {"file": info["file"], "learned": sorted(learned),
                           "added": sorted(info["added"]), "total": info["total"]}
    elif vocab_files:
        vocabulary_info = {"file": str(vocab_files[0]), "learned": [], "added": [],
                           "total": len(load_vocabulary(vocab_files[0]))}

    payload: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "commit": git_commit(ROOT),
        "url": str(getattr(args, "url", "") or ""),
        "cases": str(Path(args.cases)),
        "profile": str(Path(args.profile)),
        "out": str(out),
        "generation": {"total": generation["total"], "by_status": generation["by_status"],
                       "by_issue": generation["by_issue"],
                       "strict_ratio": generation["strict_ratio"],
                       "oracles_total": generation["oracles_total"],
                       "strict_oracles_total": generation["strict_oracles_total"]},
        "audit": {"total": audit["total"], "ready": audit["ready"]},
        "execution": execution,
        "feedback": feedback,
        "vocabulary": vocabulary_info,
        "artifacts": {
            "cases": str(cases_dir),
            "casegen_report": str(out / "casegen-report.json"),
            "audit_report": str(out / "audit-report.json"),
            "feedback_report": (str(out / "feedback-report.json") if feedback else None),
            "report": str(out / "report.json"),
        },
    }
    (out / "report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="一键闭环:生成 → 审计 → 执行 → 报告")
    parser.add_argument("--url", required=True)
    parser.add_argument("--cases", required=True, help="散文用例 xlsx/csv/json")
    parser.add_argument("--profile", required=True, help="page profile YAML")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--source", action="append", default=[], help="前后端源码路径(可重复)")
    parser.add_argument("--out", help="闭环输出目录(默认 <workspace>/reports/generate-and-run/<run-id>)")
    parser.add_argument("--run-id")
    parser.add_argument("--only", help="只处理指定 case_id,逗号分隔")
    parser.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--read-only", action="store_true", help="显式关闭写操作")
    parser.add_argument("--min-strict-ratio", type=float, default=None)
    parser.add_argument("--repeat", type=int, default=None)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    payload = run(args)
    print(json.dumps({
        "run_id": payload["run_id"], "out": payload["out"],
        "generation": payload["generation"], "audit": payload["audit"],
        "execution": payload["execution"],
        "feedback": ({key: payload["feedback"].get(key) for key in
                      ("issues_added", "updated_cases", "by_code")}
                     if payload["feedback"] else None),
        "vocabulary": ({key: payload["vocabulary"].get(key) for key in
                        ("learned", "added", "total", "file")}
                       if payload["vocabulary"] else None),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
