"""源码级 UI 绑定抽取:从前端源码里抽出稳定的控件定位,自动注入编译后的步骤。

抽取优先级(稳定度由高到低):
  1 data-testid / data-test / data-cy / data-qa / data-e2e
  2 id / name
  3 aria-label / placeholder / title
按钮/链接额外用可见文本做标签,与步骤里的 target(中文控件名)对齐。

动态值(``{{ }}``、``${ }``、``:attr="expr"``)一律跳过 —— 抽出来也是错锚点。
产物只描述"标签 → 选择器",不含任何凭据;找不到时步骤保持原样,不猜测。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

FRONTEND_SUFFIXES = {".html", ".htm", ".vue", ".jsx", ".tsx", ".js", ".ts", ".wxml"}
TESTID_ATTRS = ("data-testid", "data-test", "data-cy", "data-qa", "data-e2e")
IGNORED_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", "target", "__pycache__"}

_TAG_RE = re.compile(r"<([a-zA-Z][\w:-]*)((?:[^<>\"']|\"[^\"]*\"|'[^']*')*?)\s*/?>", re.S)
_ATTR_RE = re.compile(r"([^\s=/>]+)(?:\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+)))?")
_TEXT_TAG_RE = re.compile(r"<(button|a)\b([^<>]*?)>([^<]{1,40})</\1>", re.I | re.S)
_DYNAMIC = ("{{", "}}", "${", "{%", "<%", "{:")
_ID_OK = re.compile(r"^[A-Za-z][\w-]*$")

# 步骤动作 → 可接受的控件类别(注入只在这些组合内发生)。
_STEP_KINDS = {
    "fill": {"input"}, "filter": {"input"}, "date": {"input"},
    "select": {"select"}, "search_select": {"select"},
    "check": {"checkbox"}, "uncheck": {"checkbox"},
    "click": {"button", "link", "element"},
    "hover": {"button", "link", "element", "input", "select"},
    "upload": {"input"},
}
_ACTION_KINDS = {
    "text": {"input"}, "date": {"input"},
    "select": {"select"}, "search_select": {"select"},
    "check": {"checkbox"}, "uncheck": {"checkbox"},
    "hover": {"button", "link", "element", "input", "select"},
}


def _static(value: str) -> bool:
    text = str(value or "").strip()
    return bool(text) and not any(token in text for token in _DYNAMIC)


def _selector(attr: str, value: str) -> str:
    if attr == "id" and _ID_OK.match(value):
        return f"#{value}"
    escaped = value.replace('"', '\\"')
    return f'[{attr}="{escaped}"]'


def _kind_of(tag: str, attrs: dict[str, str]) -> str:
    tag = tag.lower()
    if tag == "select":
        return "select"
    if tag == "button" or attrs.get("role") == "button":
        return "button"
    if tag == "a":
        return "link"
    if tag in {"input", "textarea"}:
        input_type = attrs.get("type", "text").lower()
        return "checkbox" if input_type in {"checkbox", "radio"} else "input"
    return "element"


def _bindings_for_tag(tag: str, attrs: dict[str, str]) -> list[dict[str, Any]]:
    """一个标签可能给出多条候选(data-testid 优先,id/name/aria/placeholder 兜底)。"""
    kind = _kind_of(tag, attrs)
    labels = [attrs[key] for key in ("aria-label", "placeholder", "title")
              if _static(attrs.get(key, ""))]
    for attr in TESTID_ATTRS:
        value = attrs.get(attr, "")
        if _static(value):
            return [{"selector": _selector(attr, value), "labels": labels, "kind": kind,
                     "confidence": 0.95, "attr": attr}]
    if kind == "element" and not labels:
        return []
    out: list[dict[str, Any]] = []
    for attr, confidence in (("id", 0.85), ("name", 0.75)):
        value = attrs.get(attr, "")
        if _static(value):
            out.append({"selector": _selector(attr, value), "labels": labels, "kind": kind,
                        "confidence": confidence, "attr": attr})
    if not out and labels:
        attr = "aria-label" if _static(attrs.get("aria-label", "")) else "placeholder"
        out.append({"selector": _selector(attr, labels[0]), "labels": labels, "kind": kind,
                    "confidence": 0.7, "attr": attr})
    return out


def _parse_attrs(blob: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in _ATTR_RE.finditer(blob):
        name = match.group(1).strip()
        if not name or name.startswith((":", "v-bind:", "@", "v-on:", "v-", "#")):
            continue   # 绑定属性:值不是字面量
        value = match.group(2) or match.group(3) or match.group(4) or ""
        attrs[name.lower()] = value
    return attrs


def _frontend_files(value: str | Path | None) -> list[Path]:
    if not value:
        return []
    root = Path(value).resolve()
    if root.is_file():
        return [root] if root.suffix.lower() in FRONTEND_SUFFIXES else []
    if not root.is_dir():
        return []
    return [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in FRONTEND_SUFFIXES
            and not any(part in IGNORED_DIRS for part in p.parts)]


def extract_bindings(values: list[str | Path] | None) -> dict[str, Any]:
    """扫描前端源码,产出 {bindings, files_scanned, warnings}。只读、无网络。"""
    bindings: list[dict[str, Any]] = []
    seen: set[str] = set()
    warnings: list[dict[str, str]] = []
    files = 0
    for value in values or []:
        for path in _frontend_files(value):
            files += 1
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                warnings.append({"file": path.name, "error": str(exc)[:200]})
                continue
            text_labels: dict[str, list[str]] = {}
            for match in _TEXT_TAG_RE.finditer(text):
                tag, blob, label = match.group(1).lower(), match.group(2), match.group(3).strip()
                if not _static(label):
                    continue
                attrs = _parse_attrs(blob)
                for item in _bindings_for_tag(tag, attrs):
                    key = item["selector"]
                    if key not in text_labels:
                        text_labels[key] = []
                    if label not in text_labels[key]:
                        text_labels[key].append(label)
            for match in _TAG_RE.finditer(text):
                tag = match.group(1)
                if tag.lower() in {"button", "a"}:
                    continue   # 按钮/链接的文本标签已按 text_labels 合并
                for item in _bindings_for_tag(tag, _parse_attrs(match.group(2))):
                    if item["selector"] in seen:
                        continue
                    seen.add(item["selector"])
                    item["source_file"] = path.name
                    bindings.append(item)
            for match in _TEXT_TAG_RE.finditer(text):
                tag, blob = match.group(1).lower(), match.group(2)
                for item in _bindings_for_tag(tag, _parse_attrs(blob)):
                    if item["selector"] in seen:
                        continue
                    seen.add(item["selector"])
                    item["labels"] = list(dict.fromkeys(
                        item["labels"] + text_labels.get(item["selector"], [])))
                    item["source_file"] = path.name
                    bindings.append(item)
    return {"bindings": bindings, "files_scanned": files, "warnings": warnings}


def _match(bindings: list[dict], label: str, kinds: set[str]) -> dict | None:
    target = str(label or "").strip().lower()
    if not target:
        return None
    fallback = None
    for item in bindings or []:
        if str(item.get("kind") or "") not in kinds:
            continue
        for candidate in item.get("labels") or []:
            text = str(candidate or "").strip().lower()
            if not text:
                continue
            if text == target:
                return item
            if fallback is None and min(len(text), len(target)) >= 2 \
                    and (text in target or target in text):
                fallback = item
    return fallback


def apply_bindings_to_steps(steps: list[dict] | None, bindings: list[dict]) -> list[dict]:
    """给编译后步骤补 selector(仅当原步骤没有 selector 且控件类别匹配)。"""
    out: list[dict] = []
    for step in steps or []:
        if not isinstance(step, dict):
            out.append(step)
            continue
        item = dict(step)
        kinds = _STEP_KINDS.get(str(item.get("action") or ""))
        if kinds and not item.get("selector"):
            binding = _match(bindings, str(item.get("target") or item.get("label") or ""), kinds)
            if binding and float(binding.get("confidence") or 0) >= 0.6:
                item["selector"] = binding["selector"]
                item["selector_source"] = "frontend_source"
        out.append(item)
    return out


def apply_bindings_to_actions(actions: list[dict] | None, bindings: list[dict]) -> list[dict]:
    """给自然语言计划里的动作补 selector(与编译步骤同口径)。"""
    out: list[dict] = []
    for action in actions or []:
        if not isinstance(action, dict):
            out.append(action)
            continue
        item = dict(action)
        kinds = _ACTION_KINDS.get(str(item.get("action") or ""))
        if kinds and not item.get("selector") and not item.get("placeholder"):
            binding = _match(bindings, str(item.get("label") or item.get("text") or ""), kinds)
            if binding and float(binding.get("confidence") or 0) >= 0.6:
                item["selector"] = binding["selector"]
                item["selector_source"] = "frontend_source"
        out.append(item)
    return out
