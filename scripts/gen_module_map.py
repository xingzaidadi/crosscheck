"""生成 docs/MODULE_MAP.md:每个 core 模块的一句话职责 + 公开 API 概览。

docs 里手写模块清单必然腐烂;这里从源码 docstring 和 AST 生成,CI 可加 --check
对比,防止文档与代码漂移。跑:python scripts/gen_module_map.py [--check]
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "MODULE_MAP.md"
SKIP_DIRS = {"__pycache__"}


def summarize(path: Path) -> tuple[str, list[str], list[str]]:
    src = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(src)
    doc = (ast.get_docstring(tree) or "").strip().splitlines()
    summary = doc[0].strip() if doc else "(无模块说明)"
    funcs = [n.name for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")]
    classes = [n.name for n in tree.body
               if isinstance(n, ast.ClassDef) and not n.name.startswith("_")]
    return summary, funcs, classes


def build() -> str:
    lines = ["# 模块地图", "",
             "> 由 `scripts/gen_module_map.py` 从源码生成,不要手改。"
             "每行:模块 · 一句话职责 · 公开函数/类数量。", "",
             "| 模块 | 职责 | 公开 API |", "| --- | --- | --- |"]
    for path in sorted((ROOT / "core").rglob("*.py")):
        if SKIP_DIRS & set(path.parts):
            continue
        rel = path.relative_to(ROOT).as_posix()
        summary, funcs, classes = summarize(path)
        api = []
        if funcs:
            api.append(f"函数 {len(funcs)}")
        if classes:
            api.append(f"类 {len(classes)}")
        lines.append(f"| `{rel}` | {summary.replace('|', '/')} | {' · '.join(api) or '—'} |")
    lines += ["", "## 分层约定", "",
              "- `core/` 只依赖 `core.ports` 协议,不在模块顶层 import `db.*` / `adapters.*` / playwright(见 `tests/test_layering.py`)。",
              "- 所有拼进 SQL 的表/列/主键必须经 `core.sqlsafe.ident()`(见 `tests/test_sql_interpolation_lint.py`)。",
              "- 结构化日志与吞异常记账统一走 `core.observability`。", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成模块地图")
    parser.add_argument("--check", action="store_true", help="只校验文档是否最新")
    args = parser.parse_args()
    content = build()
    if args.check:
        current = DOC.read_text(encoding="utf-8") if DOC.exists() else ""
        if current != content:
            print("docs/MODULE_MAP.md 已过期,请运行 python scripts/gen_module_map.py")
            return 1
        print("docs/MODULE_MAP.md 是最新的")
        return 0
    DOC.parent.mkdir(parents=True, exist_ok=True)
    DOC.write_text(content, encoding="utf-8", newline="")
    print(f"已生成 {DOC} ({content.count(chr(10))} 行)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
