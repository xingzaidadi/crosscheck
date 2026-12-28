"""crosscheck case-bind —— v2 用例执行绑定生成 + 校验(对齐 target suite)。

  python scripts/case_bind.py --cases workspace/reports/.../cases-rekeyed \
      --suite workspace/suites/<suite_id> \
      [--out-dir workspace/reports/.../cases-bound] [--write] \
      [--output bind-report.json] [--json]

--cases     v2 用例目录(读 *.yaml / *.yml)或单个 YAML 文件;
--suite     suite 目录(含 suite.yaml)或 suite.yaml 路径;workspace 默认按 <workspace>/suites/ 布局推导;
--workspace workspace 根(可选,显式指定 SuiteContext 的 workspace);
--out-dir   把校验通过的用例写到该目录(不动原件);
--write     把校验通过的用例写回原文件(与 --out-dir 互斥);
--output    JSON 报告输出路径;
--json      只向 stdout 输出 JSON 结果。

生成器只补齐执行绑定(suite_id / execution / cleanup / 审批失效标记),不改业务字段;
校验链用真实 compile_case 做 dry-run,只有 dry-run 通过才把 status 提升为 ready。
未通过校验的用例保持原样,列入 errors 并让进程退出码为 2。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_execution_binding import bind_case, load_suite_bundle  # noqa: E402


def _case_paths(target: str | Path) -> list[Path]:
    path = Path(target)
    if path.is_dir():
        return sorted(item for item in [*path.glob("*.yaml"), *path.glob("*.yml")]
                      if not item.name.startswith("_"))
    if path.is_file():
        return [path]
    raise FileNotFoundError(f"用例文件或目录不存在: {target}")


def _error_row(path: Path, messages: list[str]) -> dict:
    return {
        "case_id": path.stem,
        "file": str(path),
        "ready": False,
        "status": "",
        "execution": {},
        "approval": {},
        "errors": messages,
        "notes": [],
        "compile": {},
    }


def run(cases: str | Path, *, suite: str | Path, workspace: str | Path | None = None,
        out_dir: str | Path | None = None, write: bool = False,
        output: str | Path | None = None) -> dict:
    if write and out_dir:
        raise ValueError("--write 与 --out-dir 不能同时使用")
    bundle = load_suite_bundle(suite, workspace)
    paths = _case_paths(cases)
    out_path = Path(out_dir) if out_dir else None
    rows: list[dict] = []
    written: list[str] = []
    for path in paths:
        try:
            case = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            rows.append(_error_row(path, [f"YAML 解析失败: {exc}"]))
            continue
        if not isinstance(case, dict):
            rows.append(_error_row(path, ["用例内容必须是对象"]))
            continue
        try:
            report = bind_case(case, bundle=bundle)
        except (ValueError, KeyError, TypeError) as exc:
            rows.append(_error_row(path, [str(exc)]))
            continue
        row = {key: report[key] for key in (
            "case_id", "ready", "status", "execution", "approval", "errors", "notes", "compile")}
        row["file"] = str(path)
        rows.append(row)
        if report["ready"] and (write or out_path is not None):
            target = path if write else out_path / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                yaml.safe_dump(report["bound_case"], allow_unicode=True, sort_keys=False),
                encoding="utf-8", newline="\n")
            written.append(str(target))
    payload = {
        "schema_version": 1,
        "suite_id": bundle["suite_id"],
        "suite_dir": str(bundle["suite_dir"]),
        "cases": rows,
        "total": len(rows),
        "ready": sum(1 for row in rows if row["ready"]),
        "failed": [row["case_id"] for row in rows if not row["ready"]],
        "written": written,
    }
    if output:
        report_path = Path(output)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8", newline="\n")
        payload["report"] = str(report_path)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="v2 用例执行绑定生成 + 校验(对齐 target suite,dry-run compile_case)")
    parser.add_argument("--cases", required=True, help="v2 用例目录或单个 YAML 文件")
    parser.add_argument("--suite", required=True, help="suite 目录(含 suite.yaml)或 suite.yaml")
    parser.add_argument("--workspace", default=None,
                        help="workspace 根(缺省由 <workspace>/suites/ 布局推导)")
    parser.add_argument("--out-dir", dest="out_dir", default=None,
                        help="把绑定通过的用例写到该目录(不动原件)")
    parser.add_argument("--write", action="store_true", help="把绑定通过的用例写回原文件")
    parser.add_argument("--output", default=None, help="JSON 报告输出路径")
    parser.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON 结果")
    args = parser.parse_args(argv)
    try:
        payload = run(args.cases, suite=args.suite, workspace=args.workspace,
                      out_dir=args.out_dir, write=args.write, output=args.output)
    except (FileNotFoundError, ValueError, KeyError, yaml.YAMLError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"suite {payload['suite_id']}: {payload['ready']}/{payload['total']} 条用例绑定通过")
        for row in payload["cases"]:
            marker = "OK  " if row["ready"] else "FAIL"
            mode = (row.get("execution") or {}).get("mode", "")
            print(f"{marker} {row['case_id']} → status={row['status']} mode={mode}")
            for error in row["errors"]:
                print(f"     - {error}")
        for path in payload["written"]:
            print(f"已写入 {path}")
        if payload.get("report"):
            print(f"报告已写入 {payload['report']}")
    return 0 if not payload["failed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
