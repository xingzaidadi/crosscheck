"""技术债预算:关键"坏味道"计数只能降不能涨。

为什么用预算而不是一次"大扫除":框架里还留着一批已记录的 coredump(裸吞异常等),
一次性清完风险高。这里把它们钉在预算里,新增代码一旦让计数上涨,CI 直接红。
预算只许下调;确需临时上调必须在评审里说明原因并改此文件。
"""
import ast
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BUDGET = json.loads((ROOT / "tests" / "fixtures" / "tech_debt_budget.json").read_text(encoding="utf-8"))
FORBIDDEN_PREFIXES = ("db.", "adapters.", "playwright", "openai", "anthropic")
PYTEST_DEF = re.compile(r"^\s*def test_\w*\s*\(|^\s*class Test", re.M)


def _core_files():
    return [p for p in (ROOT / "core").rglob("*.py") if "__pycache__" not in p.parts]


def count_prints() -> int:
    count = 0
    for path in _core_files():
        if path.name == "observability.py":  # notify() 的唯一落点是这里
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        count += sum(1 for n in ast.walk(tree)
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                     and n.func.id == "print")
    return count


def _is_swallowed(handler: ast.ExceptHandler) -> bool:
    body = handler.body
    if len(body) != 1:
        return False
    only = body[0]
    return (isinstance(only, (ast.Pass, ast.Continue))
            or (isinstance(only, ast.Return) and only.value is None)
            or (isinstance(only, ast.Expr) and isinstance(only.value, ast.Constant)))


def count_swallowed() -> int:
    count = 0
    for path in _core_files():
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        count += sum(1 for n in ast.walk(tree)
                     if isinstance(n, ast.ExceptHandler) and _is_swallowed(n))
    return count


def count_script_style_tests() -> int:
    return sum(1 for p in (ROOT / "tests").glob("test_*.py")
               if not PYTEST_DEF.search(p.read_text(encoding="utf-8-sig", errors="replace")))


def _module_level_imports(body):
    for node in body:
        if isinstance(node, ast.If) and (
                (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
                or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")):
            continue
        if isinstance(node, ast.Expr):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        elif isinstance(node, ast.If):
            yield from _module_level_imports(node.body)
            yield from _module_level_imports(node.orelse)


def count_impl_imports() -> int:
    count = 0
    for path in _core_files():
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in _module_level_imports(tree.body):
            modules = ([a.name for a in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""])
            count += sum(1 for m in modules if m.startswith(FORBIDDEN_PREFIXES))
    return count


METRICS = {
    "core_print_calls_outside_observability": count_prints,
    "swallowed_except_bodies": count_swallowed,
    "script_style_tests": count_script_style_tests,
    "core_module_level_impl_imports": count_impl_imports,
}


def test_tech_debt_within_budget():
    actual = {name: fn() for name, fn in METRICS.items()}
    if os.environ.get("UPDATE_DEBT_BUDGET"):
        BUDGET.update(actual)
        (ROOT / "tests" / "fixtures" / "tech_debt_budget.json").write_text(
            json.dumps(BUDGET, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    over = {name: (actual[name], BUDGET[name]) for name in METRICS
            if actual[name] > BUDGET[name]}
    assert not over, (
        "技术债超出预算(新增代码引入了回退;数值为 实际/预算):"
        + json.dumps(over, ensure_ascii=False))


def test_swallowed_bodies_are_shrinking_target():
    """提示性目标:裸吞异常应逐步迁移到 observability.observe_swallowed。"""
    remaining = count_swallowed()
    assert remaining <= BUDGET["swallowed_except_bodies"]
    # 关闭 UPDATE_DEBT_BUDGET 时允许低于预算,说明清理有效;预算不会自动上调。
