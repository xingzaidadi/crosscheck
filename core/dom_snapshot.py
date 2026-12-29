"""Phase 3 三.1 B4 dom_snapshot:页面可见元素树快照 + 多策略选择器候选 + 按版本存基线。

机制(零业务):
  * ``build_dom_snapshot(elements, page=, url=, version=)``:把一次页面观察得到的元素事实
    (tag / attrs / text / path / rect / role / label / visible)规整成稳定快照 —— 只保留
    可见元素,每个元素生成**多策略选择器候选**(带置信度,按稳定度排序):
    ``data-testid > id > name > aria > role > label > text > css-path``;
  * ``identity``:元素的稳定身份键(标签 + 语义锚点),漂移检测靠它把"同一个元素"
    的前后两次观察配对,而不是把改版看成"删一个 + 加一个";
  * ``fingerprint``:内容寻址指纹,同一份观察两次构建结果完全一致;
  * ``save_baseline`` / ``load_baseline`` / ``latest_baseline``:按 ``<page>/<fingerprint>.json``
    存基线,同内容幂等,便于按版本对比;
  * ``capture_dom_snapshot(page, ...)``:在真实 Playwright 页面上采集元素事实后构建快照
    (只读:不点击、不填表)。

``label=`` 前缀的选择器是框架级策略名,执行端由 ``core.ui_heal`` 的标签策略解析;
其余候选都是可直接交给 ``page.locator()`` 的选择器。本模块不认识任何业务词。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from core.page_state_model import route_of

SCHEMA_VERSION = 1

TESTID_ATTRS = ("data-testid", "data-test", "data-cy", "data-qa", "data-e2e")

# 策略稳定度 → 置信度(由高到低)
STRATEGY_CONFIDENCE: dict[str, float] = {
    "data-testid": 0.98,
    "id": 0.95,
    "name": 0.90,
    "aria": 0.85,
    "role": 0.80,
    "label": 0.75,
    "text": 0.60,
    "css-path": 0.40,
}
STRATEGY_ORDER = tuple(STRATEGY_CONFIDENCE)

# 采集脚本:只读遍历可见元素,输出结构化事实(不取 cookie / 不做任何写操作)
_CAPTURE_JS = r"""
() => {
  const visible = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const cssPath = (e) => {
    const parts = [];
    let node = e;
    while (node && node.nodeType === 1 && parts.length < 12) {
      let part = node.tagName.toLowerCase();
      const parent = node.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter((c) => c.tagName === node.tagName);
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(node) + 1) + ')';
      }
      if (node.classList && node.classList.length) {
        part += '.' + Array.from(node.classList).slice(0, 2).join('.');
      }
      parts.unshift(part);
      node = node.parentElement;
    }
    return parts.join('>');
  };
  const labelFor = (e) => {
    const id = e.getAttribute('id');
    let explicit = null;
    if (id) {
      try { explicit = document.querySelector('label[for="' + CSS.escape(id) + '"]'); } catch (err) { explicit = null; }
    }
    const wrapped = e.closest ? e.closest('label') : null;
    return ((explicit && explicit.innerText) || (wrapped && wrapped.innerText) || '').trim();
  };
  const nodes = Array.from(document.querySelectorAll(
    'button,a,input,textarea,select,label,[role],h1,h2,h3,span,div,td,th,li'));
  const out = [];
  for (const node of nodes) {
    if (!visible(node)) continue;
    const rect = node.getBoundingClientRect();
    const attrs = {};
    for (const name of node.getAttributeNames()) {
      if (name === 'value' || name === 'type' || name === 'class' || name === 'style'
          || name.startsWith('data-') || name === 'id' || name === 'name'
          || name === 'aria-label' || name === 'role' || name === 'placeholder'
          || name === 'title') {
        attrs[name] = node.getAttribute(name) || '';
      }
    }
    out.push({
      tag: node.tagName.toLowerCase(),
      attrs,
      text: (node.innerText || node.textContent || '').trim().slice(0, 120),
      path: cssPath(node),
      rect: {x: Math.round(rect.x), y: Math.round(rect.y),
             width: Math.round(rect.width), height: Math.round(rect.height)},
      role: node.getAttribute('role') || '',
      label: labelFor(node),
      visible: true,
    });
  }
  return out;
}
"""


def _quote(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _attrs(element: dict[str, Any]) -> dict[str, str]:
    raw = element.get("attrs") or {}
    if not isinstance(raw, dict):
        return {}
    return {str(key): _clean(value) for key, value in raw.items() if _clean(value)}


def _rect(element: dict[str, Any]) -> dict[str, int]:
    raw = element.get("rect") or {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key in ("x", "y", "width", "height"):
        try:
            out[key] = int(round(float(raw.get(key, 0) or 0)))
        except (TypeError, ValueError):
            out[key] = 0
    return out


def selector_candidates(element: dict[str, Any]) -> list[dict[str, Any]]:
    """一个元素的多策略选择器候选,按置信度从高到低;同选择器只留最稳的一条。"""
    attrs = _attrs(element)
    tag = _clean(element.get("tag")).lower()
    text = _clean(element.get("text"))
    label = _clean(element.get("label"))
    role = _clean(element.get("role")) or attrs.get("role", "")
    path = _clean(element.get("path"))

    raw: list[tuple[str, str]] = []
    for attribute in TESTID_ATTRS:
        if attrs.get(attribute):
            raw.append(("data-testid", f'[{attribute}="{_quote(attrs[attribute])}"]'))
            break
    if attrs.get("id"):
        raw.append(("id", f'#{attrs["id"]}'))
    if attrs.get("name"):
        raw.append(("name", f'[name="{_quote(attrs["name"])}"]'))
    aria = attrs.get("aria-label") or attrs.get("title")
    if aria:
        raw.append(("aria", f'[aria-label="{_quote(aria)}"]'))
    if role:
        prefix = tag or "*"
        raw.append(("role", f'{prefix}[role="{_quote(role)}"]'))
    if label:
        raw.append(("label", f"label={label}"))
    if text:
        raw.append(("text", f"text={text}"))
    if path:
        raw.append(("css-path", path))

    best: dict[str, tuple[str, str]] = {}
    for strategy, selector in raw:
        current = best.get(selector)
        if current is None or STRATEGY_CONFIDENCE[strategy] > STRATEGY_CONFIDENCE[current[0]]:
            best[selector] = (strategy, selector)
    candidates = [
        {"strategy": strategy, "selector": selector,
         "confidence": STRATEGY_CONFIDENCE[strategy]}
        for strategy, selector in best.values()
    ]
    candidates.sort(key=lambda item: (-item["confidence"], STRATEGY_ORDER.index(item["strategy"])))
    return candidates


def element_identity(element: dict[str, Any]) -> str:
    """稳定身份键:标签 + 语义锚点(label 优先,其次可见文本,再次结构路径)。"""
    tag = _clean(element.get("tag")).lower() or "unknown"
    label = _clean(element.get("label"))
    text = _clean(element.get("text"))
    path = _clean(element.get("path"))
    if label:
        return f"{tag}:label:{label}"
    if text:
        return f"{tag}:text:{text}"
    return f"{tag}:path:{path}"


def _normalize_element(element: dict[str, Any]) -> dict[str, Any]:
    candidates = selector_candidates(element)
    return {
        "identity": element_identity(element),
        "tag": _clean(element.get("tag")).lower(),
        "attrs": _attrs(element),
        "text": _clean(element.get("text")),
        "path": _clean(element.get("path")),
        "rect": _rect(element),
        "role": _clean(element.get("role")) or _attrs(element).get("role", ""),
        "label": _clean(element.get("label")),
        "selectors": candidates,
        "primary_selector": candidates[0]["selector"] if candidates else "",
    }


def _fingerprint(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_dom_snapshot(elements: Any, *, page: str = "", url: Any = "",
                       version: str = "", source: str = "") -> dict[str, Any]:
    """元素事实 → 稳定 DOM 快照(只保留可见元素;确定性,可内容寻址)。"""
    if elements is None:
        elements = []
    if not isinstance(elements, (list, tuple)):
        raise ValueError("elements 必须是元素事实列表")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in elements:
        if not isinstance(item, dict):
            raise ValueError("每个元素事实必须是对象")
        if item.get("visible") is False:
            continue
        element = _normalize_element(item)
        identity = element["identity"]
        if identity in seen:
            continue
        seen.add(identity)
        normalized.append(element)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "page": str(page or ""),
        "url": str(url or ""),
        "route": route_of(url),
        "version": str(version or ""),
        "source": str(source or ""),
        "element_count": len(normalized),
        "elements": normalized,
    }
    payload["fingerprint"] = _fingerprint(payload)
    return payload


def element_index(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """identity → 元素,便于漂移检测与资产影响面查询。"""
    index: dict[str, dict[str, Any]] = {}
    for element in (snapshot or {}).get("elements") or []:
        if isinstance(element, dict) and element.get("identity"):
            index[str(element["identity"])] = element
    return index


def is_snapshot(value: Any) -> bool:
    """是不是一份可用的 DOM 快照(结构齐全才算,半截数据一律拒绝)。"""
    return (isinstance(value, dict) and isinstance(value.get("elements"), list)
            and "schema_version" in value and "fingerprint" in value)


def _safe_page(page: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(page or "page")).strip("_") or "page"


def save_baseline(root: str | Path, snapshot: dict[str, Any]) -> Path:
    """按 ``<root>/<page>/<fingerprint>.json`` 存基线;同内容幂等(覆盖同指纹文件)。"""
    if not is_snapshot(snapshot):
        raise ValueError("只能保存 dom snapshot")
    directory = Path(root) / _safe_page(str(snapshot.get("page") or ""))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{snapshot['fingerprint']}.json"
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def load_baseline(path: str | Path) -> dict[str, Any]:
    """读回基线;文件损坏或不是快照 → ValueError(绝不静默返回半截数据)。"""
    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"基线不可读: {target}") from exc
    if not is_snapshot(payload):
        raise ValueError(f"不是 dom snapshot: {target}")
    return payload


def list_baselines(root: str | Path, *, page: str = "") -> list[Path]:
    base = Path(root)
    if page:
        base = base / _safe_page(page)
    return sorted(base.glob("*/*.json") if not page else base.glob("*.json"))


def latest_baseline(root: str | Path, *, page: str = "") -> dict[str, Any] | None:
    """最近一次保存的基线(按 mtime,同名按文件名兜底);没有则 None。"""
    candidates = list_baselines(root, page=page)
    existing = [path for path in candidates if path.is_file()]
    if not existing:
        return None
    existing.sort(key=lambda path: (path.stat().st_mtime, path.name))
    return load_baseline(existing[-1])


def capture_elements(page: Any) -> list[dict[str, Any]]:
    """在真实页面上只读采集可见元素事实。"""
    collected = page.evaluate(_CAPTURE_JS)
    if not isinstance(collected, list):
        raise ValueError("页面采集结果不是列表")
    return [item for item in collected if isinstance(item, dict)]


def capture_dom_snapshot(page: Any, *, page_name: str = "", url: Any = "",
                         version: str = "", source: str = "browser") -> dict[str, Any]:
    """真实页面 → DOM 快照(只读采集,不做任何交互)。"""
    target_url = url or getattr(page, "url", "")
    return build_dom_snapshot(capture_elements(page), page=page_name,
                              url=target_url, version=version, source=source)
