"""crosscheck case-export —— 把 v2 用例导出成 Markdown 人工复核稿 / xlsx 复核表 / 流程文档。

  python scripts/case_export.py --cases workspace/cases/generated/cost-baseline \\
      --out workspace/exports --format both --stem cost-baseline

--cases   v2 用例目录或文件(.yaml/.yml/.json);--out 输出目录(默认 workspace/exports);
--format  md | xlsx | both | flow(默认 md);--stem 输出文件名主干(默认 cases);
--sheet-name xlsx 工作表名(默认 cases_review)。

--format flow:输入是 suite 目录(含 suite.yaml / suite.yml / suite.json)或 suite 文件,
把 sequences 导出为流程文档 <stem>-flow.md(步骤 / 变量 / 清理)。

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

from core.reporting.case_exporter import (  # noqa: E402
    export_markdown,
    export_sequence_flow,
    export_xlsx,
)

_SUITE_FILES = ("suite.yaml", "suite.yml", "suite.json")


def _load_structured(file: Path):
    """读 .json / .yaml 文件(容忍 BOM)。"""
    text = file.read_text(encoding="utf-8-sig")
    return json.loads(text) if file.suffix.lower() == ".json" else yaml.safe_load(text)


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
        data = _load_structured(file)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and isinstance(data.get("cases"), list):
            items = data["cases"]
        else:
            items = [data]
        cases.extend(item for item in items if isinstance(item, dict))
    return cases


def load_sequences(path: str | Path) -> tuple[list[dict], list[dict]]:
    """读 suite 目录(含 suite.yaml)或 suite 文件 → (sequences, cases)。"""
    target = Path(path)
    if target.is_dir():
        suite_file = next((target / name for name in _SUITE_FILES if (target / name).is_file()),
                          None)
        if suite_file is None:
            raise ValueError(
                f"目录里没有 suite.yaml / suite.yml / suite.json,无法导出流程: {path}")
        suite = _load_structured(suite_file)
        if isinstance(suite.get("cases"), list):
            cases = [item for item in suite["cases"] if isinstance(item, dict)]
        elif (target / "cases").is_dir():
            cases = load_cases(target / "cases")
        else:
            cases = []
    elif target.is_file():
        suite = _load_structured(target)
        if isinstance(suite, dict) and isinstance(suite.get("cases"), list):
            cases = [item for item in suite["cases"] if isinstance(item, dict)]
        elif (target.parent / "cases").is_dir():
            cases = load_cases(target.parent / "cases")
        else:
            cases = []
    else:
        raise FileNotFoundError(f"suite 文件或目录不存在: {path}")
    if not isinstance(suite, dict):
        raise ValueError(f"suite 文件内容必须是对象: {path}")
    raw_sequences = suite.get("sequences")
    sequences = [item for item in raw_sequences if isinstance(item, dict)] \
        if isinstance(raw_sequences, list) else []
    return sequences, cases


def run(cases: str | Path, *, out: str | Path = "workspace/exports", fmt: str = "md",
        stem: str = "cases", sheet_name: str = "cases_review") -> dict:
    if fmt not in {"md", "xlsx", "both", "flow"}:
        raise ValueError(f"--format 必须是 md / xlsx / both / flow，收到: {fmt!r}")
    out_dir = Path(out)
    if fmt == "flow":
        sequences, case_items = load_sequences(cases)
        if not sequences:
            raise ValueError(f"--format flow 需要 suite 里声明 sequences: {cases}")
        out_dir.mkdir(parents=True, exist_ok=True)
        written = {"flow": str(export_sequence_flow(
            sequences, case_items, out_dir / f"{stem}-flow.md"))}
        return {"schema_version": 1, "cases": str(cases), "count": len(sequences),
                "format": fmt, "written": written}
    items = load_cases(cases)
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
    parser.add_argument("--cases", required=True,
                        help="v2 用例目录或文件;--format flow 时为 suite 目录或 suite 文件")
    parser.add_argument("--out", default="workspace/exports", help="输出目录(默认 workspace/exports)")
    parser.add_argument("--format", choices=["md", "xlsx", "both", "flow"], default="md",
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
