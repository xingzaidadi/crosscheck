"""评测集骨架(方案 v1.6 §2.4):版本化清单 + 指标计算 + 门禁判定。

- 清单 ``evalset/manifest.yaml`` 随仓库版本化:组成 = 2 份真实 PRD(≥20 条规则)
  + 1 份 OpenAPI + 1 份 DB schema + 50 条历史失败样本 + 20 种元素变更模拟;
  门槛 = 需求抽取 0.90/0.90、意图采纳 0.70、Oracle 编译/采纳/幻觉 0.80/0.70/0、
  歧义疑问 0.70、边界可执行 0.70、归因三分类 0.85。
- 真实业务数据(PRD 文本、历史失败样本)放 workspace(业务数据外置,被 gitignore),
  清单用 path 引用;CI 无 workspace 时 workspace 引用缺失只记 warning,不判结构错。
- G6 评测集门禁:固定评测集回归,指标不达标不允许开启对应 feature 开关
  (``evaluate`` 返回逐项 gate 结论,``passed`` 为总门禁)。
本模块零业务、只用标准库 + PyYAML。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

import yaml

from core.observability import observe_swallowed

SCHEMA_VERSION = 1
DEFAULT_MANIFEST = Path("evalset/manifest.yaml")
DEFAULT_ELEMENT_CHANGES = Path("evalset/element_changes.yaml")

KINDS = ("prd", "openapi", "db_schema", "failure_samples", "element_change")
STATUSES = ("ready", "pending")
ELEMENT_CHANGE_CATEGORIES = ("selector", "structure", "text", "timing", "framework")

# 方案 v1.6 §2.4 门槛表:越大越好的下限门禁;UPPER_BOUND_GATES 为上限门禁(越小越好)
THRESHOLDS = {
    "extraction_recall": 0.90,
    "extraction_precision": 0.90,
    "intent_adoption_rate": 0.70,
    "oracle_compile_rate": 0.80,
    "oracle_adoption_rate": 0.70,
    "oracle_hallucination_rate": 0.0,
    "question_valid_ratio": 0.70,
    "boundary_executable_rate": 0.70,
    "attribution_accuracy": 0.85,
}
UPPER_BOUND_GATES = frozenset({"oracle_hallucination_rate"})

# 评测集组成下限(方案 v1.6 §2.4)
MIN_PRD_ITEMS = 2
MIN_PRD_RULES = 20
MIN_FAILURE_SAMPLES = 50
MIN_ELEMENT_CHANGES = 20
REQUIRED_KINDS = ("prd", "openapi", "db_schema", "failure_samples", "element_change")

WORKSPACE_PREFIX = "workspace/"

_ADOPT_TRUE = {"adopted", "accepted", "approved", "valid", "yes", "true", "1",
               "采纳", "接受", "有效", "合理"}


# ── 清单读取 / 哈希 ──────────────────────────────────────────────────

def load_manifest(path: str | Path = DEFAULT_MANIFEST) -> dict:
    """读取评测集清单 YAML,返回 dict;文件不存在或格式错误抛 ValueError。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"评测集清单不存在: {p}")
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"评测集清单格式错误(需要 dict): {p}")
    return data


def manifest_hash(manifest: dict) -> str:
    """清单内容的稳定哈希(canonical JSON 的 sha256),用于版本化绑定。"""
    canonical = json.dumps(manifest or {}, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_element_changes(path: str | Path = DEFAULT_ELEMENT_CHANGES) -> list[dict]:
    """读取 20 种元素变更模拟定义,返回 changes 列表。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"元素变更模拟定义不存在: {p}")
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("changes")
    return [item for item in data or [] if isinstance(item, dict)]


def validate_element_changes(changes: Iterable[dict]) -> list[str]:
    """校验元素变更模拟定义:恰好 20 条、id 唯一、字段齐全、category 合法。"""
    problems: list[str] = []
    rows = [item for item in changes or [] if isinstance(item, dict)]
    if len(rows) != MIN_ELEMENT_CHANGES:
        problems.append(f"元素变更模拟必须恰好 {MIN_ELEMENT_CHANGES} 条,当前 {len(rows)} 条")
    seen: set[str] = set()
    for index, item in enumerate(rows, start=1):
        change_id = str(item.get("id") or "").strip()
        if not change_id:
            problems.append(f"第 {index} 条元素变更缺少 id")
        elif change_id in seen:
            problems.append(f"元素变更 id 重复: {change_id}")
        seen.add(change_id)
        category = str(item.get("category") or "").strip()
        if category not in ELEMENT_CHANGE_CATEGORIES:
            problems.append(f"元素变更 {change_id or index} 的 category 非法: {category!r}"
                            f"(需为 {'/'.join(ELEMENT_CHANGE_CATEGORIES)})")
        for field in ("name", "description", "expected"):
            if not str(item.get(field) or "").strip():
                problems.append(f"元素变更 {change_id or index} 缺少 {field}")
    return problems


# ── 清单结构校验 ─────────────────────────────────────────────────────

def _resolve(root: Path | None, raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() or root is None else Path(root) / path


def validate_manifest(manifest: dict | None, *, root: str | Path | None = None,
                      check_files: bool = True, strict: bool = False) -> dict:
    """校验评测集清单结构,返回 {ok, problems, warnings, items, pending, complete, version, hash}。

    ``strict=False`` 时,workspace/ 下的业务数据引用缺失只记 warning(CI 无本机 workspace);
    ``strict=True`` 时同样记 problem。仓库内引用缺失一律记 problem。
    """
    problems: list[str] = []
    warnings: list[str] = []
    pending: list[str] = []
    base = Path(root) if root is not None else None

    if not isinstance(manifest, dict):
        return {"ok": False, "problems": ["清单不是 dict"], "warnings": [],
                "items": [], "pending": [], "complete": False, "version": "",
                "hash": ""}

    if manifest.get("schema_version") != SCHEMA_VERSION:
        problems.append(f"schema_version 必须为 {SCHEMA_VERSION}: "
                        f"{manifest.get('schema_version')!r}")
    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip():
        problems.append("version 必须为非空字符串")
    version = version if isinstance(version, str) else ""

    items = manifest.get("items")
    if not isinstance(items, list) or not items:
        problems.append("items 必须为非空列表")
        items = []

    seen_ids: set[str] = set()
    kind_counts: dict[str, int] = {kind: 0 for kind in KINDS}
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            problems.append(f"第 {index} 个评测项不是 dict")
            continue
        item_id = str(item.get("id") or "").strip()
        label = item_id or f"#{index}"
        if not item_id:
            problems.append(f"第 {index} 个评测项缺少 id")
        elif item_id in seen_ids:
            problems.append(f"评测项 id 重复: {item_id}")
        seen_ids.add(item_id)
        kind = str(item.get("kind") or "").strip()
        if kind not in KINDS:
            problems.append(f"评测项 {label} 的 kind 非法: {kind!r}(需为 {'/'.join(KINDS)})")
        else:
            kind_counts[kind] += 1
        status = str(item.get("status") or "").strip()
        if status not in STATUSES:
            problems.append(f"评测项 {label} 的 status 非法: {status!r}"
                            f"(需为 {'/'.join(STATUSES)})")
        if status == "pending":
            pending.append(item_id)
            continue
        raw_path = str(item.get("path") or "").strip()
        if not raw_path:
            problems.append(f"评测项 {label} 已就绪但缺少 path")
        elif check_files:
            target = _resolve(base, raw_path)
            if not target.exists():
                message = f"评测项 {label} 引用的文件不存在: {raw_path}"
                if raw_path.replace("\\", "/").startswith(WORKSPACE_PREFIX) and not strict:
                    warnings.append(message + "(workspace 业务数据外置,CI 无本机 workspace)")
                else:
                    problems.append(message)
        if kind == "prd":
            min_rules = item.get("min_rules")
            if not isinstance(min_rules, int) or isinstance(min_rules, bool) \
                    or min_rules < MIN_PRD_RULES:
                problems.append(f"评测项 {label}(prd) 的 min_rules 必须 ≥ {MIN_PRD_RULES}: "
                                f"{min_rules!r}")
        if kind == "failure_samples":
            count = item.get("count")
            if not isinstance(count, int) or isinstance(count, bool) \
                    or count < MIN_FAILURE_SAMPLES:
                problems.append(f"评测项 {label}(failure_samples) 的 count 必须 ≥ "
                                f"{MIN_FAILURE_SAMPLES}: {count!r}")
        if kind == "element_change":
            count = item.get("count")
            if not isinstance(count, int) or isinstance(count, bool) \
                    or count < MIN_ELEMENT_CHANGES:
                problems.append(f"评测项 {label}(element_change) 的 count 必须 ≥ "
                                f"{MIN_ELEMENT_CHANGES}: {count!r}")

    for kind in REQUIRED_KINDS:
        if kind_counts.get(kind, 0) < 1:
            problems.append(f"评测集缺少 {kind} 类型的评测项")
    if kind_counts.get("prd", 0) < MIN_PRD_ITEMS:
        problems.append(f"评测集至少需要 {MIN_PRD_ITEMS} 份真实 PRD,当前 {kind_counts.get('prd', 0)}")

    thresholds = manifest.get("thresholds")
    if not isinstance(thresholds, dict):
        problems.append("thresholds 必须为 dict")
    else:
        for name in THRESHOLDS:
            if name not in thresholds:
                problems.append(f"thresholds 缺少门槛: {name}")
        for name, value in thresholds.items():
            if name not in THRESHOLDS:
                problems.append(f"thresholds 含未知门槛: {name}")
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not (0.0 <= float(value) <= 1.0):
                problems.append(f"thresholds.{name} 必须在 [0, 1] 内: {value!r}")

    return {
        "ok": not problems,
        "problems": problems,
        "warnings": warnings,
        "items": [{"id": str(item.get("id") or ""), "kind": str(item.get("kind") or ""),
                   "status": str(item.get("status") or "")}
                  for item in items if isinstance(item, dict)],
        "pending": pending,
        "complete": not pending and not problems,
        "version": version,
        "hash": manifest_hash(manifest),
    }


# ── 指标计算(纯函数) ─────────────────────────────────────────────────

def _ratio(numerator: int, denominator: int) -> float | None:
    return None if not denominator else round(numerator / denominator, 4)


def _truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in _ADOPT_TRUE


def extraction_metrics(gold_ids: Iterable, predicted_ids: Iterable) -> dict:
    """需求条目抽取:gold 与 predicted 条目 id 集合的召回率/精确率。"""
    gold = {str(item) for item in gold_ids or []}
    predicted = {str(item) for item in predicted_ids or []}
    hit = gold & predicted
    return {"gold": len(gold), "predicted": len(predicted), "hit": len(hit),
            "recall": _ratio(len(hit), len(gold)),
            "precision": _ratio(len(hit), len(predicted))}


def adoption_rate(decisions: Iterable) -> dict:
    """人工采纳率:decisions 为 bool 或 adopted/accepted/采纳 等文本。"""
    rows = list(decisions or [])
    adopted = sum(1 for item in rows if _truthy_flag(item))
    return {"total": len(rows), "adopted": adopted, "rate": _ratio(adopted, len(rows))}


def oracle_candidate_metrics(candidates: Iterable[dict]) -> dict:
    """Oracle 候选:可编译率 / 人工采纳率 / 幻觉率(source_quote 不匹配)。"""
    rows = [item for item in candidates or [] if isinstance(item, dict)]
    total = len(rows)
    compiled = sum(1 for item in rows if item.get("compiled"))
    adopted = sum(1 for item in rows if item.get("adopted"))
    hallucinated = sum(1 for item in rows if item.get("hallucinated"))
    return {"total": total, "compiled": compiled, "adopted": adopted,
            "hallucinated": hallucinated,
            "compile_rate": _ratio(compiled, total),
            "adoption_rate": _ratio(adopted, total),
            "hallucination_rate": _ratio(hallucinated, total)}


def question_validity(questions: Iterable) -> dict:
    """歧义疑问:有效疑问占比。"""
    rows = list(questions or [])
    valid = 0
    for item in rows:
        ok = bool(item.get("valid")) if isinstance(item, dict) else _truthy_flag(item)
        if ok:
            valid += 1
    return {"total": len(rows), "valid": valid, "valid_ratio": _ratio(valid, len(rows))}


def executable_rate(candidates: Iterable[dict]) -> dict:
    """边界/负向候选:可执行率。"""
    rows = [item for item in candidates or [] if isinstance(item, dict)]
    executable = sum(1 for item in rows if item.get("executable"))
    return {"total": len(rows), "executable": executable,
            "executable_rate": _ratio(executable, len(rows))}


def attribution_accuracy(pairs: Iterable[dict]) -> dict:
    """归因辅助:三分类准确率(expected vs predicted)。"""
    rows = [item for item in pairs or [] if isinstance(item, dict)]
    correct = sum(1 for item in rows
                  if str(item.get("expected") or "").strip().lower()
                  == str(item.get("predicted") or "").strip().lower())
    return {"total": len(rows), "correct": correct, "accuracy": _ratio(correct, len(rows))}


# ── 门禁判定(G6) ────────────────────────────────────────────────────

def evaluate(manifest: dict | None, observations: dict | None, *,
             require_all: bool = True) -> dict:
    """按清单门槛判定观测指标;返回逐项 gate 结论 + 总门禁 passed。

    observations 为扁平指标字典(键同 THRESHOLDS,如 extraction_recall: 0.92)。
    ``require_all=True`` 时缺失任一指标即不通过;False 时缺失项只列 missing 不阻断。
    """
    thresholds = dict((manifest or {}).get("thresholds") or THRESHOLDS)
    obs = observations if isinstance(observations, dict) else {}
    gates: dict[str, dict] = {}
    missing: list[str] = []
    failed: list[str] = []
    for name, threshold in thresholds.items():
        value = obs.get(name)
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            missing.append(name)
            gates[name] = {"value": None, "threshold": threshold, "passed": False,
                           "status": "missing"}
            continue
        numeric = float(value)
        passed = numeric <= float(threshold) if name in UPPER_BOUND_GATES \
            else numeric >= float(threshold)
        gates[name] = {"value": numeric, "threshold": float(threshold), "passed": passed,
                       "status": "pass" if passed else "fail"}
        if not passed:
            failed.append(name)
    passed_all = not failed and (not missing or not require_all)
    return {
        "version": str((manifest or {}).get("version") or ""),
        "manifest_hash": manifest_hash(manifest or {}),
        "require_all": bool(require_all),
        "gates": gates,
        "failed": failed,
        "missing": missing,
        "passed": passed_all,
    }


# ── 历史失败样本抽取 ─────────────────────────────────────────────────

_SAMPLE_REASON_LIMIT = 200


def _iter_summary_files(workspace: Path) -> list[Path]:
    if not workspace.exists():
        return []
    return sorted(workspace.rglob("summary.json"))


def _summary_rows(payload: dict) -> list[dict]:
    rows = payload.get("cases")
    if not isinstance(rows, list):
        rows = payload.get("results")
    return [row for row in rows or [] if isinstance(row, dict)]


def scan_failure_samples(workspace: str | Path, *, limit: int = MIN_FAILURE_SAMPLES) -> list[dict]:
    """从 workspace 历史运行 summary.json 确定性抽取失败样本(去重,按 run_id/case_id 排序)。

    只收 verdict 非 PASS 的行;按 (case_id, verdict, reason[:80]) 去重;
    expected_bucket 留空待人工标注(方案 §4.11 双人复核标注集)。
    """
    root = Path(workspace)
    candidates: dict[tuple[str, str, str], dict] = {}
    for summary_path in _iter_summary_files(root):
        try:
            payload = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            observe_swallowed("evalset.scan_failure_samples", exc)
            continue
        if not isinstance(payload, dict):
            continue
        run_id = str(payload.get("run_id") or summary_path.parent.name)
        for row in _summary_rows(payload):
            verdict = str(row.get("verdict") or row.get("status") or "").strip().upper()
            if not verdict or verdict in {"PASS", "PASSED"}:
                continue
            case_id = str(row.get("case_id") or "").strip()
            if not case_id:
                continue
            reason = str(row.get("reason") or "").strip()
            key = (case_id, verdict, reason[:80])
            if key in candidates:
                continue
            try:
                source = str(summary_path.relative_to(root)).replace("\\", "/")
            except ValueError:
                source = str(summary_path)
            candidates[key] = {
                "sample_id": f"{run_id}::{case_id}",
                "run_id": run_id,
                "case_id": case_id,
                "title": str(row.get("title") or "")[:120],
                "verdict": verdict,
                "reason": reason[:_SAMPLE_REASON_LIMIT],
                "source": source,
                "expected_bucket": "",
            }
    ordered = sorted(candidates.values(),
                     key=lambda item: (item["run_id"], item["case_id"], item["verdict"],
                                       item["reason"]))
    return ordered[:max(0, int(limit))]


def write_failure_samples(rows: Iterable[dict], output: str | Path) -> Path:
    """把失败样本写成 JSONL(UTF-8),返回写入路径。"""
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(dict(row), ensure_ascii=False) for row in rows or []]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path
