"""Run the release gate MVP (aggregates quality_gate/manifest/review_gate/external_acceptance)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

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
    parser.add_argument("--suite", required=True)
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--repo", default=".", help="git 仓库（从基线分支读取 release-policy.yaml）")
    parser.add_argument("--base-ref", default="main")
    parser.add_argument("--policy", default=None,
                        help="release-policy.yaml 路径（缺省从基线分支读取）")
    parser.add_argument("--manifest", default=None,
                        help="release-evidence.yaml 路径（缺省 <suite>/release-evidence.yaml）")
    parser.add_argument("--external", default=None,
                        help="external-acceptance manifest 路径（缺省 <suite>/external-acceptance.yaml）")
    parser.add_argument("--run-report")
    parser.add_argument("--asset-report")
    parser.add_argument("--reviewed-by", default="")
    parser.add_argument("--output")
    parser.add_argument("--markdown")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = build_release_gate(
        args.suite, args.workspace, repo=args.repo, base_ref=args.base_ref,
        policy_path=args.policy, manifest_path=args.manifest,
        external_manifest=args.external, run_report=args.run_report,
        asset_report=args.asset_report, reviewed_by=args.reviewed_by,
    )
    output = Path(args.output) if args.output else Path(args.suite) / "reports" / "release_gate.json"
    markdown = Path(args.markdown) if args.markdown else output.with_suffix(".md")
    write_release_gate(report, output)
    markdown.parent.mkdir(parents=True, exist_ok=True)
    markdown.write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({
        "suite_id": report.get("suite_id"),
        "verdict": report.get("verdict"),
        "mode": report.get("mode"),
        "passed": report.get("passed"),
        "blockers": len(report.get("blockers") or []),
        "would_block": len(report.get("would_block") or []),
        "hard_failed": report.get("hard_failed") or [],
        "conditional_pending": report.get("conditional_pending") or [],
        "policy_source": (report.get("policy") or {}).get("source"),
        "output": str(output),
        "markdown": str(markdown),
    }, ensure_ascii=False, indent=2))
    for warning in report.get("warnings") or []:
        print(f"WARNING: {warning}", file=sys.stderr)
    return EXIT_OK if report.get("passed") else EXIT_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
