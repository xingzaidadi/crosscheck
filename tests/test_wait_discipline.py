"""
等待纪律护栏:固定等待只能有一个出处(core/wait_policy.py)。

W3 迁移把 13 个模块的 wait_for_timeout(<数字>) 全部换成了 pause(page, WAIT.<名字>),
数值不变。这条护栏防止新代码再写裸等待:出现 wait_for_timeout(数字) 或
time.sleep(数字) 即红灯。参数化的等待(如 wait_ms / poll_seconds)不受影响。

跑:python tests/test_wait_discipline.py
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

from core.wait_policy import WAIT, WaitPolicy, pause  # noqa: E402

SCANNED = ("core", "adapters", "scripts")
ALLOWED = {os.path.join("core", "wait_policy.py")}
_NUMERIC = (ast.Constant,) if hasattr(ast, "Constant") else (ast.Num,)


def _is_number(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
        and not isinstance(node.value, bool)


def _literal_waits(tree: ast.AST) -> list[tuple[int, str]]:
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args or len(node.args) > 1:
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or not _is_number(node.args[0]):
            continue
        if func.attr == "wait_for_timeout":
            hits.append((node.lineno, f"wait_for_timeout({ast.unparse(node.args[0])})"))
        elif func.attr == "sleep" and isinstance(func.value, ast.Name) and func.value.id == "time":
            hits.append((node.lineno, f"time.sleep({ast.unparse(node.args[0])})"))
    return hits


def _violations() -> list[str]:
    found = []
    for layer in SCANNED:
        base = os.path.join(ROOT, layer)
        for dirpath, _dirs, files in os.walk(base):
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(dirpath, fn)
                rel = os.path.relpath(path, ROOT)
                if rel in ALLOWED:
                    continue
                with open(path, encoding="utf-8-sig") as handle:
                    tree = ast.parse(handle.read(), filename=path)
                found.extend(f"{rel}:{line} {code}" for line, code in _literal_waits(tree))
    return found


def test_no_literal_waits_outside_wait_policy():
    hits = _violations()
    assert not hits, ("固定等待必须走 core/wait_policy.pause(page, WAIT.<名字>):\n  "
                      + "\n  ".join(hits))


def test_detector_catches_literal_waits():
    tree = ast.parse("page.wait_for_timeout(250)\ntime.sleep(1)\npage.wait_for_timeout(wait_ms)\n")
    codes = [code for _line, code in _literal_waits(tree)]
    assert codes == ["wait_for_timeout(250)", "time.sleep(1)"], codes


def test_pause_uses_the_named_budget():
    seen = []

    class _FakePage:
        def wait_for_timeout(self, ms):
            seen.append(ms)

    pause(_FakePage(), WAIT.tick)
    pause(_FakePage(), WAIT.login)
    assert seen == [250, 3000]
    values = [getattr(WAIT, name) for name in WAIT.__dataclass_fields__]
    assert all(isinstance(value, int) and value > 0 for value in values)
    assert isinstance(WAIT, WaitPolicy)


def main():
    test_detector_catches_literal_waits()
    test_pause_uses_the_named_budget()
    test_no_literal_waits_outside_wait_policy()
    print("test_wait_discipline: ALL PASS  —— 固定等待零裸写,统一走 WaitPolicy")


if __name__ == "__main__":
    main()
