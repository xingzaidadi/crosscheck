"""crosscheck case-export —— 把 v2 用例导出成 Markdown 人工复核稿 / xlsx 复核表。

  python scripts/case_export.py --cases workspace/cases/generated/cost-baseline \\
      --out workspace/exports --format both --stem cost-baseline

--cases   v2 用例目录或文件(.yaml/.yml/.json);--out 输出目录(默认 workspace/exports);
--format  md | xlsx | both(默认 md);--stem 输出文件名主干(默认 cases);
--sheet-name xlsx 工作表名(默认 cases_review)。

导出的 xlsx 表头 = core.reporting.case_exporter.COLUMNS,可被
core.reporting.case_exporter.import_exported_xlsx 读回,也可被现有导入器按
name/risk/steps/expected/module 列再读入。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.reporting.case_exporter import export_markdown, export_xlsx  # noqa: E402


def load_cases(path: str | Path) -> list[dict]:
    """读目录或单文件里的用例对象(list / {"cases": [...]} / 单 dict)。"""
    target = Path(path)
    if target.is_dir():
        files = sorted([*target.glob("*.yaml"), *target.glob("*.yml"), *target.glob("*.json")])
    elif target.is_file():
        files = [target]
    else:
        raise FileNotFoundError(f"用例文件或目录不存在: {path}")
    cases: list[dict] = []
    for file in files:
        text = file.read_text(encoding="utf-8-sig")
        data = json.loads(text) if file.suffix.lower() == ".json" else yaml.safe_load(text)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and isinstance(data.get("cases"), list):
            items = data["cases"]
        else:
            items = [data]
        cases.extend(item for item in items if isinstance(item, dict))
    return cases


def run(cases: str | Path, *, out: str | Path = "workspace/exports", fmt: str = "md",
        stem: str = "cases", sheet_name: str = "cases_review") -> dict:
    if fmt not in {"md", "xlsx", "both"}:
        raise ValueError(f"--format 必须是 md / xlsx / both，收到: {fmt!r}")
    items = load_cases(cases)
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    if fmt in {"md", "both"}:
        written["markdown"] = str(export_markdown(items, out_dir / f"{stem}.md"))
    if fmt in {"xlsx", "both"}:
        written["xlsx"] = str(export_xlsx(items, out_dir / f"{stem}.xlsx",
                                          sheet_name=sheet_name))
    return {"schema_version": 1, "cases": str(cases), "count": len(items),
            "format": fmt, "written": written}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v2 用例导出为 Markdown / xlsx 人工复核稿")
    parser.add_argument("--cases", required=True, help="v2 用例目录或文件")
    parser.add_argument("--out", default="workspace/exports", help="输出目录(默认 workspace/exports)")
    parser.add_argument("--format", choices=["md", "xlsx", "both"], default="md",
                        help="导出格式(默认 md)")
    parser.add_argument("--stem", default="cases", help="输出文件名主干(默认 cases)")
    parser.add_argument("--sheet-name", dest="sheet_name", default="cases_review",
                        help="xlsx 工作表名(默认 cases_review)")
    args = parser.parse_args(argv)
    try:
        result = run(args.cases, out=args.out, fmt=args.format, stem=args.stem,
                     sheet_name=args.sheet_name)
    except (FileNotFoundError, ValueError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"已导出 {result['count']} 条用例（格式 {result['format']}）")
    for key, path in result["written"].items():
        print(f"已写入 {key}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
