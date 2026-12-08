"""套件运行历史：扫描 reports/case-suites/*/summary.json，出索引与趋势。

summary.json 是跨运行唯一事实源；历史索引只做聚合，不复制执行结论。
旧运行缺 flaky/data_missing/failure_classes 时按 0 兼容，failure_classes
缺字段时从 cases 行回填，避免趋势因为 schema 演进断档。

两个运营缺口在此收口：
- 按套件过滤：全局 history.json 之外，每次运行还刷新
  history-<suite_id>.json，报告历史块只对比同套件运行；
- 保留窗口清理：prune_runs 只删除窗口外、带 summary.json 的运行目录，
  当前运行与无法解析的目录一律不动。
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from core.observability import observe_swallowed
from core.reporting.failure_buckets import BUCKET_ORDER, classify_row

DEFAULT_KEEP = 50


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


def _norm_suite(suite_id) -> str:
    return str(suite_id or "").strip()


def _history_filename(suite_id: str) -> str:
    """全局用 history.json，套件专属用 history-<slug>.json（slug 限长60）。"""
    if not suite_id:
        return "history.json"
    slug = re.sub(r"[^0-9A-Za-z._-]+", "-", suite_id).strip("-._")[:60]
    return f"history-{slug or 'suite'}.json"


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


def load_history(runs_root: str | Path, *, limit: int | None = None,
                 suite_id: str | None = None) -> list[dict]:
    """按生成时间从老到新返回历史运行；limit 只保留最近 N 次。

    suite_id 非空时只返回该套件的运行；旧运行没有套件标识（空串），
    不会被匹配进任何指定套件。空值/空白等价于不过滤。
    """
    root = Path(runs_root)
    if not root.is_dir():
        return []
    wanted = _norm_suite(suite_id)
    entries: list[dict] = []
    for summary_path in root.glob("*/summary.json"):
        summary = _load_summary(summary_path)
        if summary is None:
            continue
        entry = _history_entry(summary, summary_path.parent.name)
        if wanted and entry["suite_id"] != wanted:
            continue
        entries.append(entry)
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


def write_history(runs_root: str | Path, *, limit: int | None = None,
                  suite_id: str | None = None) -> Path:
    """落 history.json（全局）或 history-<suite>.json（按套件过滤）。

    index.html 统一由 render_index 负责，两者都只读 summary.json。
    """
    root = Path(runs_root)
    root.mkdir(parents=True, exist_ok=True)
    wanted = _norm_suite(suite_id)
    entries = load_history(root, limit=limit, suite_id=wanted or None)
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "suite_id": wanted,
        "trend": summarize_history(entries),
        "runs": entries,
    }
    path = root / _history_filename(wanted)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def prune_runs(runs_root: str | Path, *, keep: int = DEFAULT_KEEP,
               exclude=(), dry_run: bool = False) -> dict:
    """保留最近 keep 次运行，删除更旧的运行目录。

    安全边界：只处理直接包含可解析 summary.json 的子目录；exclude（通常是
    当前运行目录名）即使落在窗口外也保留；keep<=0 关闭清理；dry_run 只
    报告不删除。删除失败记录到 errors，不影响其余目录与历史索引。
    """
    root = Path(runs_root)
    result = {"removed": [], "kept": 0, "errors": [], "dry_run": bool(dry_run)}
    try:
        keep = int(keep)
    except (TypeError, ValueError):
        keep = DEFAULT_KEEP
    if keep <= 0 or not root.is_dir():
        return result
    protected = {str(name) for name in exclude}
    entries: list[tuple[Path, dict]] = []
    for summary_path in root.glob("*/summary.json"):
        summary = _load_summary(summary_path)
        if summary is None:
            continue
        entries.append((summary_path.parent,
                        _history_entry(summary, summary_path.parent.name)))
    entries.sort(key=lambda pair: (pair[1]["generated_at"], pair[1]["run_id"]))
    if len(entries) <= keep:
        result["kept"] = len(entries)
        return result
    window = {directory.name for directory, _ in entries[-keep:]}
    removed: list[str] = []
    for directory, _ in entries:
        name = directory.name
        if name in window or name in protected:
            continue
        if not dry_run:
            try:
                shutil.rmtree(directory)
            except OSError as exc:
                observe_swallowed("suite_history.prune_runs", exc)
                result["errors"].append({"run_id": name, "error": str(exc)})
                continue
        removed.append(name)
    result["removed"] = removed
    result["kept"] = len(entries) - len(removed)
    return result


def publish_history(run_dir: str | Path, *, keep: int = DEFAULT_KEEP,
                    suite_id: str | None = None) -> dict:
    """运行收尾用：先按窗口清理旧运行，再刷新全局/套件 history 与总览。

    suite_id 缺省时从 run_dir/summary.json 的 suite 元数据读取；无套件
    标识的运行只刷新全局 history.json。
    """
    run_dir = Path(run_dir)
    root = run_dir.parent
    if suite_id is None:
        summary = _load_summary(run_dir / "summary.json") or {}
        suite_meta = summary.get("suite")
        suite_id = (_norm_suite(suite_meta.get("suite_id"))
                    if isinstance(suite_meta, dict) else "")
    sid = _norm_suite(suite_id)
    pruned = prune_runs(root, keep=keep, exclude=(run_dir.name,))
    history_path = write_history(root)
    suite_path = write_history(root, suite_id=sid) if sid else None
    from core.run_report import render_index
    index_path = render_index(root)
    return {
        "history": str(history_path),
        "suite_history": str(suite_path) if suite_path is not None else "",
        "index": str(index_path) if index_path is not None else "",
        "pruned": pruned,
    }
