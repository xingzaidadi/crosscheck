"""API 执行器(R1.3 只读 → W2 受控写)。

用 UI 登录态(storageState 里的 cookie)按 ``api_calls`` 发请求,产出与
``core.api_events.ApiEventCollector`` 同形状的事件,交给 ``core.layer_assertions``
原生评估(api_request/api_status/api_field/api_value/...)。

安全闸门:
- 只读判定复用 ``core.oracle_kinds.is_readonly_api``:GET/HEAD,或尾段在查询白名单
  里的 POST;其它方法/路径是写调用;
- 写调用必须同时满足 authorized_write + allow_write + 非空 write_scope,破坏性
  调用(DELETE 或尾段在 ``is_destructive_api`` 白名单)还需 allow_destructive;
  否则整批预检即抛 ``WriteBlockedError``(ValueError 子类),一个请求都不发;
- 写请求体:优先 ``call["body"]``,其次 POST/PUT/PATCH 的 params;只对写调用做
  marker 注入(``${marker}`` 占位替换 + 契约声明的 ``marker_field`` 顶层字段),
  不改调用方传入的 dict;
- cookie 只从 session 文件读取并放进请求头,绝不打印/回显;
- 网络层异常包装成 ``ApiTransportError``(报告呈现为 ENV_ERROR,不是业务 FAILED)。
"""
from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit

from core.oracle_kinds import is_destructive_api, is_readonly_api

_DEFAULT_BODY_LIMIT = 5 * 1024 * 1024
_DEFAULT_TIMEOUT = 20.0
_ACCEPT = "application/json, text/plain, */*"
_WRITE_BODY_METHODS = {"POST", "PUT", "PATCH"}


class ApiTransportError(RuntimeError):
    """网络层失败(连接拒绝/超时/DNS):不是业务断言失败,报告按 ENV_ERROR 呈现。"""


class WriteBlockedError(ValueError):
    """写调用未通过写策略闸门:不发请求,报告按 BLOCKED 呈现(不冒充业务 FAILED)。"""

    def __init__(self, message: str, *, method: str = "", path: str = "", reason: str = ""):
        super().__init__(message)
        self.method = method
        self.path = path
        self.reason = reason


def _write_gate(method: str, path: str, *, policy: str, allow_write: bool,
                write_scope: str, allow_destructive: bool) -> None:
    """写调用闸门:未授权/缺 scope/破坏性未显式放行 → 抛 WriteBlockedError。"""
    if is_readonly_api(method, path):
        return
    if (str(policy or "") != "authorized_write" or not allow_write
            or not str(write_scope or "").strip()):
        raise WriteBlockedError(
            f"写调用被写策略拦截({method} {path}):需要 authorized_write + allow_write + 非空 write_scope",
            method=method, path=path, reason="write_not_authorized")
    if is_destructive_api(method, path) and not allow_destructive:
        raise WriteBlockedError(
            f"破坏性写调用被拦截({method} {path}):需要显式 --allow-destructive",
            method=method, path=path, reason="destructive_not_allowed")


def _substitute_marker(node: Any, marker: str) -> Any:
    """递归替换字符串里的 ``${marker}``;返回新对象,不改调用方传入的 dict/list。"""
    if isinstance(node, dict):
        return {key: _substitute_marker(value, marker) for key, value in node.items()}
    if isinstance(node, list):
        return [_substitute_marker(item, marker) for item in node]
    if isinstance(node, str) and "${marker}" in node:
        return node.replace("${marker}", marker)
    return node


def _write_json_body(call: dict[str, Any], method: str, *, marker: str,
                     marker_field: str) -> Any:
    """写调用的请求体:body 优先,其次 POST/PUT/PATCH 的 params;仅此处注入 marker。"""
    params = call.get("params") if isinstance(call.get("params"), dict) else {}
    if call.get("body") is not None:
        body: Any = call.get("body")
    elif method in _WRITE_BODY_METHODS:
        body = dict(params)
    else:
        body = None
    if not marker:
        return body
    body = _substitute_marker(body, marker)
    if marker_field and isinstance(body, dict):
        body = dict(body)
        body[marker_field] = marker
    return body


def load_storage_cookies(session_file: Any, url: str = "") -> dict[str, str]:
    """从 Playwright storageState 取目标 host 适用的 cookie;只读文件,不打印值。"""
    if not session_file:
        return {}
    try:
        payload = json.loads(Path(session_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    host = (urlsplit(str(url or "")).hostname or "").lower()
    cookies: dict[str, str] = {}
    for item in payload.get("cookies") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        domain = str(item.get("domain") or "").lstrip(".").lower()
        if host and domain and not (host == domain or host.endswith("." + domain)):
            continue
        cookies[name] = str(item.get("value") or "")
    return cookies


def _parse_json_text(text: str) -> Any:
    stripped = str(text or "").strip()
    if not stripped or stripped[:1] not in "{[":
        return None
    try:
        return json.loads(stripped)
    except (TypeError, ValueError):
        return None


def _build_url(base_url: str, path: str, method: str, params: dict[str, Any]) -> str:
    base = str(base_url or "").rstrip("/") + "/"
    url = base + str(path or "").lstrip("/")
    if str(method or "").upper() in {"GET", "HEAD"} and params:
        clean = {key: value for key, value in params.items() if value is not None}
        if clean:
            query = urlencode(clean, doseq=True)
            url += ("&" if "?" in url else "?") + query
    return url


def _default_transport(method: str, url: str, *, json_body: Any = None,
                       headers: dict[str, str] | None = None,
                       timeout: float = _DEFAULT_TIMEOUT) -> dict[str, Any]:
    import httpx

    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        response = client.request(method, url, json=json_body, headers=headers or {})
    return {"status": int(response.status_code), "headers": dict(response.headers),
            "text": response.text, "url": str(response.url)}


def _event(seq: int, method: str, url: str, response: dict[str, Any],
           request_json: Any, body_limit: int) -> dict[str, Any]:
    text = str(response.get("text") or "")
    body_error = ""
    if len(text) > body_limit:
        text = text[:body_limit]
        body_error = "body truncated at limit"
    headers = response.get("headers") or {}
    content_type = ""
    for key, value in headers.items():
        if str(key).lower() == "content-type":
            content_type = str(value)
            break
    request_text = json.dumps(request_json, ensure_ascii=False) if request_json is not None else ""
    return {"id": f"E-{seq:03d}", "step_id": f"api-{seq:02d}",
            "step": {"action": "api_request", "method": method, "target": url},
            "method": method, "url": str(response.get("url") or url),
            "status": int(response.get("status") or 0), "resource_type": "xhr/fetch",
            "content_type": content_type, "request_body_text": request_text,
            "request_body_json": request_json, "body_text": text,
            "body": _parse_json_text(text), "body_error": body_error}


def execute_api_calls(calls: list[dict[str, Any]] | None, *, base_url: str,
                      session_file: Any = None,
                      transport: Callable[..., dict[str, Any]] | None = None,
                      timeout: float = _DEFAULT_TIMEOUT,
                      body_limit: int = _DEFAULT_BODY_LIMIT,
                      policy: str = "read_only", allow_write: bool = False,
                      write_scope: str = "", allow_destructive: bool = False,
                      marker: str = "", marker_field: str = "") -> dict[str, Any]:
    """按顺序执行 api_calls;返回 {"events", "calls", "duration_s"}。

    先整批预检(方法/路径/写闸门),再发请求:任何一条被拦都不产生半截副作用。
    """
    sender = transport or _default_transport
    started = time.perf_counter()
    prepared: list[tuple[str, str, dict[str, Any], Any]] = []
    for index, call in enumerate(calls or [], start=1):
        method = str((call or {}).get("method") or "").upper()
        path = str((call or {}).get("path") or "")
        if not method or not path:
            raise ValueError(f"api call #{index} missing method/path")
        _write_gate(method, path, policy=policy, allow_write=allow_write,
                    write_scope=write_scope, allow_destructive=allow_destructive)
        params = call.get("params") if isinstance(call.get("params"), dict) else {}
        if is_readonly_api(method, path):
            json_body = params if method == "POST" else None
        else:
            json_body = _write_json_body(call, method, marker=str(marker or ""),
                                         marker_field=str(marker_field or ""))
        prepared.append((method, path, params, json_body))
    cookies = load_storage_cookies(session_file, base_url)
    headers = {"Accept": _ACCEPT}
    if cookies:
        headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
    events: list[dict[str, Any]] = []
    summary: list[dict[str, Any]] = []
    for method, path, params, json_body in prepared:
        url = _build_url(base_url, path, method, params)
        try:
            response = sender(method, url, json_body=json_body, headers=dict(headers),
                              timeout=timeout)
        except Exception as exc:  # noqa: BLE001 网络失败统一包装,不泄漏 cookie
            raise ApiTransportError(f"{method} {urlsplit(url).path}: {exc}") from exc
        event = _event(len(events) + 1, method, url, response, json_body, body_limit)
        events.append(event)
        summary.append({"method": method, "url": event["url"], "status": event["status"],
                        "ok": 200 <= event["status"] < 300})
    return {"events": events, "calls": summary,
            "duration_s": round(time.perf_counter() - started, 3)}


__all__ = ["ApiTransportError", "WriteBlockedError", "execute_api_calls",
           "load_storage_cookies"]
