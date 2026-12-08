"""套件运行历史：扫描 reports/case-suites/*/summary.json，出索引与趋势。

summary.json 是跨运行唯一事实源；历史索引只做聚合，不复制执行结论。
旧运行缺 flaky/data_missing/failure_classes 时按 0 兼容，failure_classes
缺字段时从 cases 行回填，避免趋势因为 schema 演进断档。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from core.observability import observe_swallowed
from core.reporting.failure_buckets import BUCKET_ORDER, classify_row


def _load_summary(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        observe_swallowed("suite_history.load_summary", exc)
        return None
    return value if isinstance(value, dict) else None


def _number(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _count(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _failure_classes(summary: dict) -> dict[str, int]:
    raw = summary.get("failure_classes") or {}
    if isinstance(raw, dict) and raw:
        return {bucket: _count(raw.get(bucket)) for bucket in BUCKET_ORDER}
    # 旧 summary 没有分类汇总时按逐例行回填，保持趋势可读。
    counts = {bucket: 0 for bucket in BUCKET_ORDER}
    for case in summary.get("cases") or []:
        if not isinstance(case, dict):
            continue
        bucket = classify_row(case, trust_hint=False)
        if bucket:
            counts[bucket] += 1
    return counts


def _history_entry(summary: dict, dirname: str) -> dict:
    suite = summary.get("suite") if isinstance(summary.get("suite"), dict) else {}
    total = _count(summary.get("total"))
    passed = _count(summary.get("pass"))
    duration = summary.get("duration_s")
    if duration in (None, ""):
        duration = suite.get("duration_s")
    return {
        "run_id": str(summary.get("run_id") or dirname),
        "generated_at": str(summary.get("generated_at") or suite.get("started_at") or ""),
        "status": str(summary.get("status") or ""),
        "suite_id": str(suite.get("suite_id") or ""),
        "total": total,
        "pass": passed,
        "fail": _count(summary.get("fail")),
        "skip": _count(summary.get("skip")),
        "data_missing": _count(summary.get("data_missing")),
        "flaky": _count(summary.get("flaky")),
        "duration_s": round(_number(duration), 3),
        "pass_rate": round(passed / total * 100, 1) if total else 0.0,
        "failure_classes": _failure_classes(summary),
    }


def load_history(runs_root: str | Path, *, limit: int | None = None) -> list[dict]:
    """按生成时间从老到新返回历史运行；limit 只保留最近 N 次。"""
    root = Path(runs_root)
    if not root.is_dir():
        return []
    entries: list[dict] = []
    for summary_path in root.glob("*/summary.json"):
        summary = _load_summary(summary_path)
        if summary is None:
            continue
        entries.append(_history_entry(summary, summary_path.parent.name))
    entries.sort(key=lambda entry: (entry["generated_at"], entry["run_id"]))
    return entries[-limit:] if limit and limit > 0 else entries


def summarize_history(entries: list[dict], *, window: int = 10) -> dict:
    """通过率序列、平均墙钟、flaky/数据缺失与四分类累计。"""
    recent = entries[-window:] if window and window > 0 else list(entries)
    rates = [_number(entry.get("pass_rate")) for entry in recent]
    durations = [_number(entry.get("duration_s")) for entry in entries]
    durations = [value for value in durations if value > 0]
    classes = {bucket: 0 for bucket in BUCKET_ORDER}
    for entry in entries:
        for bucket in BUCKET_ORDER:
            classes[bucket] += _count((entry.get("failure_classes") or {}).get(bucket))
    return {
        "runs": len(entries),
        "window": len(recent),
        "pass_rate_series": rates,
        "pass_rate_latest": rates[-1] if rates else 0.0,
        "pass_rate_prev": rates[-2] if len(rates) >= 2 else None,
        "pass_rate_avg": round(sum(rates) / len(rates), 1) if rates else 0.0,
        "duration_avg_s": round(sum(durations) / len(durations), 1) if durations else 0.0,
        "flaky_total": sum(_count(entry.get("flaky")) for entry in entries),
        "data_missing_total": sum(_count(entry.get("data_missing")) for entry in entries),
        "failure_classes_total": classes,
    }


def write_history(runs_root: str | Path, *, limit: int | None = None) -> Path:
    """落 history.json（机器可读）；index.html 由 render_index 负责。"""
    root = Path(runs_root)
    root.mkdir(parents=True, exist_ok=True)
    entries = load_history(root, limit=limit)
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "trend": summarize_history(entries),
        "runs": entries,
    }
    path = root / "history.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def publish_history(run_dir: str | Path) -> dict:
    """运行收尾用：在 run_dir 的父目录刷新 history.json 与总览 index.html。"""
    run_dir = Path(run_dir)
    root = run_dir.parent
    history_path = write_history(root)
    from core.run_report import render_index
    index_path = render_index(root)
    return {
        "history": str(history_path),
        "index": str(index_path) if index_path is not None else "",
    }
