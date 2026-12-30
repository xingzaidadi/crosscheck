"""pilot run_report 生成 CLI：多轮 case-run summary.json → evidence/<system>-summary.json。

用法:
    python scripts/pilot_report.py --manifest workspace/reports/phase5-acceptance/pilot-manifest.yaml \
        --spec workspace/reports/phase5-acceptance/pilot-evidence.yaml \
        --runs-dir workspace/reports/case-runs \
        --db-soak workspace/reports/phase5-acceptance/live-db-soak.json \
        [--base .] [--write]

- spec 按系统列出 rounds(case-run 的 run_id 列表)、可选 db_soak(live-db-soak 的
  system_summary 键)与 note;
- --write 时把报告写到 manifest 里该系统 run_report 的相对路径,并打印文件 sha256
  (回填 manifest 的 run_report_sha256);
- 打印 JSON {"passed", "systems": [...]};全部系统 verification_level=pilot → exit 0,
  有系统未达 pilot → exit 1;参数/spec/轮次缺失 → exit 2。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.pilot_report import build_report, db_soak_entry, load_round  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="聚合多轮 case-run summary.json → pilot run_report(单系统证据 JSON)")
    parser.add_argument("--manifest", required=True, help="pilot manifest yaml(读各系统 run_report 相对路径)")
    parser.add_argument("--spec", required=True,
                        help="证据清单 yaml:systems.<id>.{rounds:[run_id], db_soak?, note?}")
    parser.add_argument("--runs-dir", default="workspace/reports/case-runs",
                        help="case-run 产物根目录(每轮 <run_id>/summary.json)")
    parser.add_argument("--db-soak", default="",
                        help="live-db-soak.json 路径(spec 的 db_soak 字段引用其 system_summary 键)")
    parser.add_argument("--base", default="", help="报告里 source 相对路径的基准目录(默认不转换)")
    parser.add_argument("--write", action="store_true",
                        help="把报告写到 manifest 声明的 run_report 路径")
    return parser


def _fail(message: str) -> int:
    print(f"ERROR: {message}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    manifest_path = Path(args.manifest)
    if not manifest_path.is_file():
        return _fail(f"manifest not found: {manifest_path}")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    bound = {str(s.get("id")): s for s in manifest.get("systems") or []}
    spec_path = Path(args.spec)
    if not spec_path.is_file():
        return _fail(f"spec not found: {spec_path}")
    spec = yaml.safe_load(spec_path.read_text(encoding="utf-8")) or {}
    entries = spec.get("systems") or {}

    soak = None
    if args.db_soak:
        soak_path = Path(args.db_soak)
        if not soak_path.is_file():
            return _fail(f"db soak report not found: {soak_path}")
        soak = json.loads(soak_path.read_text(encoding="utf-8-sig"))

    manifest_dir = manifest_path.parent
    base = Path(args.base) if args.base else None
    runs_dir = Path(args.runs_dir)
    rows: list[dict] = []
    for sid, entry in entries.items():
        sid = str(sid)
        if sid not in bound:
            return _fail(f"system {sid} not in manifest {manifest_path}")
        entry = entry or {}
        rounds = []
        for rid in entry.get("rounds") or []:
            try:
                rounds.append(load_round(runs_dir, str(rid), base=base))
            except FileNotFoundError as exc:
                return _fail(f"round {rid} for {sid}: {exc}")
        soak_entry = None
        key = entry.get("db_soak")
        if key:
            soak_entry = db_soak_entry(soak or {}, str(key))
            if soak_entry is None:
                return _fail(f"db_soak {key} for {sid} not found in --db-soak report")
        report = build_report(sid, rounds, db_soak=soak_entry, note=str(entry.get("note") or ""))

        rel = str(bound[sid].get("run_report") or "")
        sha = ""
        if rel:
            target = (manifest_dir / rel).resolve()
            try:
                target.relative_to(manifest_dir.resolve())
            except ValueError:
                return _fail(f"run_report for {sid} escapes manifest directory: {rel}")
            text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
            sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if args.write:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8"))
        rows.append({
            "id": sid,
            "verification_level": report["verification_level"],
            "total": report["total"], "pass": report["pass"],
            "failed": report["failed"], "blocked": report["blocked"],
            "inconclusive": report["inconclusive"], "soak_runs": report["soak_runs"],
            "layers": {k: v["cases"] for k, v in report["layers"].items()},
            "gaps": report["gaps"],
            "run_report": rel, "sha256": sha,
        })
    passed = bool(rows) and all(r["verification_level"] == "pilot" for r in rows)
    print(json.dumps({"passed": passed, "systems": rows}, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
