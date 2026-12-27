"""
失败自动归因(optimization 4):失败用例自动分三桶,减少人判"是 bug 还是我配错"。
  environment  环境/登录/连接/依赖问题 —— 不是功能缺陷,重试或修环境
  modeling     用例/规格配错 —— 断言字段对不上、缺 request/映射、SQL 写错、未人审
  bug_candidate 行为与预期偏差 —— 落库字段不符/计算不变量不符/该拒没拒/状态不对(疑似真缺陷)
纯规则(看 verdict + details 文本),不碰外部;报告按桶聚合,真 bug 候选一眼挑出。
"""
from __future__ import annotations

import json
from pathlib import Path

from core.failure_class import DEFAULT_REVIEW_THRESHOLD, FailureClass, build_attribution
from core.interfaces import Verdict

_ENV = ("执行异常", "请求异常", "未配可用", "未配写库", "登录", "CAS", "连接", "超时", "ENV", "审批失败", "data_prep 失败")
_MODEL = ("未建模", "缺 request", "缺映射", "缺抓包", "响应字段缺失", "查询失败", "未取到 businessKey",
          "未人审", "缺状态配方", "缺 write", "字段未找到")
_BUG = ("字段不一致", "计算不变量不符", "预期被拒,但响应成功", "行数: 预期", "字段 ", "不一致",
        "事件断言", "只读", "页面值", "幂等失效", "副作用:", "版本冲突")


def classify(verdict, details: list[str]) -> dict:
    """返回 {bucket, reason}。bucket ∈ pass|environment|modeling|bug_candidate|unknown。"""
    if verdict is Verdict.PASS:
        return {"bucket": "pass", "reason": ""}
    if verdict is Verdict.PARTIAL:
        return {"bucket": "partial", "reason": "必需断言或测试层只完成了一部分"}
    if verdict is Verdict.BLOCKED:
        return {"bucket": "blocked", "reason": (details[0] if details else "")[:60]}
    if verdict is Verdict.INVALID_SPEC:
        return {"bucket": "modeling", "reason": "规格无效或审批/来源漂移"}
    if verdict is Verdict.SKIP:
        return {"bucket": "skipped", "reason": (details[0] if details else "")[:60]}
    text = " ".join(details or [])
    if verdict is Verdict.ENV_ERROR or any(k in text for k in _ENV):
        return {"bucket": "environment", "reason": "疑似环境/登录/连接/依赖问题,非功能缺陷"}
    if any(k in text for k in _MODEL):
        return {"bucket": "modeling", "reason": "疑似用例/规格配置问题(断言或字段对不上)"}
    if any(k in text for k in _BUG):
        return {"bucket": "bug_candidate", "reason": "行为与预期偏差,疑似缺陷,建议开发确认"}
    return {"bucket": "unknown", "reason": "未能自动归类,需人工看"}


def summarize(results) -> dict:
    """一批结果按桶计数 + 列出 bug 候选的 case_id。"""
    from collections import Counter
    buckets = Counter()
    bug_ids = []
    for r in results:
        c = classify(r.verdict, r.details)
        buckets[c["bucket"]] += 1
        if c["bucket"] == "bug_candidate":
            bug_ids.append(r.case_id)
    return {"buckets": dict(buckets), "bug_candidates": bug_ids}


# ── B5 三分类归因 + 人工复核队列 ─────────────────────────────────────
THREE_BUCKETS = ("product_bug", "environment", "locator_or_modeling")

_LEGACY_TO_THREE = {
    "bug_candidate": "product_bug",
    "environment": "environment",
    "modeling": "locator_or_modeling",
    "unknown": "locator_or_modeling",
    "blocked": "environment",
    "partial": "locator_or_modeling",
    "skipped": "environment",
}
_LEGACY_TO_FAILURE_CLASS = {
    "bug_candidate": FailureClass.TARGET_FAIL,
    "environment": FailureClass.ENV_ERROR,
    "modeling": FailureClass.SPEC_ERROR,
    "unknown": FailureClass.UNKNOWN,
    "blocked": FailureClass.PREREQUISITE_FAILED,
    "partial": FailureClass.UNKNOWN,
    "skipped": FailureClass.UNKNOWN,
}
_REVIEW_DECISIONS = {"confirmed", "reclassified", "dismissed"}


def to_three_bucket(bucket: str) -> str:
    """旧归因桶 → B5 三分类桶(product_bug / environment / locator_or_modeling)。"""
    return _LEGACY_TO_THREE.get(str(bucket or "").strip().lower(), "locator_or_modeling")


def attribute(verdict, details: list[str] | None = None, *, evidence=None,
              fault_layer=None, threshold: float = DEFAULT_REVIEW_THRESHOLD) -> dict:
    """旧 classify + B5 置信度归因:三分类桶 + 置信度 + 证据 + 是否需人工复核。"""
    legacy = classify(verdict, list(details or []))
    if legacy["bucket"] == "pass":
        return {"bucket": "pass", "confidence": 1.0, "verdict_confidence": 1.0,
                "evidence": [], "review_required": False, "insufficient_evidence": False,
                "threshold": float(threshold), "reason": ""}
    failure_class = _LEGACY_TO_FAILURE_CLASS.get(legacy["bucket"], FailureClass.UNKNOWN)
    text = " ".join(str(item) for item in (details or []) if item)
    return build_attribution(failure_class, evidence=evidence, fault_layer=fault_layer,
                             text=text, confidence_threshold=threshold)


def build_review_queue(reports, *, threshold: float | None = None) -> list[dict]:
    """从 FailureReport 列表里挑出需人工复核的项(低置信度 / 证据不足 / 未归类)。

    ``threshold`` 缺省为 0.7;低于阈值、证据不足或归因已标 ``review_required`` 的项入队。
    """
    items: list[dict] = []
    limit = DEFAULT_REVIEW_THRESHOLD if threshold is None else float(threshold)
    for report in reports or []:
        if not isinstance(report, dict):
            continue
        attribution = report.get("attribution") \
            if isinstance(report.get("attribution"), dict) else {}
        if not attribution:
            continue
        confidence = attribution.get("confidence")
        insufficient = bool(attribution.get("insufficient_evidence"))
        low = confidence is None or float(confidence) < limit
        review = low or insufficient or bool(attribution.get("review_required"))
        if not review:
            continue
        items.append({
            "run_id": str(report.get("run_id") or ""),
            "case_id": str(report.get("case_id") or ""),
            "failure_class": str(report.get("failure_class") or ""),
            "bucket": str(attribution.get("bucket") or ""),
            "confidence": confidence,
            "evidence": list(attribution.get("evidence") or []),
            "insufficient_evidence": insufficient,
            "reason": str(attribution.get("reason") or report.get("actual") or ""),
            "status": "pending",
        })
    return items


def merge_review_queue(existing, new_items) -> list[dict]:
    """按 (run_id, case_id) 去重合并;已有人工裁决的项不被自动字段覆盖。"""
    merged = [dict(item) for item in existing or [] if isinstance(item, dict)]
    index = {(str(item.get("run_id") or ""), str(item.get("case_id") or "")): item
             for item in merged}
    for item in new_items or []:
        if not isinstance(item, dict):
            continue
        key = (str(item.get("run_id") or ""), str(item.get("case_id") or ""))
        current = index.get(key)
        if current is None:
            entry = dict(item)
            merged.append(entry)
            index[key] = entry
        elif str(current.get("status") or "pending") == "pending":
            current.update(item)
    return merged


def resolve_review(queue, case_id: str, *, decision: str, bucket: str | None = None,
                   reviewer: str = "", note: str = "", run_id: str | None = None) -> list[dict]:
    """人工裁决一条复核项:decision ∈ confirmed / reclassified / dismissed。"""
    if decision not in _REVIEW_DECISIONS:
        raise ValueError(f"decision 必须是 {sorted(_REVIEW_DECISIONS)} 之一: {decision!r}")
    if bucket is not None and bucket not in THREE_BUCKETS:
        raise ValueError(f"bucket 必须是 {THREE_BUCKETS} 之一: {bucket!r}")
    out = [dict(item) for item in queue or [] if isinstance(item, dict)]
    for item in out:
        if str(item.get("case_id") or "") != str(case_id):
            continue
        if run_id and str(item.get("run_id") or "") != str(run_id):
            continue
        item["status"] = "resolved"
        item["decision"] = decision
        if bucket is not None:
            item["bucket"] = bucket
        item["reviewer"] = str(reviewer or "")
        item["note"] = str(note or "")
        return out
    raise KeyError(f"复核队列中没有用例 {case_id}")


def load_queue(path) -> list[dict]:
    """读取复核队列 JSON;文件不存在或损坏时返回空队列。"""
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("items") or []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def write_queue(path, items) -> Path:
    """把复核队列写成 UTF-8 JSON 文件,返回写入路径。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = [dict(item) for item in items or [] if isinstance(item, dict)]
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p
