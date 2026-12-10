"""P0-4 用例编译率基线:跑语料 → 统计「文本 → 动作/断言」命中率 → 产出缺口清单。

编译成功(compiled)的判定:
  - 至少编译出一个动作;
  - 没有缺值输入(否则回放不会执行该步);
  - 预期全部解析成断言(无 unresolved_expectations);
  - 没有「有操作意图但没编译出动作」的告警(action_unmatched)。
可疑结果进入 LOW_CONFIDENCE 清单,在报告里逐条可枚举,不静默执行。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_source import read_cases  # noqa: E402
from core.ui_test_intake import build_ui_intent  # noqa: E402

DEFAULT_CORPUS = ROOT / "tests" / "fixtures" / "compile_corpus" / "migou_ui_cases.json"
DEFAULT_URL = "https://migou.test.mioffice.cn"


def _is_compiled(intent) -> bool:
    unmatched = any(item.get("kind") == "action_unmatched" for item in intent.low_confidence)
    return bool(intent.actions) and not intent.missing_inputs \
        and not intent.unresolved_expectations and not unmatched


def assess_case(raw_case, base_url: str) -> dict:
    intent = build_ui_intent(raw_case, base_url)
    return {
        "case_id": raw_case.case_id,
        "name": raw_case.name,
        "compiled": _is_compiled(intent),
        "actions": intent.actions,
        "action_count": len(intent.actions),
        "oracles": [oracle.to_dict() for oracle in intent.oracles],
        "oracle_count": len(intent.oracles),
        "write_risk": intent.write_risk,
        "missing_inputs": intent.missing_inputs,
        "unresolved_expectations": intent.unresolved_expectations,
        "low_confidence": intent.low_confidence,
    }


def build_report(corpus: Path, base_url: str) -> dict:
    rows = [assess_case(case, base_url) for case in read_cases(corpus)]
    total = len(rows)
    compiled = sum(1 for row in rows if row["compiled"])
    rate = compiled / total if total else 0.0
    gap_counter: Counter = Counter()
    gaps: list[dict] = []
    for row in rows:
        if row["compiled"]:
            continue
        for warning in row["low_confidence"]:
            gap_counter[warning["kind"]] += 1
            gaps.append({"case_id": row["case_id"], **warning})
        for line in row["missing_inputs"]:
            if not any(g["case_id"] == row["case_id"] and g.get("kind") == "missing_input"
                       and g.get("line") == line for g in gaps):
                gap_counter["missing_input"] += 1
                gaps.append({"case_id": row["case_id"], "kind": "missing_input", "line": line})
        for line in row["unresolved_expectations"]:
            if not any(g["case_id"] == row["case_id"] and g.get("kind") == "expectation_unresolved"
                       and g.get("line") == line for g in gaps):
                gap_counter["expectation_unresolved"] += 1
                gaps.append({"case_id": row["case_id"], "kind": "expectation_unresolved", "line": line})
        if not row["actions"]:
            gap_counter["no_action"] += 1
            gaps.append({"case_id": row["case_id"], "kind": "no_action",
                         "line": "整条用例未编译出任何动作"})
    low_confidence = [
        {"case_id": row["case_id"], **warning}
        for row in rows for warning in row["low_confidence"]
    ]
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "corpus": str(corpus),
        "base_url": base_url,
        "total": total,
        "compiled": compiled,
        "compile_rate": round(rate, 4),
        "failed": total - compiled,
        "gap_breakdown": dict(gap_counter.most_common()),
        "gaps": gaps,
        "low_confidence": low_confidence,
        "cases": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="UI 用例编译率基线报告")
    parser.add_argument("--corpus", default=str(DEFAULT_CORPUS))
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--out", help="报告输出目录，默认 <workspace>/reports/compile-baseline")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--threshold", type=float, default=0.90,
                        help="编译率门槛，低于则退出码 1（默认 0.90）")
    args = parser.parse_args()

    corpus = Path(args.corpus)
    if not corpus.is_file():
        print(json.dumps({"status": "NEEDS_INPUT", "reason": f"语料不存在：{corpus}"},
                         ensure_ascii=False, indent=2))
        return 1
    report = build_report(corpus, args.url)
    out_dir = Path(args.out) if args.out else Path(args.workspace) / "reports" / "compile-baseline"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"baseline_{time.strftime('%Y%m%d_%H%M%S')}.json"
    report["report"] = str(out_path)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": "PASS" if report["compile_rate"] >= args.threshold else "BELOW_THRESHOLD",
        "report": str(out_path),
        "total": report["total"],
        "compiled": report["compiled"],
        "compile_rate": report["compile_rate"],
        "threshold": args.threshold,
        "gap_breakdown": report["gap_breakdown"],
        "failed_cases": [row["case_id"] for row in report["cases"] if not row["compiled"]],
        "low_confidence_count": len(report["low_confidence"]),
    }, ensure_ascii=False, indent=2))
    return 0 if report["compile_rate"] >= args.threshold else 1


if __name__ == "__main__":
    raise SystemExit(main())
