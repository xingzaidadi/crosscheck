"""Phase 3 三.1 B4 drift_detector:基线 DOM 快照 vs 当前快照 → 差异 / 受影响资产 / 修复候选草稿。

机制(零业务):
  * 元素配对:先按 ``identity``(标签 + 语义锚点)精确配对;剩下未配对的再按
    "同标签 + 结构/标签/主选择器/文本相似度"打分贪心配对 —— 于是"文本改了"仍被认成
    同一个元素的 ``text_changed``,而不是"删一个 + 加一个";
  * 变更类型:``selector_changed`` / ``text_changed`` / ``structure_moved`` /
    ``style_changed`` / ``removed`` / ``added`` / ``route_changed``;
  * 受影响资产:只认"资产声明的锚点真的失效了"—— 声明的选择器落在变更元素的旧候选里、
    声明的文本命中变更前后文案、声明的路径选择器对应的元素被移动/删除、路由变了等;
    无关资产不误报(召回优先,但不做无依据的连坐);
  * 修复候选一律 ``status="draft"``:自愈写回只出草稿,必须人工审批/复认证才激活;
  * ``drift_rate`` = 发生变更的基线元素占比(新增元素不计入分母),给资产健康当"页面差异率";
  * ``severity``:none < minor < major < critical。

本模块只做纯逻辑比对,不认识任何业务词;页面事实全部来自传入的快照。
"""
from __future__ import annotations

import difflib
from typing import Any

from core import dom_snapshot as ds

SCHEMA_VERSION = 1

CHANGE_TYPES = ("selector_changed", "text_changed", "structure_moved", "style_changed",
                "removed", "added", "route_changed")

_SEVERITY_ORDER = {"none": 0, "minor": 1, "major": 2, "critical": 3}
_CHANGE_SEVERITY = {
    "route_changed": "critical",
    "removed": "major",
    "selector_changed": "major",
    "structure_moved": "major",
    "text_changed": "minor",
    "style_changed": "minor",
    "added": "minor",
}

_PAIR_THRESHOLD = 0.5


def _text_similarity(left: str, right: str) -> float:
    if not left and not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right).ratio()


def _pair_score(before: dict[str, Any], after: dict[str, Any]) -> float:
    if str(before.get("tag")) != str(after.get("tag")):
        return 0.0
    score = 0.0
    if before.get("path") and before.get("path") == after.get("path"):
        score += 0.5
    if before.get("label") and before.get("label") == after.get("label"):
        score += 0.4
    if (before.get("primary_selector") and
            before.get("primary_selector") == after.get("primary_selector")):
        score += 0.4
    if before.get("role") and before.get("role") == after.get("role"):
        score += 0.1
    score += 0.3 * _text_similarity(str(before.get("text") or ""), str(after.get("text") or ""))
    return round(score, 4)


def _pair_elements(baseline: list[dict[str, Any]],
                   current: list[dict[str, Any]]) -> tuple[list[tuple[dict, dict]],
                                                           list[dict], list[dict]]:
    """返回 (配对列表, 仅基线剩余, 仅当前剩余)。"""
    current_by_identity = {str(item.get("identity")): item for item in current}
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    left: list[dict[str, Any]] = []
    used: set[str] = set()
    for element in baseline:
        identity = str(element.get("identity"))
        match = current_by_identity.get(identity)
        if match is not None and identity not in used:
            used.add(identity)
            pairs.append((element, match))
        else:
            left.append(element)
    right = [item for item in current if str(item.get("identity")) not in used]

    scored: list[tuple[float, int, int]] = []
    for i, before in enumerate(left):
        for j, after in enumerate(right):
            score = _pair_score(before, after)
            if score >= _PAIR_THRESHOLD:
                scored.append((score, i, j))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    taken_left: set[int] = set()
    taken_right: set[int] = set()
    for _score, i, j in scored:
        if i in taken_left or j in taken_right:
            continue
        taken_left.add(i)
        taken_right.add(j)
        pairs.append((left[i], right[j]))
    remaining_left = [item for index, item in enumerate(left) if index not in taken_left]
    remaining_right = [item for index, item in enumerate(right) if index not in taken_right]
    return pairs, remaining_left, remaining_right


def _selectors(element: dict[str, Any]) -> set[str]:
    out = {str(item.get("selector")) for item in element.get("selectors") or []
           if isinstance(item, dict) and item.get("selector")}
    if element.get("primary_selector"):
        out.add(str(element["primary_selector"]))
    return out


def _path_selectors(element: dict[str, Any]) -> set[str]:
    return {str(item.get("selector")) for item in element.get("selectors") or []
            if isinstance(item, dict) and item.get("strategy") == "css-path"}


def _class_tokens(element: dict[str, Any]) -> set[str]:
    raw = str((element.get("attrs") or {}).get("class") or "")
    return {token for token in raw.split() if token}


def _asset_id(asset: dict[str, Any]) -> str:
    return str(asset.get("asset_id") or asset.get("id") or asset.get("name") or "")


def _asset_selectors(asset: dict[str, Any]) -> set[str]:
    raw = asset.get("selectors") or []
    if isinstance(raw, str):
        raw = [raw]
    return {str(item) for item in raw if str(item)}


def _asset_texts(asset: dict[str, Any]) -> set[str]:
    raw = asset.get("texts") or asset.get("known_texts") or []
    if isinstance(raw, str):
        raw = [raw]
    return {str(item) for item in raw if str(item)}


def _asset_routes(asset: dict[str, Any]) -> set[str]:
    raw = asset.get("routes") or []
    if isinstance(raw, str):
        raw = [raw]
    return {str(item) for item in raw if str(item)}


def _class_dependent(asset: dict[str, Any], tokens: set[str]) -> bool:
    if not tokens:
        return False
    for selector in _asset_selectors(asset):
        for token in tokens:
            if f".{token}" in selector:
                return True
    return False


def _change(kind: str, element: dict[str, Any], before: Any, after: Any,
            detail: str = "") -> dict[str, Any]:
    return {
        "type": kind,
        "element": str(element.get("identity") or ""),
        "tag": str(element.get("tag") or ""),
        "from": before,
        "to": after,
        "severity": _CHANGE_SEVERITY[kind],
        "detail": detail,
    }


def detect_drift(baseline: dict[str, Any], current: dict[str, Any], *,
                 assets: Any = None, system: str = "") -> dict[str, Any]:
    """基线快照 vs 当前快照 → 漂移报告(变更 / 受影响资产 / 修复候选草稿)。"""
    if not ds.is_snapshot(baseline):
        raise ValueError("baseline 不是 dom snapshot")
    if not ds.is_snapshot(current):
        raise ValueError("current 不是 dom snapshot")
    asset_list = [item for item in (assets or []) if isinstance(item, dict)]

    baseline_elements = [item for item in baseline.get("elements") or [] if isinstance(item, dict)]
    current_elements = [item for item in current.get("elements") or [] if isinstance(item, dict)]
    pairs, removed, added = _pair_elements(baseline_elements, current_elements)

    changes: list[dict[str, Any]] = []
    touched: set[str] = set()
    impacted: set[str] = set()
    candidates: list[dict[str, Any]] = []

    def impact(predicate) -> None:
        for asset in asset_list:
            if predicate(asset):
                asset_key = _asset_id(asset)
                if asset_key:
                    impacted.add(asset_key)

    baseline_route = str(baseline.get("route") or "")
    current_route = str(current.get("route") or "")
    route_changed = baseline_route != current_route
    if route_changed:
        changes.append({
            "type": "route_changed", "element": "", "tag": "",
            "from": baseline_route, "to": current_route,
            "severity": _CHANGE_SEVERITY["route_changed"],
            "detail": "页面路由变化,页面级绑定全部需要复核",
        })
        declaring = [asset for asset in asset_list if _asset_routes(asset)]
        if declaring:
            for asset in declaring:
                routes = _asset_routes(asset)
                if baseline_route in routes or current_route in routes:
                    asset_key = _asset_id(asset)
                    if asset_key:
                        impacted.add(asset_key)
        else:
            for asset in asset_list:
                asset_key = _asset_id(asset)
                if asset_key:
                    impacted.add(asset_key)

    for before, after in pairs:
        identity = str(before.get("identity") or "")
        old_selectors = _selectors(before)
        new_selectors = _selectors(after)
        if before.get("primary_selector") != after.get("primary_selector"):
            touched.add(identity)
            changes.append(_change("selector_changed", before,
                                   str(before.get("primary_selector") or ""),
                                   str(after.get("primary_selector") or ""),
                                   "主选择器变化,旧选择器可能失效"))
            confidence = 0.0
            for item in after.get("selectors") or []:
                if isinstance(item, dict) and item.get("selector") == after.get("primary_selector"):
                    confidence = float(item.get("confidence") or 0.0)
                    break
            for asset in asset_list:
                if _asset_selectors(asset) & old_selectors:
                    asset_key = _asset_id(asset)
                    if not asset_key:
                        continue
                    impacted.add(asset_key)
                    candidates.append({
                        "asset": asset_key,
                        "change": "selector_replace",
                        "from": str(before.get("primary_selector") or ""),
                        "to": str(after.get("primary_selector") or ""),
                        "confidence": round(confidence, 4),
                        "status": "draft",
                    })
        elif old_selectors - new_selectors:
            touched.add(identity)
            lost = sorted(old_selectors - new_selectors)
            changes.append(_change("selector_changed", before, lost[0],
                                   str(after.get("primary_selector") or ""),
                                   "备用选择器候选失效"))
            impact(lambda asset, lost=lost: bool(_asset_selectors(asset) & set(lost)))

        if str(before.get("text") or "") != str(after.get("text") or ""):
            touched.add(identity)
            old_text = str(before.get("text") or "")
            new_text = str(after.get("text") or "")
            changes.append(_change("text_changed", before, old_text, new_text,
                                   "可见文案变化,文案类断言需要复核"))
            for asset in asset_list:
                texts = _asset_texts(asset)
                if old_text in texts or new_text in texts:
                    asset_key = _asset_id(asset)
                    if not asset_key:
                        continue
                    impacted.add(asset_key)
                    candidates.append({
                        "asset": asset_key,
                        "change": "text_replace",
                        "from": old_text,
                        "to": new_text,
                        "confidence": 0.6,
                        "status": "draft",
                    })

        if str(before.get("path") or "") != str(after.get("path") or ""):
            touched.add(identity)
            changes.append(_change("structure_moved", before,
                                   str(before.get("path") or ""),
                                   str(after.get("path") or ""),
                                   "元素结构位置变化,路径类选择器失效"))
            stale_paths = _path_selectors(before)
            impact(lambda asset, stale=stale_paths: bool(_asset_selectors(asset) & stale))

        old_classes = _class_tokens(before)
        new_classes = _class_tokens(after)
        if old_classes != new_classes:
            touched.add(identity)
            changes.append(_change("style_changed", before,
                                   " ".join(sorted(old_classes)),
                                   " ".join(sorted(new_classes)),
                                   "样式类名变化,依赖 class 的选择器可能失效"))
            tokens = old_classes | new_classes
            impact(lambda asset, tokens=tokens: _class_dependent(asset, tokens))

    for element in removed:
        identity = str(element.get("identity") or "")
        touched.add(identity)
        changes.append(_change("removed", element, str(element.get("primary_selector") or ""), "",
                               "元素消失"))
        old_selectors = _selectors(element)
        texts = {str(element.get("text") or ""), str(element.get("label") or "")} - {""}
        impact(lambda asset, selectors=old_selectors, texts=texts:
               bool(_asset_selectors(asset) & selectors) or bool(_asset_texts(asset) & texts))

    for element in added:
        changes.append(_change("added", element, "", str(element.get("primary_selector") or ""),
                               "新增元素"))

    severity = "none"
    for change in changes:
        if _SEVERITY_ORDER[change["severity"]] > _SEVERITY_ORDER[severity]:
            severity = change["severity"]

    baseline_count = len(baseline_elements)
    drift_rate = round(len(touched) / baseline_count, 4) if baseline_count else 0.0

    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for candidate in candidates:
        key = (str(candidate["asset"]), str(candidate["change"]),
               str(candidate["from"]), str(candidate["to"]))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)

    return {
        "schema_version": SCHEMA_VERSION,
        "system": str(system or ""),
        "page": str(current.get("page") or baseline.get("page") or ""),
        "route": current_route or baseline_route,
        "baseline_id": str(baseline.get("fingerprint") or ""),
        "current_id": str(current.get("fingerprint") or ""),
        "baseline_elements": baseline_count,
        "current_elements": len(current_elements),
        "changes": changes,
        "impacted_assets": sorted(impacted),
        "severity": severity,
        "drift_rate": drift_rate,
        "repair_candidates": deduped,
    }


def render_report(report: dict[str, Any]) -> str:
    """把漂移报告渲染成人能读的文本(给评审/PR 描述用)。"""
    if not isinstance(report, dict):
        raise ValueError("report 必须是漂移报告对象")
    lines = [
        f"漂移报告 page={report.get('page', '')} route={report.get('route', '')}",
        f"基线 {report.get('baseline_id', '')} → 当前 {report.get('current_id', '')}",
        f"严重度 {report.get('severity', 'none')} | 页面差异率 "
        f"{float(report.get('drift_rate') or 0.0):.1%}",
    ]
    changes = report.get("changes") or []
    lines.append(f"变更 ({len(changes)}):")
    for change in changes:
        lines.append(
            f"  - [{change.get('type')}] {change.get('element', '')}: "
            f"{change.get('from', '')} → {change.get('to', '')}"
            + (f" ({change['detail']})" if change.get("detail") else "")
        )
    impacted = report.get("impacted_assets") or []
    lines.append(f"受影响资产 ({len(impacted)}): {', '.join(impacted) if impacted else '无'}")
    candidates = report.get("repair_candidates") or []
    lines.append(f"修复候选 ({len(candidates)},全部 draft 待审批):")
    for candidate in candidates:
        lines.append(
            f"  - {candidate.get('asset')} {candidate.get('change')} "
            f"{candidate.get('from')} → {candidate.get('to')} "
            f"(confidence {float(candidate.get('confidence') or 0.0):.2f}, "
            f"status {candidate.get('status')})"
        )
    return "\n".join(lines) + "\n"
