"""从现有资产自动生成 PageProfile 草稿(零业务、只读、确定性)。

输入:
  * 前端源码 ``sources`` → ``core.source_bindings.extract_bindings`` 抽出控件标签与选择器;
  * ``ui_application_model`` → pages(page_id/route/entry) 转成路由。

输出:可直接被 ``core.casegen.PageProfile`` 读取的 page profile 字典,但带
``draft: true`` 与 ``draft_notes``:列名/页签/夹具等无法从源码推断的事实仍需人工
补齐,生成器不会把草稿里的猜测当既成事实。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core.source_bindings import extract_bindings


def _route_of(page: dict[str, Any]) -> str:
    route = str(page.get("route") or "").strip()
    if route:
        return route
    entry = str(page.get("entry") or "").strip()
    parsed = urlparse(entry)
    return parsed.path or "/"


def draft_page_profile(*, site: str, base_url: str,
                       sources: list[str] | None = None,
                       application_model: dict[str, Any] | None = None) -> dict[str, Any]:
    """由源码绑定 + 应用模型生成 PageProfile 草稿(只描述观察到的事实)。"""
    extracted = extract_bindings(list(sources or []))
    bindings = extracted.get("bindings") or []
    controls: list[str] = []
    row_actions: list[str] = []
    known_texts: list[str] = []
    selector_hints: dict[str, str] = {}
    for binding in bindings:
        kind = str(binding.get("kind") or "")
        labels = [str(label) for label in binding.get("labels") or [] if str(label).strip()]
        for label in labels:
            if label not in known_texts:
                known_texts.append(label)
            if label not in selector_hints:
                selector_hints[label] = str(binding.get("selector") or "")
        if kind not in {"button", "link"}:
            continue
        for label in labels:
            bucket = row_actions if binding.get("scope") == "row" else controls
            if label not in bucket:
                bucket.append(label)

    model = application_model or {}
    pages = model.get("pages") or {}
    routes: list[dict[str, Any]] = []
    first_route = "/"
    for page_id, page in pages.items():
        if not isinstance(page, dict):
            continue
        route = _route_of(page)
        if not routes:
            first_route = route
        entry: dict[str, Any] = {
            "module_regex": str(page.get("module_regex") or page_id),
            "page": str(page.get("page_id") or page_id),
            "url": route,
        }
        if page.get("requires"):
            entry["requires"] = list(page.get("requires") or [])
        routes.append(entry)
    routes.append({"module_regex": ".", "page": "list", "url": first_route})

    return {
        "site": site,
        "base_url": str(base_url or "").rstrip("/"),
        "draft": True,
        "draft_notes": [
            "routes/controls/row_actions/known_texts 来自源码绑定与应用模型",
            "columns/tabs/fixtures/data_hooks/data_keywords 需人工补齐后再生成用例",
        ],
        "routes": routes,
        "tabs": list(model.get("tabs") or []),
        "columns": list(model.get("columns") or []),
        "known_texts": known_texts,
        "controls": {"common": controls},
        "row_actions": row_actions,
        "data_hooks": list(model.get("data_hooks") or []),
        "selector_hints": selector_hints,
        "source_bindings": {
            "files_scanned": int(extracted.get("files_scanned") or 0),
            "bindings": len(bindings),
            "unresolved_labels": len(extracted.get("unresolved_labels") or []),
            "warnings": len(extracted.get("warnings") or []),
        },
    }


def write_draft(draft: dict[str, Any], path: str | Path) -> Path:
    """把草稿写成 YAML(调用方负责目录)。"""
    import yaml
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(draft, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return target
