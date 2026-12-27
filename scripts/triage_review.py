"""crosscheck triage review:低置信度失败自动进人工复核队列。

用法:
  # 扫描一次运行报告,把低置信度/缺证据的失败写入复核队列
  python scripts/triage_review.py --run workspace/runs/<run_id> [--queue workspace/triage/review_queue.json]
                                  [--threshold 0.7] [--output review.json] [--json]
  # 人工裁决队列里的一条
  python scripts/triage_review.py --queue ... --decide reclassified --case-id <id> --bucket product_bug
                                 --reviewer <name> --note <说明>

队列文件按 (run_id, case_id) 去重;已裁决的项不会被后续自动扫描覆盖。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.case_feedback import load_run  # noqa: E402
from core.failure_class import DEFAULT_REVIEW_THRESHOLD, build_failure_reports  # noqa: E402
from core.triage import (THREE_BUCKETS, build_review_queue, load_queue,  # noqa: E402
                         merge_review_queue, resolve_review, write_queue)

DEFAULT_QUEUE = "workspace/triage/review_queue.json"
DECISIONS = ["confirmed", "reclassified", "dismissed"]


def _pending(items) -> int:
    return sum(1 for item in items if str(item.get("status") or "pending") == "pending")


def run(run_path: str | Path | None = None, *, queue: str | Path = DEFAULT_QUEUE,
        threshold: float = DEFAULT_REVIEW_THRESHOLD, output: str | Path | None = None,
        decide: str | None = None, case_id: str | None = None, bucket: str | None = None,
        reviewer: str = "", note: str = "", json_output: bool = False) -> dict:
    """扫描运行报告入队,或对队列里的一条做人工裁决。返回结果字典。"""
    queue_path = Path(queue)
    items = load_queue(queue_path)
    if decide:
        if not case_id:
            raise ValueError("--decide 需要同时给出 --case-id")
        items = resolve_review(items, case_id, decision=decide, bucket=bucket,
                               reviewer=reviewer, note=note)
        write_queue(queue_path, items)
        return {"queue": str(queue_path), "decided": str(case_id), "decision": decide,
                "total": len(items), "pending": _pending(items), "items": items}
    if not run_path:
        raise ValueError("需要 --run <报告目录|summary.json> 或 --decide 人工裁决")
    run_id, rows = load_run(str(run_path))
    reports = build_failure_reports(rows, run_id=run_id, confidence_threshold=threshold)
    new_items = build_review_queue(reports, threshold=threshold)
    before = len(items)
    merged = merge_review_queue(items, new_items)
    write_queue(queue_path, merged)
    result = {"queue": str(queue_path), "run_id": run_id, "reports": len(reports),
              "queued": len(merged) - before, "matched": len(new_items),
              "total": len(merged), "pending": _pending(merged), "items": merged}
    if output:
        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        result["output"] = str(out_path)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crosscheck triage review",
                                     description="低置信度失败自动进人工复核队列")
    parser.add_argument("--run", default=None, help="case-run 报告目录或 summary.json")
    parser.add_argument("--queue", default=DEFAULT_QUEUE, help="复核队列 JSON 文件")
    parser.add_argument("--threshold", type=float, default=DEFAULT_REVIEW_THRESHOLD,
                        help="置信度阈值,低于该值进人工复核(默认 0.7)")
    parser.add_argument("--output", default=None, help="把本次结果另存为 JSON 文件")
    parser.add_argument("--decide", default=None,
                        help=f"人工裁决一条复核项({'/'.join(DECISIONS)})")
    parser.add_argument("--case-id", dest="case_id", default=None, help="裁决的用例 ID")
    parser.add_argument("--bucket", default=None,
                        help=f"reclassified 时给出新桶({'/'.join(THREE_BUCKETS)})")
    parser.add_argument("--reviewer", default="", help="复核人")
    parser.add_argument("--note", default="", help="复核说明")
    parser.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON")
    args = parser.parse_args(argv)
    try:
        result = run(args.run, queue=args.queue, threshold=args.threshold, output=args.output,
                     decide=args.decide, case_id=args.case_id, bucket=args.bucket,
                     reviewer=args.reviewer, note=args.note, json_output=args.json)
    except (FileNotFoundError, ValueError, KeyError, OSError) as exc:
        print(f"triage review 失败: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"复核队列: {result['queue']}（共 {result['total']} 项，待复核 {result['pending']} 项）")
        if "queued" in result:
            print(f"运行 {result['run_id']}: 失败报告 {result['reports']} 条，"
                  f"匹配低置信度 {result['matched']} 项，新增入队 {result['queued']} 项")
        if "decided" in result:
            print(f"已裁决 {result['decided']}: {result['decision']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
