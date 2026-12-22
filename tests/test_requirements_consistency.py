"""P3:requirements.txt 与 requirements.lock 不能互相矛盾。

CI 用 lock 安装,开发者按 requirements.txt 安装;两边对同一个包给出不相容的
版本区间时,"本地能跑、CI 装不上"(或反之)会在很久以后才暴露。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = re.compile(r"^([A-Za-z0-9_.\-]+)\s*(.*)$")
_REQ = re.compile(r"(==|>=|<=|~=|!=|>|<)\s*([0-9][0-9A-Za-z.\-]*)")


def _canonical(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def _version(value: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", value)
    return tuple(int(part) for part in parts[:3]) or (0,)


def _lock_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for line in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "==" not in line:
            continue
        name, version = line.split("==", 1)
        versions[_canonical(name)] = version.strip()
    return versions


def _requirements() -> dict[str, str]:
    specs: dict[str, str] = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, rest = _SPEC.match(line).groups()
        specs[_canonical(name)] = rest
    return specs


def _satisfies(version: str, spec: str) -> bool:
    actual = _version(version)
    for operator, value in _REQ.findall(spec):
        expected = _version(value)
        if operator == "==" and actual != expected:
            return False
        if operator == "!=" and actual == expected:
            return False
        if operator == ">=" and actual < expected:
            return False
        if operator == "<=" and actual > expected:
            return False
        if operator == ">" and actual <= expected:
            return False
        if operator == "<" and actual >= expected:
            return False
        if operator == "~=" and not (actual >= expected and actual[:2] == expected[:2]):
            return False
    return True


def test_lock_versions_satisfy_requirements_ranges():
    locked = _lock_versions()
    conflicts = []
    for name, spec in _requirements().items():
        if name not in locked or not spec:
            continue
        if not _satisfies(locked[name], spec):
            conflicts.append(f"{name}: lock {locked[name]} violates '{spec}'")
    assert not conflicts, "requirements.txt 与 requirements.lock 不一致: " + "; ".join(conflicts)
