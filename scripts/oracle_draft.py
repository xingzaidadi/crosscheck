"""xlsx/csv 用例 + 抓包/DOM → draft oracle(阶段 D)。

用法:
    python scripts/oracle_draft.py --cases workspace/cases/成本测算.xlsx \
        --capture workspace/captures/TC01-02.json --outdir workspace/cases/oracle-drafts

输入:
  --cases   用例表(xlsx/csv/json/yaml,列名同 case_run)
  --capture 抓包事件 JSON:``[{case_id, method, path, status, body}]`` 或
            ``{"captures": [...]}``(body 可为响应体或 ``{"response": {...}}``)
  --dom     单个 HTML 文本用于所有用例,或 --dom-map ``{case_id: html 路径}``

产物:
  <outdir>/<case_id>.draft.yaml,``verify_status: draft`` + ``_needs_review``;
  执行链不读草稿,人审后才搬进正式用例。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from core.case_source import read_cases  # noqa: E402
from core.oracle_drafting import draft_cases, draft_path  # noqa: E402
from core.workspace import workspace_root  # noqa: E402


def _load_capture(path: str) -> object:
    if not path:
        return []
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _html_text(path: str) -> str:
    """HTML → 纯文本(去标签),只用于“页面文字是否包含”草稿。"""
    import re

    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", text)


def _dom_texts(args) -> dict[str, str]:
    if args.dom:
        text = _html_text(args.dom)
        return {"": text}
    if args.dom_map:
        mapping = json.loads(Path(args.dom_map).read_text(encoding="utf-8"))
        return {str(k): _html_text(str(v)) for k, v in mapping.items()}
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用例预期 → draft oracle(人审后晋级)")
    parser.add_argument("--cases", required=True, help="xlsx/csv/json/yaml 用例文件")
    parser.add_argument("--sheet", default=None, help="xlsx sheet 名")
    parser.add_argument("--capture", default="", help="抓包事件 JSON")
    parser.add_argument("--dom", default="", help="单个 HTML 文件(所有用例共用)")
    parser.add_argument("--dom-map", default="", help="JSON: {case_id: html 路径}")
    parser.add_argument("--outdir", default="", help="草稿输出目录")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 条用例")
    parser.add_argument("--dry-run", action="store_true", help="只打印,不落盘")
    args = parser.parse_args(argv)

    cases = read_cases(args.cases, sheet=args.sheet)
    if args.limit:
        cases = cases[: args.limit]
    dom_texts = _dom_texts(args)
    if "" in dom_texts:
        shared = dom_texts.pop("")
        dom_texts.update({str(case.case_id): shared for case in cases})
    drafts = draft_cases(cases, capture=_load_capture(args.capture), dom_texts=dom_texts)

    if args.dry_run:
        print(json.dumps(drafts, ensure_ascii=False, indent=2))
        return 0

    outdir = Path(args.outdir) if args.outdir else workspace_root() / "cases" / "oracle-drafts"
    outdir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for draft in drafts:
        path = draft_path(outdir, str(draft["case_id"]))
        path.write_text(yaml.safe_dump(draft, allow_unicode=True, sort_keys=False),
                        encoding="utf-8")
        written.append(str(path))
    coverage = {str(draft["case_id"]): f"{draft['covered_lines']}/{draft['expectation_lines']}"
                for draft in drafts}
    print(json.dumps({"status": "DRAFTED", "written": written, "coverage": coverage,
                      "needs_review": {str(d["case_id"]): d["_needs_review"] for d in drafts}},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
