"""Python 后端路由 provider(通用、零业务):静态 AST 解析 FastAPI / Flask 路由。

有 Python 后端源码时不必等 OpenAPI 文档:直接读出路由表投影成 canonical 契约,
下游"契约 → ExecSpec 草稿 + 负例草稿"零改造即可消费。

支持范围(只做静态、确定性提取):
  - FastAPI:``@app.get/post/put/delete/patch/head/options``、
    ``@router.api_route(path, methods=[...])``;
    ``APIRouter(prefix=...)`` 与本文件内 ``include_router(..., prefix=...)`` 组合前缀;
    Pydantic ``BaseModel`` 作请求体 → 字段,``Field(max_length/ge/le/min_length)``
    翻成与 Java 注解同构的 rules;简单标量参数(int/str/float/bool,无默认值) → 必填字段。
  - Flask:``@app.route(path, methods=[...])``;
    ``Blueprint(..., url_prefix=...)`` 与 ``register_blueprint(..., url_prefix=...)`` 组合前缀;
    路径模板 ``<int:id>`` → 字段。

解析不了的路径(变量拼接、f-string)直接跳过:草稿宁可少一个端点,也不猜路径。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from core.contract_ingest.canonical import Contract, normalize
from core.observability import observe_swallowed

_HTTP_METHODS = ("get", "post", "put", "delete", "patch", "head", "options")
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__",
              "site-packages", "build", "dist"}
_SIMPLE_TYPES = {"str": "string", "int": "integer", "float": "number", "bool": "boolean"}
_PATH_TYPES = {"str": "string", "int": "integer", "float": "number",
               "path": "string", "uuid": "string"}
# Pydantic Field(...) 关键字 → 与 Java 注解同构的 rule(ann/arg)
_FIELD_RULES = {
    "max_length": ("Size", "max={}"),
    "min_length": ("Size", "min={}"),
    "ge": ("Min", "{}"),
    "le": ("Max", "{}"),
    "pattern": ("Pattern", "{}"),
}
_ROUTE_DECORATORS = ("route", "api_route")
_PATH_PARAM = re.compile(r"<(?:(\w+):)?(\w+)>")


def _const_str(node: Any) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _keyword(call: ast.Call, name: str) -> Any:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _method_list(node: Any) -> list[str] | None:
    if isinstance(node, (ast.List, ast.Tuple)):
        values = [_const_str(elt) for elt in node.elts]
        if values and all(values):
            return [str(value).upper() for value in values]
    return None


def _annotation_name(node: Any) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _call_name(node: Any) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _models(tree: ast.AST) -> dict[str, list[dict[str, Any]]]:
    """收集本文件的 Pydantic BaseModel → {类名: 字段列表}。"""
    models: dict[str, list[dict[str, Any]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        if not any(_call_name(base) == "BaseModel" for base in node.bases):
            continue
        fields: list[dict[str, Any]] = []
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                continue
            rules: list[dict[str, Any]] = []
            value = stmt.value
            required = value is None
            if isinstance(value, ast.Call) and _call_name(value) == "Field":
                for key, (ann, tpl) in _FIELD_RULES.items():
                    raw = _keyword(value, key)
                    if isinstance(raw, ast.Constant) and raw.value not in (None, ""):
                        rules.append({"ann": ann, "arg": tpl.format(raw.value)})
                # Pydantic 里 Field(...) 的 Ellipsis 就是"必填"。
                if value.args and isinstance(value.args[0], ast.Constant) \
                        and value.args[0].value is Ellipsis:
                    required = True
            fields.append({
                "name": stmt.target.id,
                "type": _SIMPLE_TYPES.get(_annotation_name(stmt.annotation), "string"),
                "required": required,
                "rules": rules,
            })
        models[node.name] = fields
    return models


def _prefix_maps(tree: ast.AST) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """路由对象自身前缀(APIRouter/Blueprint)与挂载前缀(include_router/register_blueprint)。"""
    own: dict[str, list[str]] = {}
    mounted: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            callee = _call_name(node.value)
            if callee in ("FastAPI", "APIRouter", "Blueprint", "Router"):
                prefix = _const_str(_keyword(node.value, "prefix")
                                    or _keyword(node.value, "url_prefix")) or ""
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        own.setdefault(target.id, []).append(prefix)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("include_router", "register_blueprint")
                and node.args and isinstance(node.args[0], ast.Name)):
            prefix = _const_str(_keyword(node, "prefix")
                                or _keyword(node, "url_prefix")) or ""
            bucket = mounted.setdefault(node.args[0].id, [])
            if prefix not in bucket:
                bucket.append(prefix)
    return own, mounted


def _prefixes(var: str | None, maps: tuple[dict[str, list[str]], dict[str, list[str]]]) -> list[str]:
    own, mounted = maps
    bases = own.get(var or "", [""])
    hooks = mounted.get(var or "")
    if not hooks:
        return bases
    # FastAPI/Flask 的前缀是叠加的:include 前缀 + 路由对象自身前缀。
    return [f"{hook}{base}" for hook in hooks for base in bases]


def _join_prefix(prefix: str, path: str) -> str:
    return "/" + "/".join(part for part in f"{prefix}/{path}".split("/") if part)


def _function_fields(node: ast.AST, models: dict[str, list[dict[str, Any]]],
                     path: str) -> tuple[str | None, list[dict[str, Any]]]:
    """函数签名 → (请求体模型名, 字段列表)。"""
    args = [arg for arg in node.args.args if arg.arg not in ("self", "cls")]
    positional = node.args.defaults
    has_default = {arg.arg for arg in args[len(args) - len(positional):] if positional}
    for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults):
        if default is not None:
            has_default.add(arg.arg)
    for arg in args + list(node.args.kwonlyargs):
        model = _annotation_name(arg.annotation)
        if model in models:
            return model, [dict(field) for field in models[model]]
    fields: list[dict[str, Any]] = []
    # Flask 路径模板优先:变量名以 URL 为准。
    for kind, name in _PATH_PARAM.findall(path):
        fields.append({"name": name, "type": _PATH_TYPES.get(kind, "string"),
                       "required": True, "rules": []})
    seen = {field["name"] for field in fields}
    for arg in args + list(node.args.kwonlyargs):
        if arg.arg in seen:
            continue
        value_type = _SIMPLE_TYPES.get(_annotation_name(arg.annotation))
        if not value_type:
            continue
        fields.append({"name": arg.arg, "type": value_type,
                       "required": arg.arg not in has_default, "rules": []})
    return None, fields


def _file_routes(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        observe_swallowed("contract_ingest.python_http.read", exc, detail=str(path))
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        observe_swallowed("contract_ingest.python_http.parse", exc, detail=str(path))
        return []
    models = _models(tree)
    maps = _prefix_maps(tree)
    routes: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            attr = decorator.func.attr
            if attr not in _HTTP_METHODS and attr not in _ROUTE_DECORATORS:
                continue
            raw_path = _const_str(decorator.args[0]) if decorator.args else None
            if not raw_path:
                continue
            if attr in _HTTP_METHODS:
                methods = [attr.upper()]
            else:
                methods = _method_list(_keyword(decorator, "methods")) or ["GET"]
            var = decorator.func.value.id if isinstance(decorator.func.value, ast.Name) else None
            dto, fields = _function_fields(node, models, raw_path)
            for method in methods:
                for prefix in _prefixes(var, maps):
                    routes.append({
                        "http": method,
                        "path": _join_prefix(prefix, raw_path),
                        "method_name": node.name,
                        "request_dto": dto,
                        "response": None,
                        "fields": fields,
                    })
    return routes


def _python_files(source: Path) -> list[Path]:
    if source.is_file():
        return [source] if source.suffix == ".py" else []
    return sorted(path for path in source.rglob("*.py")
                  if not (_SKIP_DIRS & set(path.parts)))


def extract(source: str, *, site: str = "", **_: Any) -> Contract:
    src = Path(source)
    raws: list[dict[str, Any]] = []
    for path in _python_files(src):
        raws.extend(_file_routes(path))
    # 同文件重复装饰(如 methods 展开)按 (method, path) 去重,保持首次出现顺序。
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in raws:
        unique.setdefault((raw["http"], raw["path"]), raw)
    ordered = [unique[key] for key in sorted(unique)]
    return normalize(site or src.name, "python_http", ordered)
