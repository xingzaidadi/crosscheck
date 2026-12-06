"""统一网络证据采集器(P0-2)。

一条 XHR/fetch 事件固定记录:step_id + 请求体 + 响应体。原始 body 落盘到
``api-bodies/``,``api-events.json`` 列表只保留摘要与 ``body_path``——这样
ui_test 与 agent_test 用同一份证据,字段断言/请求参数核对都能稳定复核。

不做的事:不解析业务语义、不推断断言结果;采集器只提供事实。
"""
from __future__ import annotations

from core.observability import observe_swallowed

import json
from pathlib import Path
from typing import Any

from core.ui_agent.capabilities import summarize_api_payload

_TEXTUAL_TYPES = ("json", "text/", "xml", "javascript", "x-www-form-urlencoded")
_DEFAULT_BODY_LIMIT = 5 * 1024 * 1024


def _decode(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _parse_json(text: str) -> Any:
    if not text:
        return None
    stripped = text.lstrip()
    if not stripped[:1] in {"{", "["}:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


class ApiEventCollector:
    """记录 XHR/fetch 请求与响应。

    用法::

        collector = ApiEventCollector().attach(page_or_context)
        collector.begin_step("page-load", {"action": "page"})
        ...执行...
        collector.flush(run_dir / "evidence")
    """

    def __init__(self, *, body_limit: int = _DEFAULT_BODY_LIMIT) -> None:
        self.events: list[dict[str, Any]] = []
        self.body_limit = body_limit
        self._step_id = ""
        self._step_action: dict[str, Any] | None = None
        self._seq = 0

    # ── 接线 ────────────────────────────────────────────────────────

    def attach(self, target) -> "ApiEventCollector":
        """target 可以是 Page 或 BrowserContext;context 能覆盖弹窗新页。"""
        context = getattr(target, "context", target)
        context.on("response", self.record)
        return self

    def begin_step(self, step_id: str, action: dict[str, Any] | None = None) -> None:
        self._step_id = str(step_id or "")
        self._step_action = dict(action) if isinstance(action, dict) else None

    # ── 采集 ────────────────────────────────────────────────────────

    def record(self, response) -> None:
        try:
            request = response.request
        except Exception as exc:  # noqa: BLE001  已关闭的 response 不连累采集
            observe_swallowed("api_events.record", exc)
            return
        if str(getattr(request, "resource_type", "")) not in {"xhr", "fetch"}:
            return
        self._seq += 1
        event_id = f"E-{self._seq:03d}"
        content_type = ""
        try:
            content_type = str(response.headers.get("content-type", "") or "")
        except Exception:  # noqa: BLE001
            content_type = ""

        body_text, body, body_error = self._read_body(response, content_type)
        request_text, request_body = self._read_request_body(request)

        self.events.append({
            "id": event_id,
            "step_id": self._step_id,
            "step": dict(self._step_action or {}),
            "method": str(getattr(request, "method", "") or ""),
            "url": str(getattr(response, "url", "") or getattr(request, "url", "") or ""),
            "status": int(getattr(response, "status", 0) or 0),
            "resource_type": "xhr/fetch",
            "content_type": content_type,
            "request_body_text": request_text,
            "request_body_json": request_body,
            "body_text": body_text,
            "body": body,
            "body_error": body_error,
        })

    def _read_body(self, response, content_type: str) -> tuple[str, Any, str]:
        if content_type and not any(token in content_type.lower() for token in _TEXTUAL_TYPES):
            return "", None, ""
        try:
            raw = response.body()
        except Exception as exc:  # noqa: BLE001  redirect/关闭/下载流:记录原因,不丢事件
            return "", None, str(exc)[:300]
        text = _decode(raw)
        if len(text) > self.body_limit:
            text = text[: self.body_limit]
            return text, _parse_json(text), "body truncated at limit"
        return text, _parse_json(text), ""

    @staticmethod
    def _read_request_body(request) -> tuple[str, Any]:
        text = ""
        try:
            text = _decode(getattr(request, "post_data", None))
        except Exception:  # noqa: BLE001
            text = ""
        if not text:
            try:
                text = _decode(request.post_data_buffer)
            except Exception:  # noqa: BLE001
                text = ""
        return text, _parse_json(text)

    # ── 输出 ────────────────────────────────────────────────────────

    def summaries(self) -> list[dict[str, Any]]:
        """事件列表头:不展开完整 body,只带摘要与引用。"""
        rows: list[dict[str, Any]] = []
        for event in self.events:
            row = {key: value for key, value in event.items()
                   if key not in {"body", "body_text", "request_body_text", "request_body_json"}}
            row["body_summary"] = (
                summarize_api_payload(event["body"]) if isinstance(event["body"], (dict, list))
                else str(event["body_text"] or "")[:500])
            row["request_body_summary"] = (
                summarize_api_payload(event["request_body_json"])
                if isinstance(event["request_body_json"], (dict, list))
                else str(event["request_body_text"] or "")[:500])
            rows.append(row)
        return rows

    def flush(self, directory: str | Path) -> dict[str, Any]:
        """落盘原始 body + 摘要列表,返回报告可引用的元数据。"""
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        body_dir = target / "api-bodies"
        rows: list[dict[str, Any]] = []
        for event in self.events:
            row = {key: value for key, value in event.items()
                   if key not in {"body", "body_text", "request_body_text", "request_body_json"}}
            body_path = self._write_body(body_dir, event["id"], "response",
                                         event["body_text"], event["body"])
            request_body_path = self._write_body(body_dir, event["id"], "request",
                                                 event["request_body_text"],
                                                 event["request_body_json"])
            row["body_path"] = self._relative(body_path, target)
            row["request_body_path"] = self._relative(request_body_path, target)
            row["body_summary"] = (
                summarize_api_payload(event["body"]) if isinstance(event["body"], (dict, list))
                else str(event["body_text"] or "")[:500])
            row["request_body_summary"] = (
                summarize_api_payload(event["request_body_json"])
                if isinstance(event["request_body_json"], (dict, list))
                else str(event["request_body_text"] or "")[:500])
            rows.append(row)
        payload = {
            "count": len(rows),
            "events": rows,
            "note": "body_path 指向原始响应体;body_summary 仅供列表展示(敏感字段已脱敏)。",
        }
        events_path = target / "api-events.json"
        events_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"count": len(rows), "path": str(events_path), "events": rows}

    @staticmethod
    def _write_body(body_dir: Path, event_id: str, role: str, text: str, parsed: Any) -> str:
        if not text:
            return ""
        body_dir.mkdir(parents=True, exist_ok=True)
        suffix = "json" if parsed is not None else "txt"
        path = body_dir / f"{event_id}-{role}.{suffix}"
        path.write_text(text, encoding="utf-8")
        return str(path)

    @staticmethod
    def _relative(path: str, base: Path) -> str:
        if not path:
            return ""
        try:
            return str(Path(path).relative_to(base)).replace("\\", "/")
        except ValueError:
            return path
