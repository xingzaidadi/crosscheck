"""统一可观测性:结构化日志、上下文、脱敏与"被吞异常"记账。

设计目标(不改变既有 CLI 输出):
  - 所有日志经 ``crosscheck`` logger;需要落盘时由调用方 ``configure(run_dir=...)``,
    以 JSON Lines 写入 ``<run_dir>/events/run.log.jsonl``;
  - ``notify()`` 兼顾交互式提示:照常打印到终端,同时进入日志,便于排障;
  - 任何 password / token / cookie / Authorization 值在写入日志前脱敏;
  - ``observe_swallowed()`` 给 ``except: pass`` 一类静默分支统一记账:debug 日志 +
    计数 + 最多 5 条样本,供 summary.json 的 ``swallowed_events`` 暴露;
  - ``contextvars`` 携带 run_id / case_id,异步与线程下都能继承。

本模块零业务。
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

_LOGGER_NAME = "crosscheck"
_CONFIGURED = False
_CONSOLE = True
_LOCK = threading.RLock()

_SECRET_RE = re.compile(
    r"(?i)(password|passwd|pwd|token|secret|cookie|authorization|api[_-]?key)"
    r"(\s*[=:]\s*)((?:bearer\s+)?[^\s,;]+)"
)


def redact(text: Any) -> str:
    """把常见凭据字段的值替换为 ***。"""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***", str(text))


_CONTEXT: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar(
    "crosscheck_context", default={}
)


def bind_context(**values: Any):
    """在当前上下文绑定 run_id/case_id 等字段;返回 token,可传给 reset_context。"""
    data = dict(_CONTEXT.get())
    data.update({str(k): "" if v is None else str(v) for k, v in values.items() if v is not None})
    return _CONTEXT.set(data)


def reset_context(token) -> None:
    try:
        _CONTEXT.reset(token)
    except (ValueError, LookupError) as exc:
        observe_swallowed("observability.reset_context", exc)


def current_context() -> dict[str, str]:
    return dict(_CONTEXT.get())


def clear_context() -> None:
    """清空当前上下文(测试与长驻进程的用例边界使用)。"""
    _CONTEXT.set({})


class _JsonlFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created))
                  + f".{int(record.msecs):03d}",
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        payload.update(current_context())
        extra = getattr(record, "structured", None)
        if isinstance(extra, dict):
            payload.update({k: redact(v) for k, v in extra.items()})
        return json.dumps(payload, ensure_ascii=False)


class _RedactTextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def get_logger(name: str = __name__) -> logging.Logger:
    return logging.getLogger(f"{_LOGGER_NAME}.{name}" if not name.startswith(_LOGGER_NAME) else name)


def configure(run_dir: str | Path | None = None, *, level: int | None = None,
              console: bool | None = None, reset: bool = False) -> Path | None:
    """配置 logger。返回 JSONL 日志路径(未提供 run_dir 时为 None)。

    幂等:重复调用只会追加一次 handler;``reset=True`` 会清掉本模块安装的 handler
    (测试常用)。
    """
    global _CONFIGURED, _CONSOLE
    with _LOCK:
        if console is not None:
            _CONSOLE = bool(console)
        logger = logging.getLogger(_LOGGER_NAME)
        if reset:
            for handler in list(logger.handlers):
                if getattr(handler, "_crosscheck_owned", False):
                    logger.removeHandler(handler)
                    handler.close()
            _CONFIGURED = False
        if level is not None:
            logger.setLevel(level)
        elif logger.level == logging.NOTSET:
            logger.setLevel(logging.INFO)
        logger.propagate = False
        path: Path | None = None
        if run_dir is not None:
            path = Path(run_dir) / "events" / "run.log.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            if not any(getattr(h, "_crosscheck_path", None) == str(path) for h in logger.handlers):
                handler = logging.FileHandler(path, encoding="utf-8")
                handler.setFormatter(_JsonlFormatter())
                handler._crosscheck_owned = True  # type: ignore[attr-defined]
                handler._crosscheck_path = str(path)  # type: ignore[attr-defined]
                logger.addHandler(handler)
        _CONFIGURED = True
        return path


def notify(message: Any, *, level: int = logging.INFO, **fields: Any) -> None:
    """交互式提示:终端照常可见(受 console 开关控制),同时进入结构化日志。"""
    logger = get_logger("notify")
    record = logger.makeRecord(logger.name, level, __file__, 0, redact(message), (), None)
    record.structured = fields  # type: ignore[attr-defined]
    logger.handle(record)
    if _CONSOLE:
        try:
            print(message, flush=True)
        except (OSError, ValueError) as exc:
            observe_swallowed("observability.notify", exc)


# --------------------------------------------------------------------------- #
# 被吞异常记账
# --------------------------------------------------------------------------- #
_SWALLOWED: dict[str, dict[str, Any]] = {}
_SWALLOW_SAMPLES = 5


def observe_swallowed(where: str, exc: BaseException | str | None = None, *, detail: str = "") -> None:
    """记录一个被静默吞掉/降级的异常。调用方行为不变,只是从"无声"变成"有账"。"""
    text = f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc or "")
    if detail:
        text = f"{text} ({detail})" if text else detail
    with _LOCK:
        bucket = _SWALLOWED.setdefault(str(where), {"count": 0, "samples": []})
        bucket["count"] += 1
        if text and len(bucket["samples"]) < _SWALLOW_SAMPLES:
            bucket["samples"].append(redact(text)[:240])
    if exc is not None:
        get_logger("swallowed").debug("swallowed at %s: %s", where, text, exc_info=isinstance(exc, BaseException))


def swallowed_snapshot() -> list[dict[str, Any]]:
    """稳定排序的记账快照,供 summary.json 的 ``swallowed_events`` 使用。"""
    with _LOCK:
        return [
            {"where": where, "count": data["count"], "samples": list(data["samples"])}
            for where, data in sorted(_SWALLOWED.items())
        ]


def reset_swallowed() -> None:
    with _LOCK:
        _SWALLOWED.clear()
