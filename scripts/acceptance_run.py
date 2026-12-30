"""一次调用完成"执行 + 自验收":跑 v2 用例,再回答这次结果能不能交付。

与 case_run 的分工:
- case_run 负责编译/执行/证据/报告/质量分;
- 本脚本负责验收门禁:所有用例 PASS、无跳过与缺参、预期全可判定、
  无弱断言、跨层请求都真执行、质量分达标,才给 PASS。

证书只从 workspace/config/credentials.yaml 或 VTA_CRED_<SITE>__<KEY> 读取,
本脚本不接收、不打印任何账号密码。
"""
from __future__ import annotations

import argparse
import json
import sys
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.suite_acceptance import evaluate_suite_acceptance  # noqa: E402
from core.write_policy import DEFAULT_RISK_POLICY, normalize_write_args  # noqa: E402
from scripts.case_run import execute  # noqa: E402

_EXIT = {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 4}


def exit_code(verdict: str) -> int:
    return _EXIT.get(str(verdict or "").upper(), 4)


def run_acceptance(args: Namespace) -> dict:
    # 与 ui_run/case_run 共用一套写默认值:默认放开写,--read-only/--no-allow-write 关闭。
    normalize_write_args(args)
    result = execute(args)
    report_dir = Path(str(result.get("report_dir") or ""))
    summary_path = report_dir / "summary.json"
    if not summary_path.is_file():
        payload = {
            "verdict": "INCONCLUSIVE",
            "reasons": [f"未生成 summary.json:{result.get('status') or 'UNKNOWN'}"],
            "metrics": {},
            "run_id": str(getattr(args, "run_id", "") or report_dir.name),
            "report_dir": str(report_dir),
            "execution_status": result.get("status"),
        }
    else:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        verdict = evaluate_suite_acceptance(
            summary, min_quality=float(getattr(args, "min_quality", 90.0)))
        payload = {
            **verdict,
            "run_id": summary.get("run_id") or str(getattr(args, "run_id", "")),
            "report_dir": str(report_dir),
            "execution_status": result.get("status"),
            "run_quality": summary.get("run_quality"),
        }
    if report_dir.is_dir():
        (report_dir / "acceptance_verdict.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="运行 v2 验收用例并做交付自检(PASS/FAIL/INCONCLUSIVE)")
    parser.add_argument("--cases", required=True, help="v2 用例文件或目录")
    parser.add_argument("--url", default="", help="被测地址;用例 page 步骤可覆盖")
    parser.add_argument("--source", action="append",
                        help="前后端代码/方案/库结构,只读证据,可重复")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--session", default="", help="已有登录态 storage_state 文件")
    parser.add_argument("--run-id")
    parser.add_argument("--only", help="只跑指定 case_id,逗号分隔")
    parser.add_argument("--role", default="default")
    parser.add_argument("--risk-policy", choices=("read_only", "authorized_write"),
                        default=DEFAULT_RISK_POLICY)
    parser.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                        help="写操作默认放开;--no-allow-write 显式关闭")
    parser.add_argument("--read-only", action="store_true",
                        help="显式关闭写操作(等价 --no-allow-write)")
    parser.add_argument("--write-scope")
    parser.add_argument("--allow-destructive", action="store_true")
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--no-persist", action="store_true")
    parser.add_argument("--no-session-refresh", action="store_true")
    parser.add_argument("--interactive-login", action="store_true", default=False,
                        help="允许一次人工登录接管;自动化验收默认关闭")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--confirmations")
    parser.add_argument("--allow-unresolved", action="store_true")
    parser.add_argument("--min-quality", type=float, default=90.0,
                        help="可交付的最低运行质量分(默认 90)")
    parser.add_argument("--workers", type=int, default=1,
                        help="只读用例并发数(透传 case_run 的批次并发);写用例始终串行,默认 1 = 全串行")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # case_run 的既有参数面:显式补齐,避免依赖某个入口的默认值。
    args.compiled = True
    args.ui_only = False
    args.include_non_ui = False
    payload = run_acceptance(args)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return exit_code(payload.get("verdict", ""))


if __name__ == "__main__":
    raise SystemExit(main())
