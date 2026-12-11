"""按模块覆盖率分线:全局阈值之外,给高风险模块和入口单独立线。

覆盖 JSON 来自 `coverage json`,按最长前缀归并到策略里的模块条目:
`core/sqlsafe.py` 这种精确条目优先于 `core/`,未被任何条目命中的文件走 `default_min`,
保证新模块无法借全局平均"隐身"。策略里声明了条目却没有对应数据,直接判失败。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


def _normalize(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def validate_policy(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("策略必须是对象")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"schema_version 必须为 {SCHEMA_VERSION}")
    default_min = data.get("default_min")
    if not isinstance(default_min, (int, float)) or isinstance(default_min, bool):
        raise ValueError("default_min 必须是数字")
    if not 0 <= default_min <= 100:
        raise ValueError("default_min 必须在 0-100 之间")
    modules = data.get("modules")
    if not isinstance(modules, dict):
        raise ValueError("modules 必须是对象")
    for name, minimum in modules.items():
        if not isinstance(name, str) or not name or "\\" in name or name.startswith("$"):
            raise ValueError(f"模块名不合法: {name!r}")
        if not isinstance(minimum, (int, float)) or isinstance(minimum, bool):
            raise ValueError(f"{name} 的阈值必须是数字")
        if not 0 <= minimum <= 100:
            raise ValueError(f"{name} 的阈值必须在 0-100 之间")
    return {"schema_version": SCHEMA_VERSION, "default_min": default_min,
            "modules": dict(modules)}


def load_policy(path: str | Path) -> dict[str, Any]:
    return validate_policy(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def _match_module(path: str, prefixes: dict[str, float]) -> str:
    """Return the longest policy key matching ``path``; "" when none matches."""
    best = ""
    for name in prefixes:
        key = _normalize(name)
        if path == key or (key.endswith("/") and path.startswith(key)):
            if len(key) > len(best):
                best = key
    return best


def evaluate(coverage_json: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    policy = validate_policy(policy)
    prefixes = policy["modules"]

    buckets: dict[str, list[int]] = {}
    for name, info in (coverage_json.get("files") or {}).items():
        summary = info.get("summary") or {}
        total = int(summary.get("num_statements", 0))
        covered = int(summary.get("covered_lines", 0))
        bucket = buckets.setdefault(_match_module(_normalize(name), prefixes), [0, 0])
        bucket[0] += total
        bucket[1] += covered

    modules: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for name in sorted(set(prefixes) | set(buckets)):
        total, covered = buckets.get(_normalize(name), [0, 0])
        minimum = prefixes.get(name, policy["default_min"])
        has_data = _normalize(name) in buckets
        if total == 0 and has_data:
            actual = 100.0
        elif total == 0:
            actual = 0.0
        else:
            actual = round(100.0 * covered / total, 2)
        entry = {"name": name, "statements": total, "covered": covered,
                 "actual": actual, "min": minimum, "passed": True}
        if not has_data:
            entry["passed"] = False
            failures.append({"name": name, "actual": actual, "min": minimum,
                             "reason": "no_coverage_data"})
        elif actual < minimum:
            entry["passed"] = False
            failures.append({"name": name, "actual": actual, "min": minimum,
                             "reason": "below_min"})
        modules.append(entry)

    return {
        "schema_version": SCHEMA_VERSION,
        "passed": not failures,
        "default_min": policy["default_min"],
        "modules": modules,
        "failures": failures,
    }
