"""crosscheck case-merge —— 三方语义合并:原用例 / 导出文件 / 人工修改后。

  python scripts/case_merge.py --cases workspace/cases/generated/cost-baseline \\
      --exported workspace/exports/cost-baseline.xlsx \\
      --modified workspace/exports/cost-baseline.modified.xlsx \\
      --out workspace/merge [--apply] [--json]

--cases    原用例目录或文件(.yaml/.yml/.json);
--modified 人工修改后的导出表(.xlsx / .json / .yaml,由 case-export 导出后人工编辑);
--exported 导出时的人工复核表(可选;缺省以原用例当前状态为基线);
--out      输出目录(默认 workspace/merge):cases/ 合并后用例 YAML、
           merge_report.json 机器可读结果、merge_review.md 人工复核清单;
--apply    把合并结果写回原用例文件(只重写有变更的文件);
--json     只向 stdout 输出 JSON 结果。

规则见 core.case_export_merge.three_way_merge:人工没改 → 保留原用例当前值;
原用例没变且人工改了 → 采用人工修改;双方都改且不同 → 冲突保留原用例并进
review;内容变更后重算 content_hash,已审批用例标记 needs_reapproval。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_export_merge import three_way_merge  # noqa: E402
from core.reporting.case_exporter import (  # noqa: E402
    _text,
    import_exported_xlsx,
)

_BAD_FILENAME = re.compile(r"[^\w.\-]+")


# ── 读入 ──────────────────────────────────────────────────────────────

def _load_structured(file: Path):
    text = file.read_text(encoding="utf-8-sig")
    return json.loads(text) if file.suffix.lower() == ".json" else yaml.safe_load(text)


def load_rows(path: str | Path) -> list[dict]:
    """读人工修改后的导出表:xlsx(import_exported_xlsx)/ json / yaml(行列表)。"""
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(f"修改表文件不存在: {path}")
    suffix = file.suffix.lower()
    if suffix == ".xlsx":
        return import_exported_xlsx(file)
    data = _load_structured(file)
    if isinstance(data, dict) and isinstance(data.get("rows"), list):
        data = data["rows"]
    if not isinstance(data, list):
        raise ValueError(f"修改表必须是行列表(list / {{'rows': [...]}}): {path}")
    return [row for row in data if isinstance(row, dict)]


def _load_cases_with_files(cases: str | Path) -> list[tuple[Path, Any, list[dict]]]:
    """→ [(文件, 原始容器, 该文件里的用例列表)];保留容器形状以便 --apply 写回。"""
    target = Path(cases)
    if target.is_dir():
        files = sorted([*target.glob("*.yaml"), *target.glob("*.yml"), *target.glob("*.json")])
    elif target.is_file():
        files = [target]
    else:
        raise FileNotFoundError(f"用例文件或目录不存在: {cases}")
    loaded: list[tuple[Path, Any, list[dict]]] = []
    for file in files:
        data = _load_structured(file)
        if isinstance(data, list):
            items = [item for item in data if isinstance(item, dict)]
        elif isinstance(data, dict) and isinstance(data.get("cases"), list):
            items = [item for item in data["cases"] if isinstance(item, dict)]
        elif isinstance(data, dict):
            items = [data]
        else:
            items = []
        loaded.append((file, data, items))
    return loaded


# ── 写出 ──────────────────────────────────────────────────────────────

def _case_filename(case_id: str, used: set[str]) -> str:
    base = _BAD_FILENAME.sub("_", str(case_id).replace("/", "__")).strip("._") or "case"
    name = base
    suffix = 2
    while name in used:
        name = f"{base}-{suffix}"
        suffix += 1
    used.add(name)
    return name + ".yaml"


def _replace_in_container(container: Any, merged_by_id: dict[str, dict],
                          merged_ids: set[str]) -> Any:
    if isinstance(container, list):
        result = []
        for item in container:
            cid = _text(item.get("case_id")).strip() if isinstance(item, dict) else ""
            result.append(merged_by_id[cid] if cid in merged_ids else item)
        return result
    if isinstance(container, dict) and isinstance(container.get("cases"), list):
        updated = dict(container)
        updated["cases"] = _replace_in_container(container["cases"], merged_by_id, merged_ids)
        return updated
    if isinstance(container, dict):
        cid = _text(container.get("case_id")).strip()
        return merged_by_id[cid] if cid in merged_ids else container
    return container


def _write_back(file: Path, container: Any, merged_by_id: dict[str, dict],
                merged_ids: set[str]) -> None:
    updated = _replace_in_container(container, merged_by_id, merged_ids)
    if file.suffix.lower() == ".json":
        text = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
    else:
        text = yaml.safe_dump(updated, allow_unicode=True, sort_keys=False)
    file.write_text(text, encoding="utf-8", newline="\n")


def _review_markdown(result: dict) -> str:
    lines = ["# 三方合并人工复核清单", ""]
    lines.append(f"- 合并用例数：{len(result['merged'])}")
    lines.append(f"- 未变更用例数：{len(result['unchanged'])}")
    lines.append(f"- 冲突：{len(result['conflicts'])}")
    lines.append(f"- 需重新审批：{len(result['reapproval_required'])}")
    lines.append(f"- 未知用例：{len(result['unknown_cases'])}")

    lines.extend(["", "## 需重新审批", ""])
    if result["reapproval_required"]:
        for item in result["reapproval_required"]:
            lines.append(
                f"- [ ] {item['case_id']}：{item['previous_status'] or '未审批'} → needs_reapproval"
                f"（content_hash {str(item['previous_hash'])[:12] or '-'}"
                f" → {str(item['new_hash'])[:12] or '-'}）")
    else:
        lines.append("（无）")

    lines.extend(["", "## 冲突（保留原用例，需人工裁决）", ""])
    if result["conflicts"]:
        for item in result["conflicts"]:
            lines.append(f"- [ ] {item['case_id']} · {item['field']}：{item['reason']}")
            lines.append(f"  - 基线(导出时)：{item['base'] or '（空）'}")
            lines.append(f"  - 原用例(当前)：{item['original'] or '（空）'}")
            lines.append(f"  - 人工修改：{item['modified'] or '（空）'}")
    else:
        lines.append("（无）")

    lines.extend(["", "## 未知用例（不在原用例集中）", ""])
    if result["unknown_cases"]:
        for case_id in result["unknown_cases"]:
            lines.append(f"- [ ] {case_id}")
    else:
        lines.append("（无）")

    lines.extend(["", "## 已合并变更", ""])
    if result["changes"]:
        grouped: dict[str, list[str]] = {}
        for item in result["changes"]:
            grouped.setdefault(item["case_id"], []).append(item["field"])
        for case_id, fields in grouped.items():
            lines.append(f"- {case_id}：{'、'.join(fields)}")
    else:
        lines.append("（无）")
    lines.append("")
    return "\n".join(lines)


# ── 主流程 ────────────────────────────────────────────────────────────

def run(cases: str | Path, *, modified: str | Path, exported: str | Path | None = None,
        out: str | Path = "workspace/merge", apply: bool = False) -> dict:
    loaded = _load_cases_with_files(cases)
    originals = [case for _file, _container, items in loaded for case in items]
    modified_rows = load_rows(modified)
    exported_rows = load_rows(exported) if exported else None
    result = three_way_merge(originals, exported_rows=exported_rows,
                             modified_rows=modified_rows)

    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cases_out = out_dir / "cases"
    cases_out.mkdir(parents=True, exist_ok=True)
    used_names: set[str] = set()
    merged_by_id: dict[str, dict] = {}
    for case in result["cases"]:
        case_id = _text(case.get("case_id")).strip()
        if case_id:
            merged_by_id[case_id] = case
        name = _case_filename(case_id, used_names)
        (cases_out / name).write_text(
            yaml.safe_dump(case, allow_unicode=True, sort_keys=False),
            encoding="utf-8", newline="\n")

    merged_ids = set(result["merged"])
    if apply and merged_ids:
        for file, container, items in loaded:
            file_ids = {_text(case.get("case_id")).strip() for case in items}
            if file_ids & merged_ids:
                _write_back(file, container, merged_by_id, merged_ids)

    report_path = out_dir / "merge_report.json"
    payload = {k: v for k, v in result.items() if k not in {"cases", "written"}}
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8", newline="\n")
    review_path = out_dir / "merge_review.md"
    review_path.write_text(_review_markdown(result), encoding="utf-8", newline="\n")

    result["written"] = {"cases": str(cases_out), "report": str(report_path),
                         "review": str(review_path)}
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="三方语义合并:原用例 / 导出文件 / 人工修改后 → 合并结果 + 人工复核清单")
    parser.add_argument("--cases", required=True, help="原用例目录或文件(.yaml/.yml/.json)")
    parser.add_argument("--modified", required=True,
                        help="人工修改后的导出表(.xlsx / .json / .yaml)")
    parser.add_argument("--exported", default=None,
                        help="导出时的人工复核表(可选;缺省以原用例当前状态为基线)")
    parser.add_argument("--out", default="workspace/merge", help="输出目录(默认 workspace/merge)")
    parser.add_argument("--apply", action="store_true", help="把合并结果写回原用例文件")
    parser.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON 结果")
    args = parser.parse_args(argv)
    try:
        result = run(args.cases, modified=args.modified, exported=args.exported,
                     out=args.out, apply=args.apply)
    except (FileNotFoundError, ValueError, KeyError, json.JSONDecodeError, yaml.YAMLError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    payload = {k: v for k, v in result.items() if k not in {"cases", "written"}}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"合并完成：变更 {len(result['merged'])} 条，未变更 {len(result['unchanged'])} 条，"
          f"冲突 {len(result['conflicts'])} 条，需重新审批 {len(result['reapproval_required'])} 条")
    for key, path in result["written"].items():
        print(f"已写入 {key}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
