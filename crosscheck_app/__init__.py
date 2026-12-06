"""Crosscheck CLI package:解析器、命令分发与入口分开,便于单测与扩展。"""
from __future__ import annotations

from crosscheck_app.cli import build_parser, dispatch, main

__all__ = ["build_parser", "dispatch", "main"]
