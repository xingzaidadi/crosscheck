"""零业务门禁(通用性红线的自动守卫):core/ 里不得出现任何业务词。

业务事实全落 workspace/;core 只放机制。换业务只改 tests/fixtures/business_terms.txt。

扫描语义(2026-12 收紧):
  - 跳过注释与文档字符串 —— 说明文字里提到某个业务名词不算污染;
  - 代码、字符串字面量、标识符一律扫描 —— 真拿业务词写分支/查表/拼接 SQL 仍判红;
  - ASCII 词按标识符边界匹配(ebuy 不会误伤 rebuy),中文词按子串匹配。

跑:python tests/test_no_business_in_core.py
也作为 pytest 用例:python -m pytest tests/test_no_business_in_core.py
"""
from __future__ import annotations

import ast
import io
import os
import re
import sys
import tokenize
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TERMS_FILE = ROOT / "tests" / "fixtures" / "business_terms.txt"


def load_terms() -> list[str]:
    terms: list[str] = []
    with open(TERMS_FILE, encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s and not s.startswith("#"):
                terms.append(s)
    return terms


def _docstring_spans(tree: ast.AST) -> set[int]:
    """返回属于文档字符串的行号集合(含三引号所在行)。"""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        body = getattr(node, "body", None) or []
        if not body:
            continue
        first = body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                and isinstance(first.value.value, str):
            start = first.lineno
            end = getattr(first, "end_lineno", start) or start
            lines.update(range(start, end + 1))
    return lines


def _comment_spans(src: str) -> dict[int, int]:
    """返回 {行号: 注释起始列},用于把行尾注释从扫描文本中剥掉。"""
    spans: dict[int, int] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                row, col = tok.start
                spans[row] = col
    except (tokenize.TokenError, IndentationError):
        pass
    return spans


def iter_code_lines(src: str, path: str = "<string>") -> list[tuple[int, str]]:
    """逐行产出可扫描代码:去掉行尾注释、跳过文档字符串行。"""
    try:
        tree = ast.parse(src, filename=path)
    except SyntaxError:
        return [(i, line) for i, line in enumerate(src.splitlines(), 1)]
    doc_lines = _docstring_spans(tree)
    comments = _comment_spans(src)
    out: list[tuple[int, str]] = []
    for lineno, line in enumerate(src.splitlines(), 1):
        if lineno in doc_lines:
            continue
        col = comments.get(lineno)
        if col is not None:
            line = line[:col]
        if line.strip():
            out.append((lineno, line))
    return out


def _hit(term: str, text: str) -> bool:
    if term.isascii():
        pattern = r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])"
        return re.search(pattern, text, re.IGNORECASE) is not None
    return term in text


def scan_source(src: str, terms: list[str], *, rel: str = "<source>") -> list[tuple[str, int, str, str]]:
    hits: list[tuple[str, int, str, str]] = []
    for lineno, line in iter_code_lines(src, rel):
        for term in terms:
            if _hit(term, line):
                hits.append((rel, lineno, term, line.strip()[:80]))
    return hits


def scan_tree(core_dir: Path, terms: list[str], root: Path = ROOT) -> list[tuple[str, int, str, str]]:
    hits: list[tuple[str, int, str, str]] = []
    for dirpath, dirs, files in os.walk(core_dir):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fn in files:
            if not fn.endswith(".py"):
                continue
            path = Path(dirpath) / fn
            try:
                src = path.read_text(encoding="utf-8")
            except OSError:
                continue
            rel = os.path.relpath(path, root).replace("\\", "/")
            hits.extend(scan_source(src, terms, rel=rel))
    return hits


def scan_core() -> list[tuple[str, int, str, str]]:
    return scan_tree(ROOT / "core", load_terms())


# --------------------------------------------------------------------------- #
# pytest 用例
# --------------------------------------------------------------------------- #
def test_core_has_no_business_terms():
    hits = scan_core()
    assert not hits, "core/ 残留业务词:\n" + "\n".join(
        f"  {rel}:{ln} [{term}] {snip}" for rel, ln, term, snip in hits
    )


def test_gate_catches_identifier_in_code():
    hits = scan_source("x = 'ebuy'\n", ["ebuy"])
    assert [h[2] for h in hits] == ["ebuy"]


def test_gate_catches_identifier_as_substring_boundary():
    assert scan_source("rebuy_count = 1\n", ["ebuy"]) == []


def test_gate_ignores_comments():
    assert scan_source("x = 1  # 处理中订单归入需求池\n", ["需求"]) == []


def test_gate_ignores_docstrings():
    src = '"""说明:受理与采购的差别。"""\nx = 1\n'
    assert scan_source(src, ["受理", "采购"]) == []


def test_gate_still_catches_business_word_in_string_literal():
    hits = scan_source("label = '受理'\n", ["受理"])
    assert [h[2] for h in hits] == ["受理"]


def test_gate_skips_pycache(tmp_path):
    (tmp_path / "core" / "__pycache__").mkdir(parents=True)
    (tmp_path / "core" / "__pycache__" / "x.py").write_text("ebuy\n", encoding="utf-8")
    (tmp_path / "core" / "ok.py").write_text("x = 1\n", encoding="utf-8")
    assert scan_tree(tmp_path / "core", ["ebuy"], root=tmp_path) == []


def main() -> None:
    print("零业务门禁:扫描 core/ 是否残留业务词(跳过注释与文档字符串)\n")
    terms = load_terms()
    print(f"    业务词清单 {len(terms)} 个: {terms}")
    hits = scan_core()
    if hits:
        print(f"\n    ✗ 发现 {len(hits)} 处业务污染:")
        for rel, ln, term, snip in hits:
            print(f"      {rel}:{ln}  [{term}]  {snip}")
        raise SystemExit(1)
    print("\n全部通过 ✅  —— core/ 零业务,换业务不改框架码")


if __name__ == "__main__":
    main()
