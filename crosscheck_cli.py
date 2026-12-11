"""兼容入口:实现已拆到 crosscheck_app 包;保留此模块保证旧 import/入口脚本不破。"""
from __future__ import annotations

from crosscheck_app.cli import build_parser, dispatch, main

__all__ = ["build_parser", "dispatch", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
