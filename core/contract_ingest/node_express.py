"""Node/Express 路由 provider(通用、零业务):静态正则抽取 ``router.get(...)`` 一类注册。

Express 没有契约文档,路由就是源码。本 provider 只认"已知路由对象上的注册调用",
把 ``app.use('/api', router)`` 的挂载前缀组合进最终路径;请求体字段不做推断
(Express 无 schema,猜字段只会制造假断言),留给 modeler/人审补充。

解析不了的动态路径(模板字符串拼接)直接跳过:草稿宁可少一个端点,也不猜。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.contract_ingest.canonical import Contract, normalize
from core.observability import observe_swallowed

_SKIP_DIRS = {".git", "node_modules", "dist", "build", "coverage", "out", "__pycache__"}
_SOURCE_SUFFIXES = {".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx"}
_BASE_RECEIVERS = {"app", "router", "server"}
_VERB = r"(get|post|put|delete|patch|head|options)"
_RECEIVER = r"([A-Za-z_$][\w$]*)"
_ROUTE = re.compile(
    rf"{_RECEIVER}\s*\.\s*{_VERB}\s*\(\s*(['\"`])([^'\"`]+)\3"
    rf"(?:\s*,\s*([A-Za-z_$][\w$]*))?")
_DECL = re.compile(
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
    r"(?:(?:new\s+)?express\s*\(\s*\)|(?:express\s*\.\s*)?Router\s*\()")
_MOUNT = re.compile(
    r"([A-Za-z_$][\w$]*)\s*\.\s*use\s*\(\s*(['\"`])([^'\"`]+)\2\s*,\s*"
    r"([A-Za-z_$][\w$]*)\s*\)")


def _join_prefix(prefix: str, path: str) -> str:
    return "/" + "/".join(part for part in f"{prefix}/{path}".split("/") if part)


def _source_files(source: Path) -> list[Path]:
    if source.is_file():
        return [source] if source.suffix in _SOURCE_SUFFIXES else []
    return sorted(path for path in source.rglob("*")
                  if path.suffix in _SOURCE_SUFFIXES
                  and not (_SKIP_DIRS & set(path.parts)))


def _file_routes(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        observe_swallowed("contract_ingest.express.read", exc, detail=str(path))
        return []
    receivers = set(_BASE_RECEIVERS) | set(_DECL.findall(text))
    mounted: dict[str, list[str]] = {}
    for receiver, _quote, prefix, target in _MOUNT.findall(text):
        if target in receivers:
            bucket = mounted.setdefault(target, [])
            if prefix not in bucket:
                bucket.append(prefix)
    routes: list[dict[str, Any]] = []
    for receiver, verb, _quote, route, handler in _ROUTE.findall(text):
        if receiver not in receivers:
            continue
        # app.get('view engine') 这类取值调用没有路径;模板插值也是动态路径。
        if not route.startswith("/") or "${" in route:
            continue
        prefixes = mounted.get(receiver) or [""]
        for prefix in prefixes:
            routes.append({
                "http": verb.upper(),
                "path": _join_prefix(prefix, route),
                "method_name": handler or "",
                "request_dto": None,
                "response": None,
                "fields": [],
            })
    return routes


def extract(source: str, *, site: str = "", **_: Any) -> Contract:
    src = Path(source)
    raws: list[dict[str, Any]] = []
    for path in _source_files(src):
        raws.extend(_file_routes(path))
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in raws:
        unique.setdefault((raw["http"], raw["path"]), raw)
    ordered = [unique[key] for key in sorted(unique)]
    return normalize(site or src.name, "express", ordered)
