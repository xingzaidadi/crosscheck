"""用例数据引用（``${data.xxx}`` / ``D01``）→ 实际执行值。

设计约定：

* fixture 文件是 **声明式** 的，不含密码等机密；机密只走环境变量或
  ``config/credentials.yaml``。
* 缺少 fixture 或字段时，解析 **不抛异常**：返回 ``FixtureResolution``，
  ``missing`` 列出缺口，调用方把用例标记为 DATA_MISSING（数据问题），
  从而在报告里与产品失败、环境失败区分开。
* 支持 ``${data.D10.record_id}``、``${data.D01}``（整条取值）与
  ``${data.D01.status}`` 三种形态；字符串模板可混排
  ``"id=${data.D16.record_id}&mode=view"``。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.observability import observe_swallowed

REF_PATTERN = re.compile(r"\$\{data\.(?P<ref>[A-Za-z0-9_.\-]+)\}")


class FixtureError(ValueError):
    pass


@dataclass
class FixtureResolution:
    """一次模板解析的结果；缺数据时缺失项进入 ``missing``。"""

    values: dict[str, Any] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing

    def to_dict(self) -> dict[str, Any]:
        return {"values": self.values, "missing": self.missing, "refs": self.refs,
                "ok": self.ok}


def _load_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        import yaml
        data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise FixtureError(f"fixture 文件必须是对象: {path}")
    return data


def load_fixtures(directory: str | Path | None) -> dict[str, dict[str, Any]]:
    """目录下所有 ``*.yaml|*.json`` → {数据编号: fixture}。

    fixture 顶层可为 ``{"fixtures": {"D01": {...}}}`` 或直接
    ``{"D01": {...}}``；``data_id``/``id`` 字段可回填编号。
    运行态造数结果放 ``<dir>/state/<D>.json``，会覆盖 fixture 的 ``values``
    （state 目录被 .gitignore 忽略，不入库）。
    """
    if not directory:
        return {}
    root = Path(directory)
    if not root.exists():
        return {}
    merged: dict[str, dict[str, Any]] = {}
    for file in sorted([*root.glob("*.yaml"), *root.glob("*.yml"), *root.glob("*.json")]):
        payload = _load_file(file)
        if isinstance(payload.get("fixtures"), dict):
            items = payload["fixtures"]
        elif payload.get("data_id") or payload.get("id"):
            # 单文件单 fixture：D10.json 顶层就是 fixture 本体
            items = {str(payload.get("data_id") or payload.get("id")): payload}
        else:
            items = {key: value for key, value in payload.items()
                     if isinstance(value, dict)}
        for key, value in items.items():
            if not isinstance(value, dict):
                continue
            merged[str(value.get("data_id") or key)] = {**value, "source_file": str(file)}
    state_dir = root / "state"
    if state_dir.is_dir():
        for file in sorted([*state_dir.glob("*.yaml"), *state_dir.glob("*.yml"),
                            *state_dir.glob("*.json")]):
            try:
                payload = _load_file(file)
            except (OSError, ValueError) as exc:
                # 单个坏 state 文件不应拖垮整批数据；记一笔后继续。
                observe_swallowed("data_fixtures.load_state", exc, detail=str(file))
                continue
            data_id = str(payload.get("data_id") or file.stem)
            fixture = merged.setdefault(data_id, {"data_id": data_id})
            # 声明值（fixture 文件）与运行态值（state）分开保存，供幂等判定。
            fixture.setdefault("declared_values", dict(fixture.get("values") or {}))
            fixture.update(payload)
            fixture["state_values"] = dict(payload.get("values") or {})
            fixture["state_file"] = str(file)
    for fixture in merged.values():
        fixture.setdefault("declared_values", dict(fixture.get("values") or {}))
    return merged


def resolve_ref(ref: str, fixtures: dict[str, dict[str, Any]]) -> tuple[Any, str]:
    """``D10.record_id`` → (值, 缺失键)。整条引用返回 fixture 的 ``value`` 或对象。

    字段查找先看 fixture 顶层（data_id/status/...），再看 ``values`` 里的
    业务值（``values.record_id`` 可直接写 ``D10.record_id``）。
    """
    parts = ref.split(".")
    data_id = parts[0]
    fixture = fixtures.get(data_id)
    if fixture is None:
        return None, ref
    if len(parts) == 1:
        return fixture.get("value", fixture), ""
    node: Any = fixture
    for part in parts[1:]:
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, dict) and isinstance(node.get("values"), dict) \
                and part in node["values"]:
            node = node["values"][part]
        else:
            return None, ref
    return node, ""


def resolve_text(text: str, fixtures: dict[str, dict[str, Any]]) -> FixtureResolution:
    """解析字符串中的所有 ``${data.xxx}`` 引用。"""
    result = FixtureResolution()
    for match in REF_PATTERN.finditer(str(text)):
        ref = match.group("ref")
        if ref in result.refs:
            continue
        result.refs.append(ref)
        value, missing = resolve_ref(ref, fixtures)
        if missing:
            result.missing.append(missing)
        else:
            result.values[ref] = value
    return result


def render(text: Any, fixtures: dict[str, dict[str, Any]],
           resolution: FixtureResolution | None = None) -> str:
    """把 ``${data.xxx}`` 替换为实际值；缺失引用保留原样并由调用方拦截。"""
    resolution = resolution or resolve_text(str(text), fixtures)
    out = str(text)
    for ref in resolution.refs:
        if ref in resolution.missing:
            continue
        out = out.replace("${data." + ref + "}", str(resolution.values[ref]))
    return out


def case_data_refs(case: dict[str, Any]) -> list[str]:
    """用例里出现的全部数据编号（含 x_compile.data_refs 与正文引用）。"""
    refs: set[str] = set()
    for value in (case.get("steps") or []) + (case.get("oracles") or []):
        for match in REF_PATTERN.finditer(json.dumps(value, ensure_ascii=False)):
            refs.add(match.group("ref").split(".")[0])
    compile_meta = case.get("x_compile") or {}
    refs.update(str(item) for item in compile_meta.get("data_refs") or [])
    return sorted(refs)


def materialize_case(case: dict[str, Any], fixtures: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], FixtureResolution]:
    """返回把 ``${data.xxx}`` 展开后的用例副本 + 解析结果。

    缺失引用只记录，不抛异常；调用方应把 ``missing`` 非空的用例
    归为 DATA_MISSING，而不是跑到页面上得到假失败。
    """
    payload = json.dumps(case, ensure_ascii=False)
    resolution = resolve_text(payload, fixtures)
    if resolution.ok:
        expanded = json.loads(render(payload, fixtures, resolution))
    else:
        expanded = json.loads(payload)
    expanded.setdefault("x_data", {})["refs"] = resolution.refs
    expanded["x_data"]["missing"] = resolution.missing
    expanded["x_data"]["resolved"] = {k: v for k, v in resolution.values.items()}
    return expanded, resolution


def env_overrides(prefix: str = "VTA_DATA__") -> dict[str, dict[str, Any]]:
    """``VTA_DATA__D10__RECORD_ID=xxx`` → 覆盖 fixture 字段（零落盘）。

    编号大小写不敏感：``d10`` 与 ``D10`` 等价；字段名转小写。
    """
    overrides: dict[str, dict[str, Any]] = {}
    for key, value in os.environ.items():
        if not key.startswith(prefix):
            continue
        rest = key[len(prefix):]
        parts = [item for item in rest.split("__") if item]
        if len(parts) < 2:
            continue
        data_id, field_name = parts[0].upper(), parts[1].lower()
        overrides.setdefault(data_id, {})[field_name] = value
    return overrides


def apply_overrides(fixtures: dict[str, dict[str, Any]],
                    overrides: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    merged = {key: dict(value) for key, value in fixtures.items()}
    for data_id, fields in overrides.items():
        merged.setdefault(data_id, {"data_id": data_id})
        merged[data_id].update(fields)
        merged[data_id].setdefault("data_id", data_id)
    return merged
