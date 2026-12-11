"""接口级差分:比较旧/新实现的输出(JSON 可序列化),产出稳定、可定位、可复核的差异清单。

与截图比对(`core/visual_gate.py`)互补:这里比较响应体/落库文档等结构化输出,
支持忽略噪声字段、数值容差和顺序不敏感列表,不做任何自动判定之外的"修复"。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_WILDCARD = object()
_PATH_PART = re.compile(r"\[\*\]|\[\d+\]|[^.\[\]]+")


@dataclass(frozen=True)
class DiffOptions:
    ignore_paths: tuple[str, ...] = ()
    unordered_paths: tuple[str, ...] = ()
    tolerance: float = 0.0


def _parse_path(text: str) -> tuple[Any, ...]:
    if not isinstance(text, str) or not text.startswith("$"):
        raise ValueError(f"路径必须以 $ 开头: {text!r}")
    tokens: list[Any] = []
    for part in _PATH_PART.findall(text[1:]):
        if part == "[*]":
            tokens.append(_WILDCARD)
        elif part.startswith("["):
            tokens.append(int(part[1:-1]))
        elif part == "*":
            tokens.append(_WILDCARD)
        else:
            tokens.append(part)
    if not tokens:
        raise ValueError(f"路径不能为空: {text!r}")
    if not text.startswith("$.") and not text.startswith("$["):
        raise ValueError(f"路径必须以 $. 或 $[ 开头: {text!r}")
    return tuple(tokens)


def _format_path(tokens: tuple[Any, ...]) -> str:
    text = "$"
    for token in tokens:
        text += f"[{token}]" if isinstance(token, int) else f".{token}"
    return text


def _matches(pattern: tuple[Any, ...], tokens: tuple[Any, ...]) -> bool:
    return len(pattern) == len(tokens) and all(
        expected is _WILDCARD or expected == actual
        for expected, actual in zip(pattern, tokens)
    )


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if _is_number(value):
        return "number"
    if value is None:
        return "null"
    return type(value).__name__


def _canonical(value: Any) -> str:
    import json
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class _Differ:
    def __init__(self, options: DiffOptions):
        self.ignore = tuple(_parse_path(item) for item in options.ignore_paths)
        self.unordered = tuple(_parse_path(item) for item in options.unordered_paths)
        self.tolerance = options.tolerance
        self.differences: list[dict[str, Any]] = []
        self.ignored = 0

    def _ignored_at(self, tokens: tuple[Any, ...]) -> bool:
        return any(_matches(pattern, tokens) for pattern in self.ignore)

    def _is_unordered(self, tokens: tuple[Any, ...]) -> bool:
        return any(_matches(pattern, tokens) for pattern in self.unordered)

    def _add(self, tokens, kind, old, new):
        self.differences.append({"path": _format_path(tokens), "kind": kind,
                                 "old": old, "new": new})

    def walk(self, old: Any, new: Any, tokens: tuple[Any, ...]) -> None:
        if self._ignored_at(tokens):
            self.ignored += 1
            return

        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(set(old) | set(new)):
                child = tokens + (key,)
                if key not in new:
                    if self._ignored_at(child):
                        self.ignored += 1
                    else:
                        self._add(child, "missing_in_new", old[key], None)
                elif key not in old:
                    if self._ignored_at(child):
                        self.ignored += 1
                    else:
                        self._add(child, "missing_in_old", None, new[key])
                else:
                    self.walk(old[key], new[key], child)
            return

        if isinstance(old, list) and isinstance(new, list):
            if self._is_unordered(tokens):
                if sorted(_canonical(item) for item in old) != sorted(_canonical(item) for item in new):
                    self._add(tokens, "list_changed", old, new)
                return
            if len(old) != len(new):
                self._add(tokens, "length_changed", old, new)
            for index in range(min(len(old), len(new))):
                self.walk(old[index], new[index], tokens + (index,))
            return

        if _is_number(old) and _is_number(new):
            if abs(float(old) - float(new)) > self.tolerance:
                self._add(tokens, "value_changed", old, new)
            return

        if _type_name(old) != _type_name(new):
            self._add(tokens, "type_changed", old, new)
            return

        if old != new:
            self._add(tokens, "value_changed", old, new)


def diff(old: Any, new: Any, *, ignore_paths=(), unordered_paths=(), tolerance: float = 0.0) -> dict[str, Any]:
    """Return a deterministic difference report; ``passed`` means no differences."""
    if tolerance < 0:
        raise ValueError("tolerance 不能为负数")
    differ = _Differ(DiffOptions(tuple(ignore_paths), tuple(unordered_paths), tolerance))
    differ.walk(old, new, ())
    differ.differences.sort(key=lambda item: (item["path"], item["kind"]))
    by_kind: dict[str, int] = {}
    for item in differ.differences:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
    return {
        "schema_version": 1,
        "passed": not differ.differences,
        "differences": differ.differences,
        "ignored": differ.ignored,
        "counts": {"total": len(differ.differences), **dict(sorted(by_kind.items()))},
        "policy": {"ignore_paths": list(ignore_paths), "unordered_paths": list(unordered_paths),
                   "tolerance": tolerance},
    }
