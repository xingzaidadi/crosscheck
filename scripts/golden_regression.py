"""crosscheck golden-regression —— 金标回归集:case-audit + casegen + acceptance 趋势。

  python scripts/golden_regression.py --workspace workspace \\
      --out workspace/reports/golden --history workspace/reports/golden/history.json

金标集:supplier-risk(46 条 compiled v2)+ cost-baseline(68 条散文用例,经 casegen)。
每次规则/生成器变更后跑一次,输出 executable rate / strict ratio / pass rate 趋势。
--execute 会真实执行验收(启动浏览器);默认只读已记录的真实 summary 或留空 null。
"""
from __future__ import annotations

import argparse
import json
import sys
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.golden_regression import load_specs, run_golden  # noqa: E402


def _acceptance_execute(cases_path: Path, spec: dict, *, workspace: Path,
                        run_id: str) -> dict:
    """真实执行验收(--execute):编排在 scripts 层,core 通过 execute_runner 注入调用。"""
    from scripts.acceptance_run import run_acceptance

    from core.write_policy import normalize_write_args

    args = Namespace(
        cases=str(cases_path), url=str(spec.get("url") or ""),
        source=list(spec.get("source") or []), workspace=str(workspace),
        session=str(spec.get("session") or ""), run_id=run_id, only="", role="default",
        # 与 acceptance_run 共用写默认值:默认放开写;spec 可用
        # risk_policy/allow_write/read_only/write_scope/allow_destructive 覆盖。
        risk_policy=spec.get("risk_policy"), allow_write=spec.get("allow_write"),
        read_only=bool(spec.get("read_only")), write_scope=spec.get("write_scope") or "",
        allow_destructive=bool(spec.get("allow_destructive")), max_steps=30, headed=False,
        no_persist=False, no_session_refresh=False, interactive_login=False, plan_only=False,
        confirmations=None, allow_unresolved=False, min_quality=90.0,
        compiled=True, ui_only=False, include_non_ui=False, workers=1, browser="chromium",
        min_strict_ratio=None, repeat=None,
    )
    normalize_write_args(args)
    payload = run_acceptance(args)
    report_dir = Path(str(payload.get("report_dir") or ""))
    summary_path = report_dir / "summary.json"
    summary = (json.loads(summary_path.read_text(encoding="utf-8"))
               if summary_path.is_file() else {})
    total = int(summary.get("total") or 0)
    passed = int(summary.get("pass") or 0)
    return {"source": str(summary_path), "run_id": run_id,
            "verdict": payload.get("verdict") or "INCONCLUSIVE",
            "total": total, "pass": passed, "fail": int(summary.get("fail") or 0),
            "pass_rate": round(passed / total, 4) if total else 0.0,
            "status": payload.get("execution_status"), "report_dir": str(report_dir)}


def main() -> int:
    parser = argparse.ArgumentParser(description="金标回归集:case-audit + casegen + 验收趋势")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--out", help="输出目录(写 golden-regression.json)")
    parser.add_argument("--history", help="趋势 history JSON(逐次追加)")
    parser.add_argument("--set", action="append", dest="sets", default=None,
                        help="只评估指定 id 的金标集(可重复;CI 无本机 workspace 时用)")
    parser.add_argument("--execute", action="store_true",
                        help="真实执行验收(默认不启动浏览器,只读已记录的真实 summary)")
    args = parser.parse_args()
    specs = None
    if args.sets:
        wanted = set(args.sets)
        specs = [spec for spec in load_specs(args.workspace, root=ROOT)
                 if str(spec.get("id")) in wanted]
        missing = sorted(wanted - {str(spec.get("id")) for spec in specs})
        if missing:
            print(f"未知的金标集 id: {', '.join(missing)}", file=sys.stderr)
            return 2
    payload = run_golden(workspace=args.workspace, out=args.out,
                         history=args.history, execute=args.execute, specs=specs,
                         execute_runner=_acceptance_execute)
    print(json.dumps({
        "generated_at": payload["generated_at"],
        "commit": payload["commit"],
        "execute": payload["execute"],
        "sets": [{"id": entry["id"], "kind": entry["kind"], "total": entry["total"],
                  "audit": (entry["audit"] or {}).get("ready_ratio"),
                  "trend": entry.get("trend"),
                  "error": entry.get("error")} for entry in payload["sets"]],
        "out": payload.get("out"),
        "history": payload.get("history"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
