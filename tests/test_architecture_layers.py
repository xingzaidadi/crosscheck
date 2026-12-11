"""
分层护栏:core/ 与 adapters/ 不得反向依赖 scripts/(AST 扫描,离线)。

scripts/ 是入口/编排层,core/ 是机制层。core 一旦 import scripts,
执行原语就被锁死在某个 CLI 脚本里,其他入口(ui_agent、MCP、pipeline)只能反向借用。
历史上 core/ui_agent/runtime.py、verifier.py 正是这样借用 scripts/ui_test.py 的,
现已下沉到 core/ui_exec.py。本门禁防止回退。

跑:python tests/test_architecture_layers.py
"""
from __future__ import annotations

import ast
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

GUARDED_LAYERS = ("core", "adapters")
FORBIDDEN_PREFIX = "scripts"


def _imported_modules(tree: ast.AST) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.lineno, node.module))
    return found


def _violations(layer: str) -> list[str]:
    hits = []
    for dirpath, _dirs, files in os.walk(os.path.join(ROOT, layer)):
        for fn in files:
            if not fn.endswith(".py"):
                continue
            path = os.path.join(dirpath, fn)
            with open(path, encoding="utf-8-sig") as handle:  # 部分文件带 BOM,解释器可接受
                tree = ast.parse(handle.read(), filename=path)
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
            for lineno, module in _imported_modules(tree):
                if module == FORBIDDEN_PREFIX or module.startswith(FORBIDDEN_PREFIX + "."):
                    hits.append(f"{rel}:{lineno} import {module}")
    return hits


def test_core_and_adapters_do_not_import_scripts():
    hits = [hit for layer in GUARDED_LAYERS for hit in _violations(layer)]
    assert not hits, "机制层反向依赖 scripts/:\n  " + "\n  ".join(hits)


def test_detector_catches_reverse_import():
    tree = ast.parse("from scripts.ui_test import run\nimport scripts.x\nfrom core import y\n")
    modules = [module for _, module in _imported_modules(tree)]
    assert modules == ["scripts.ui_test", "scripts.x", "core"], modules


def main():
    test_detector_catches_reverse_import()
    test_core_and_adapters_do_not_import_scripts()
    print("test_architecture_layers: ALL PASS  —— core/adapters 零 scripts 反向依赖")


if __name__ == "__main__":
    main()
