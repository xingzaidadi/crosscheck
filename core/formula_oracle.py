"""数值公式:把「字段A = 字段B×字段C」变成可计算的严格断言。

只做确定性识别:等号右侧必须是一段由数字、字段名和四则运算组成的表达式。

- 解析不出公式的行(如「四舍五入正确」「境外运费公式同理」)保持未解析,
  不猜公式,也不拿页面文字兜底;
- 求值只支持四则运算,缺字段/除零都返回"无从判定",不冒充通过或失败。
"""
from __future__ import annotations

import ast
import re

_IDENTIFIER = re.compile(r"[A-Za-z_一-鿿][A-Za-z0-9_一-鿿.]*")
_TRAILING_UNIT = re.compile(r"\s*[（(][^（）()]*[）)]\s*$")
_PRECISION_CLAUSE = re.compile(r"[，,]\s*保留\s*\d+\s*位小数?")
_ALLOWED_AFTER_IDENTIFIERS = re.compile(r"^[\s0-9.+\-*/()x]+$")
_NUMERIC = re.compile(
    r"^\s*[¥￥$]?\s*[（(]?\s*(-?\d+(?:\.\d+)?)\s*[）)]?\s*([%％])?\s*"
    r"(?:元|天|次|小时|分钟|公里|km|KG|kg)?\s*$")
_FORBIDDEN = re.compile(r"[，。；、：:“”‘’\"'《》【】{}【】]")
_ARITHMETIC = re.compile(r"[+\-*/]")
_OPERATORS = str.maketrans({"×": "*", "÷": "/", "＝": "=", "－": "-", "＋": "+", "／": "/"})


def _normalize(text: str) -> str:
    return str(text or "").translate(_OPERATORS)


def _as_expression(text: str) -> str:
    return _normalize(text).replace("（", "(").replace("）", ")")


def _strip_unit(text: str) -> str:
    """去掉表达式末尾的展示单位,如「（天）」「(元/车)」;保留分组括号。"""
    value = text.strip()
    while True:
        match = _TRAILING_UNIT.search(value)
        if not match:
            return value
        inner = match.group(0).strip()[1:-1]
        if re.search(r"[0-9+\-*×÷＝=]", inner):
            return value
        value = value[:match.start()].rstrip()


def _identifiers(formula: str) -> list[str]:
    return list(dict.fromkeys(match.group(0) for match in _IDENTIFIER.finditer(formula)))


def formula_identifiers(formula: str) -> list[str]:
    """公式里引用的字段名(去重、保持出现顺序)。"""
    return _identifiers(_as_expression(formula))


def _valid_expression(formula: str) -> bool:
    """去掉字段名后只剩数字、四则运算和括号时才认。"""
    masked = _IDENTIFIER.sub("x", _as_expression(formula))
    return bool(_ALLOWED_AFTER_IDENTIFIERS.match(masked))


def parse_formula_line(line: str) -> dict | None:
    """识别一行公式;不是公式返回 None。"""
    text = str(line or "").strip().replace("＝", "=")
    if "=" not in text:
        return None
    target, formula = text.split("=", 1)
    target = _strip_unit(target.strip().strip("“”‘’\"'")).strip()
    formula = _PRECISION_CLAUSE.sub("", formula)
    formula = _strip_unit(formula.strip())
    if not target or not formula or len(target) > 24:
        return None
    if _FORBIDDEN.search(target) or _FORBIDDEN.search(formula):
        return None
    if "同理" in formula or "公式" in formula:
        return None
    if not _ARITHMETIC.search(_as_expression(formula)):
        return None
    identifiers = _identifiers(_as_expression(formula))
    if not identifiers:
        return None
    if not _valid_expression(formula):
        return None
    precision = re.search(r"保留\s*(\d+)\s*位", text)
    return {"target": target, "formula": formula,
            "precision": int(precision.group(1)) if precision else 2}


def numeric_value(raw) -> float | None:
    """把页面/接口里的展示文本转成数值;不是单个数值就返回 None。"""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "").replace("，", "")
    match = _NUMERIC.match(text)
    if not match:
        return None
    value = float(match.group(1))
    if match.group(2):
        value /= 100
    return value


def _safe_eval(expression: str) -> float:
    tree = ast.parse(expression, mode="eval")
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
               ast.Load, ast.operator, ast.unaryop)
    for node in ast.walk(tree):
        if isinstance(node, allowed):
            continue
        raise ValueError(f"unsupported formula node: {type(node).__name__}")
    return float(eval(compile(tree, "<formula>", "eval"), {"__builtins__": {}}, {}))  # noqa: S307


def evaluate_formula(formula: str, values: dict[str, float]) -> dict:
    """按字段值计算公式期望值。"""
    expression = _as_expression(formula)
    pieces: list[str] = []
    position = 0
    missing: list[str] = []
    for match in _IDENTIFIER.finditer(expression):
        pieces.append(expression[position:match.start()])
        name = match.group(0)
        value = values.get(name)
        if value is None:
            missing.append(name)
            pieces.append("0")
        else:
            pieces.append(f"({float(value)})")
        position = match.end()
    pieces.append(expression[position:])
    if missing:
        return {"ok": None, "expected": None, "missing": list(dict.fromkeys(missing)),
                "reason": "缺少字段值: " + "、".join(dict.fromkeys(missing))}
    rendered = "".join(pieces)
    try:
        expected = _safe_eval(rendered)
    except ZeroDivisionError:
        return {"ok": None, "expected": None, "missing": [],
                "reason": "公式除数为 0,无法计算"}
    except (SyntaxError, ValueError) as exc:
        return {"ok": None, "expected": None, "missing": [],
                "reason": f"公式无法求值: {exc}"}
    return {"ok": True, "expected": expected, "missing": [], "reason": ""}


def compare_numeric(actual: float, expected: float, precision: int = 2) -> bool:
    """按展示精度比较:允许半个最小显示位的舍入差。"""
    tolerance = 0.5 * (10 ** -max(0, precision)) + 1e-9
    return abs(float(actual) - float(expected)) <= tolerance
