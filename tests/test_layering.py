"""分层守卫:core 顶层不直接依赖具体实现层(db / adapters / playwright)。

core 允许在函数内、或在 ``if TYPE_CHECKING:`` 下按类型引用它们;不允许在模块
顶层直接 import——否则"换库/换浏览器/单独测 core"都会被拖上一个具体实现。
"""
import ast
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FORBIDDEN_PREFIXES = ("db.", "adapters.", "playwright", "openai", "anthropic")


def _is_type_checking(test: ast.AST) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _module_level_imports(body):
    """遍历模块顶层语句;进入 if TYPE_CHECKING 的分支不算。"""
    for node in body:
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            continue
        if isinstance(node, ast.Expr):  # 模块 docstring
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        elif isinstance(node, (ast.ClassDef,)):
            # 类体内一般只有注解,不检查
            continue
        elif isinstance(node, ast.If):
            yield from _module_level_imports(node.body)
            yield from _module_level_imports(node.orelse)


def _imported_modules(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module:
        return [node.module]
    return []


def test_core_does_not_import_implementation_at_module_level():
    problems = []
    for path in sorted((ROOT / "core").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in _module_level_imports(tree.body):
            for module in _imported_modules(node):
                if module.startswith(FORBIDDEN_PREFIXES):
                    problems.append(f"{path.relative_to(ROOT)}:{node.lineno}: import {module}")
    assert not problems, "core 顶层引入了实现层(请改到 TYPE_CHECKING 或函数内):\n" + "\n".join(problems)


def test_ports_expose_db_and_page_protocols():
    from core.ports import DbPort, PagePort

    class FakeDb:
        def query(self, sql, params=None):
            return []

        def execute_write(self, sql, params=None):
            return 0

    assert isinstance(FakeDb(), DbPort)
    assert hasattr(PagePort, "goto")


def test_reporting_facade_reexports_stable_api():
    from core.reporting import Reporter, build_report, render, render_index, summarize
    assert callable(build_report) and callable(render) and callable(render_index)
    assert callable(summarize) and Reporter.__name__ == "Reporter"
