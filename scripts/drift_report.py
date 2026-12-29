"""Phase 3 三.1:DOM 漂移检测 / 漂移触发复认证 / 20 种元素变更演练 命令行入口。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import dom_snapshot as ds  # noqa: E402
from core import drift_detector as dd  # noqa: E402
from core import drift_drill as drill  # noqa: E402
from core.asset_recertification import request_recertification_from_drift  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

_SEVERITY_ORDER = {"none": 0, "minor": 1, "major": 2, "critical": 3}


def _load_assets(path: str | None) -> list[dict]:
    if not path:
        return []
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"assets 不可读: {path}") from exc
    if isinstance(payload, dict):
        payload = payload.get("assets") or []
    if not isinstance(payload, list):
        raise ValueError("assets 必须是列表或 {assets: [...]}")
    return [item for item in payload if isinstance(item, dict)]


def run_detect(baseline: str, current: str, *, assets: str | None = None,
               system: str = "", out: str | None = None) -> tuple[dict, str | None]:
    """两份快照 → 漂移报告;可选把 JSON 报告写到 ``out``。"""
    baseline_snapshot = ds.load_baseline(baseline)
    current_snapshot = ds.load_baseline(current)
    asset_list = _load_assets(assets)
    report = dd.detect_drift(baseline_snapshot, current_snapshot, assets=asset_list, system=system)
    written = None
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written = str(path)
    return report, written


def run_recertify(suite: str, report_path: str, *, requester: str, reason: str = "",
                  minimum_severity: str = "major") -> dict:
    """漂移报告文件 → 对受影响且已批准的资产半自动发起复认证。"""
    try:
        payload = json.loads(Path(report_path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"漂移报告不可读: {report_path}") from exc
    return request_recertification_from_drift(
        suite, payload, requester=requester, reason=reason or "", minimum_severity=minimum_severity)


def run_drill(out: str | None = None) -> tuple[dict, list[str]]:
    """20 种元素变更演练;可选把 JSON + 文本报告写到 ``out`` 目录。"""
    report = drill.run_drift_drill()
    written: list[str] = []
    if out:
        directory = Path(out)
        directory.mkdir(parents=True, exist_ok=True)
        json_path = directory / "drift_drill.json"
        txt_path = directory / "drift_drill.txt"
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        txt_path.write_text(drill.render_drill(report), encoding="utf-8")
        written = [str(json_path), str(txt_path)]
    return report, written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DOM 漂移检测 / 漂移触发复认证 / 元素变更演练")
    sub = parser.add_subparsers(dest="action", required=True)

    detect = sub.add_parser("detect", help="对比基线与当前 DOM 快照,输出漂移报告")
    detect.add_argument("--baseline", required=True)
    detect.add_argument("--current", required=True)
    detect.add_argument("--assets", help="资产清单 JSON(列表或 {assets: [...]})")
    detect.add_argument("--system", default="")
    detect.add_argument("--out", help="把漂移报告 JSON 写到该路径")
    detect.add_argument("--json", action="store_true")
    detect.add_argument("--fail-on-drift", dest="fail_on_drift", action="store_true",
                        help="严重度 ≥ major 时返回码 4")

    recert = sub.add_parser("recertify", help="按漂移报告对受影响已批准资产发起复认证")
    recert.add_argument("--suite", required=True)
    recert.add_argument("--report", required=True, help="drift detect 输出的 JSON 报告")
    recert.add_argument("--requester", required=True)
    recert.add_argument("--reason", default="")
    recert.add_argument("--minimum-severity", dest="minimum_severity", default="major",
                        choices=("minor", "major", "critical"))
    recert.add_argument("--json", action="store_true")

    drill_cmd = sub.add_parser("drill", help="20 种元素变更演练(适配成功率 / 错误 PASS / 召回)")
    drill_cmd.add_argument("--out", help="输出目录(drift_drill.json + drift_drill.txt)")
    drill_cmd.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.action == "detect":
        try:
            report, written = run_detect(args.baseline, args.current, assets=args.assets,
                                         system=args.system, out=args.out)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(dd.render_report(report))
            if written:
                print(f"报告已写入: {written}")
        if args.fail_on_drift and _SEVERITY_ORDER.get(report["severity"], 0) >= _SEVERITY_ORDER["major"]:
            return 4
        return 0
    if args.action == "recertify":
        try:
            result = run_recertify(args.suite, args.report, requester=args.requester,
                                   reason=args.reason, minimum_severity=args.minimum_severity)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.action == "drill":
        report, written = run_drill(args.out)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(drill.render_drill(report))
            for path in written:
                print(f"演练结果已写入: {path}")
        return 0 if report["summary"]["passed"] else 4
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
