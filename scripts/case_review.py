"""crosscheck case-review —— 用例人工复核:接受写回 human_verified,驳回写回 rejected。

  python scripts/case_review.py --cases workspace/cases/generated/cost-baseline \\
    --accept TC01,TC02 --reject TC03 --reviewer alice --note "人工确认"

--cases 可以是目录(读其中 *.yaml)或单个 YAML 文件;--accept/--reject 可重复,
值可以是 case_id 或文件名(不含扩展名)。未被点名的用例保持原样。

增量 C:--clarifications 指定澄清清单持久化目录;--answer id=内容 回填答案;
--accept-clarification id[=署名] 接受疑问风险。存在 blocking open question 时
accept 会被拦截并在报告中给出明确 reason。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_review import review_files  # noqa: E402
from core.clarification_lists import ClarificationStore, extract_items  # noqa: E402


def _case_paths(target: str | Path) -> list[Path]:
    path = Path(target)
    if path.is_dir():
        return sorted(item for item in path.glob("*.yaml") if not item.name.startswith("_"))
    if path.is_file():
        return [path]
    raise FileNotFoundError(path)


def _load_cases(paths: list[Path]) -> list[tuple[Path, str, dict]]:
    loaded: list[tuple[Path, str, dict]] = []
    for path in paths:
        case = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(case, dict):
            continue
        case_id = str(case.get("case_id") or path.stem)
        loaded.append((path, case_id, case))
    return loaded


def _value_of(item: dict, key: str) -> str:
    value = item.get(key, "")
    return value.args[0] if isinstance(value, KeyError) and value.args else str(value)


def run(cases: str | Path, *, accept: list[str] | None = None,
        reject: list[str] | None = None, reviewer: str = "", note: str = "",
        output: str | Path | None = None,
        clarifications: str | Path | None = None,
        answers: list[str] | None = None,
        accept_clarifications: list[str] | None = None) -> dict:
    paths = _case_paths(cases)
    loaded = _load_cases(paths)
    if (answers or accept_clarifications) and not clarifications:
        raise ValueError("--answer/--accept-clarification 需要 --clarifications 目录以持久化澄清清单")

    answered: list[dict] = []
    accepted_clarifications: list[dict] = []
    unmatched_answers: list[str] = []
    unmatched_accepted: list[str] = []

    store = ClarificationStore(clarifications) if clarifications else None
    if store is not None:
        for _path, case_id, case in loaded:
            store.merge(case_id, extract_items(case))

    if store is not None:
        for spec in answers or []:
            text = str(spec)
            if "=" not in text:
                raise ValueError(f"--answer 格式应为 id=内容: {text!r}")
            item_id, value = (part.strip() for part in text.split("=", 1))
            if not item_id:
                raise ValueError(f"--answer 缺少澄清项 id: {text!r}")
            hits = 0
            for _path, case_id, _case in loaded:
                if any(item["id"] == item_id for item in store.load(case_id)):
                    updated = store.answer(case_id, item_id, value, answered_by=reviewer)
                    answered.append({
                        "case_id": case_id, "id": item_id, "status": updated["status"],
                        "answer": updated["answer"], "answered_by": updated["answered_by"],
                    })
                    hits += 1
            if not hits:
                unmatched_answers.append(item_id)

        for spec in accept_clarifications or []:
            text = str(spec)
            item_id, _sep, signer = text.partition("=")
            item_id = item_id.strip()
            signer = signer.strip() or str(reviewer or "").strip()
            if not item_id:
                raise ValueError(f"--accept-clarification 缺少澄清项 id: {text!r}")
            if not signer:
                raise ValueError("--accept-clarification 需要署名: 使用 id=署名 或在命令行提供 --reviewer")
            hits = 0
            for _path, case_id, _case in loaded:
                if any(item["id"] == item_id for item in store.load(case_id)):
                    updated = store.accept(case_id, item_id, answered_by=signer, note=note)
                    accepted_clarifications.append({
                        "case_id": case_id, "id": item_id, "status": updated["status"],
                        "answered_by": updated["answered_by"],
                    })
                    hits += 1
            if not hits:
                unmatched_accepted.append(item_id)

    report = review_files(paths, accept=accept or [], reject=reject or [],
                          reviewer=reviewer, note=note, clarifications=clarifications)
    report["answered"] = answered
    report["accepted_clarifications"] = accepted_clarifications
    report["unmatched_answers"] = unmatched_answers
    report["unmatched_accepted_clarifications"] = unmatched_accepted
    if store is not None:
        report["clarifications"] = {
            case_id: store.overlay(case_id, extract_items(case))
            for _path, case_id, case in loaded
        }
    if output:
        Path(output).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="用例人工复核:accept → human_verified")
    parser.add_argument("--cases", required=True, help="用例目录或单个 YAML 文件")
    parser.add_argument("--accept", action="append", default=[], help="接受的 case_id(可重复)")
    parser.add_argument("--reject", action="append", default=[], help="驳回的 case_id(可重复)")
    parser.add_argument("--reviewer", default="", help="复核人")
    parser.add_argument("--note", default="", help="复核备注")
    parser.add_argument("--output", help="复核台账 JSON 输出路径")
    parser.add_argument("--clarifications", help="澄清清单持久化目录")
    parser.add_argument("--answer", action="append", default=[],
                        help="回答澄清项,格式 id=内容(可重复)")
    parser.add_argument("--accept-clarification", action="append", default=[],
                        help="接受澄清项风险并留署名,格式 id[=署名](可重复)")
    args = parser.parse_args()
    if not args.accept and not args.reject and not args.answer and not args.accept_clarification:
        print("至少需要 --accept / --reject / --answer / --accept-clarification 之一",
              file=sys.stderr)
        return 2
    try:
        report = run(args.cases, accept=args.accept, reject=args.reject,
                     reviewer=args.reviewer, note=args.note, output=args.output,
                     clarifications=args.clarifications, answers=args.answer,
                     accept_clarifications=args.accept_clarification)
    except (ValueError, KeyError) as exc:
        print(_value_of({"error": exc}, "error"), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report.get("blocked") or report.get("unmatched_answers") \
            or report.get("unmatched_accepted_clarifications"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
