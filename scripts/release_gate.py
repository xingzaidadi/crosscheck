"""Run the release gate (aggregates quality_gate/manifest/review_gate/external_acceptance).

Each run appends one hash-chained entry to ``release_gate_audit.jsonl`` (append-only
audit trail); ``--verify-audit`` verifies the chain without running the gate.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.release_audit import (  # noqa: E402
    AUDIT_FILENAME,
    append_release_audit,
    verify_audit_log,
)
from core.release_gate import (  # noqa: E402
    EXIT_BLOCKED,
    EXIT_OK,
    build_release_gate,
    render_markdown,
    write_release_gate,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="发布放行门禁 MVP：组装 quality_gate(observe)+manifest+review_gate+external_acceptance")
    parser.add_argument("--suite", default=None,
                        help="suite 目录（--verify-audit 模式下可省略）")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--repo", default=".", help="git 仓库（从基线分支读取 release-policy.yaml）")
    parser.add_argument("--base-ref", default="main")
    parser.add_argument("--policy", default=None,
                        help="release-policy.yaml 路径（缺省从基线分支读取）")
    parser.add_argument("--manifest", default=None,
                        help="release-evidence.yaml 路径（缺省 <suite>/release-evidence.yaml）")
    parser.add_argument("--external", default=None,
                        help="external-acceptance manifest 路径（缺省 <suite>/external-acceptance.yaml）")
    parser.add_argument("--waivers", default=None,
                        help="release-waivers.yaml 路径（缺省 <suite>/release-waivers.yaml）")
    parser.add_argument("--current-version", default="",
                        help="当前发布版本（优先于 waiver 文件内 current_version）")
    parser.add_argument("--run-report")
    parser.add_argument("--asset-report")
    parser.add_argument("--reviewed-by", default="")
    parser.add_argument("--output")
    parser.add_argument("--markdown")
    parser.add_argument("--audit", default=None,
                        help=f"append-only 审计 JSONL 路径（缺省 <output 所在目录>/{AUDIT_FILENAME}）")
    parser.add_argument("--no-audit", action="store_true", help="不写 append-only 审计留痕")
    parser.add_argument("--verify-audit", default=None,
                        help="校验审计 JSONL 哈希链后退出（不跑门禁）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.verify_audit:
        result = verify_audit_log(args.verify_audit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if not args.suite:
        parser.error("--suite 是必需的（除非使用 --verify-audit）")
    report = build_release_gate(
        args.suite, args.workspace, repo=args.repo, base_ref=args.base_ref,
        policy_path=args.policy, manifest_path=args.manifest,
        external_manifest=args.external, run_report=args.run_report,
        asset_report=args.asset_report, reviewed_by=args.reviewed_by,
        waivers_path=args.waivers, current_version=args.current_version,
    )
    output = Path(args.output) if args.output else Path(args.suite) / "reports" / "release_gate.json"
    markdown = Path(args.markdown) if args.markdown else output.with_suffix(".md")
    write_release_gate(report, output)
    markdown.parent.mkdir(parents=True, exist_ok=True)
    markdown.write_text(render_markdown(report), encoding="utf-8")

    audit_summary = None
    audit_verified = None
    if not args.no_audit:
        audit_path = Path(args.audit) if args.audit else output.parent / AUDIT_FILENAME
        try:
            entry = append_release_audit(report, audit_path)
        except (OSError, ValueError) as exc:
            print(f"ERROR: 审计留痕失败: {exc}", file=sys.stderr)
            return 1
        verified = verify_audit_log(audit_path)
        audit_verified = bool(verified.get("ok"))
        if not audit_verified:
            print(f"WARNING: 审计链校验失败: {verified.get('errors')}", file=sys.stderr)
        audit_summary = {"path": str(audit_path), "seq": entry["seq"],
                         "entry_hash": entry["entry_hash"]}

    waivers = report.get("waivers") if isinstance(report.get("waivers"), dict) else {}
    print(json.dumps({
        "suite_id": report.get("suite_id"),
        "verdict": report.get("verdict"),
        "verdict_before_waiver": report.get("verdict_before_waiver"),
        "mode": report.get("mode"),
        "passed": report.get("passed"),
        "blockers": len(report.get("blockers") or []),
        "would_block": len(report.get("would_block") or []),
        "hard_failed": report.get("hard_failed") or [],
        "conditional_pending": report.get("conditional_pending") or [],
        "waived_dimensions": report.get("waived_dimensions") or [],
        "waivers_applied": len(waivers.get("applied") or []),
        "waivers_rejected": len(waivers.get("rejected") or []),
        "policy_source": (report.get("policy") or {}).get("source"),
        "output": str(output),
        "markdown": str(markdown),
        "audit": audit_summary,
        "audit_verified": audit_verified,
    }, ensure_ascii=False, indent=2))
    for warning in report.get("warnings") or []:
        print(f"WARNING: {warning}", file=sys.stderr)
    return EXIT_OK if report.get("passed") else EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
