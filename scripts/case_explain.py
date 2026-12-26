"""crosscheck case-explain —— 解释用例的判定标准与成功规则。

  python scripts/case_explain.py TC-001 --cases workspace/cases --json
  python scripts/case_explain.py --cases workspace/cases/generated/cost-baseline

输出每条断言的"来源 / 算子 / 严格性 / 证据要求 / 谁定的 / 为什么",以及
成功规则(哪些必须过、权重、临界项、部分通过条件、硬约束)。
--cases 可以是目录(读其中 *.yaml/*.yml)或单个文件;case_id 省略时解释全部用例。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.success_rule import explain_case, format_explain_text  # noqa: E402


def _case_paths(target: str | Path) -> list[Path]:
    path = Path(target)
    if path.is_dir():
        return sorted(item for item in list(path.glob("*.yaml")) + list(path.glob("*.yml"))
                      if not item.name.startswith("_"))
    if path.is_file():
        return [path]
    raise FileNotFoundError(f"用例路径不存在: {target}")


def _load_cases(paths: list[Path]) -> list[tuple[Path, str, dict]]:
    loaded: list[tuple[Path, str, dict]] = []
    for path in paths:
        case = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(case, dict):
            continue
        case_id = str(case.get("case_id") or path.stem)
        loaded.append((path, case_id, case))
    return loaded


def run(cases: str | Path, case_id: str = "", *, default_author: str = "",
        output: str | Path | None = None) -> dict:
    paths = _case_paths(cases)
    loaded = _load_cases(paths)
    wanted = str(case_id or "").strip()
    if wanted:
        matched = [(path, cid, case) for path, cid, case in loaded
                   if cid == wanted or path.stem == wanted]
        if not matched:
            raise KeyError(f"未找到用例: {wanted}")
    else:
        matched = loaded
    reports = [explain_case(case, default_author=default_author)
               for _path, _cid, case in matched]
    payload = {
        "cases": reports,
        "count": len(reports),
        "found": len(reports),
        "query": wanted,
    }
    if output:
        Path(output).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="解释用例判定标准与成功规则")
    parser.add_argument("case_id", nargs="?", default="", help="case_id(省略则解释全部用例)")
    parser.add_argument("--cases", default="workspace/cases", help="用例目录或单个 YAML 文件")
    parser.add_argument("--author", default="", help="未写 provenance 时的默认署名")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    parser.add_argument("--output", help="解释报告 JSON 输出路径")
    args = parser.parse_args()
    try:
        payload = run(args.cases, args.case_id, default_author=args.author,
                      output=args.output)
    except (KeyError, FileNotFoundError, ValueError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(str(message), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for report in payload["cases"]:
            print(format_explain_text(report))
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
