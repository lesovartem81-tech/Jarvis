"""Локальный калькулятор: «сколько будет 25 умножить на 4», «20 процентов от 350»,
«корень из 144», «2 в степени 10» — считается прямо в правилах, без обращения к ИИ.

Безопасно: выражение сначала переводится в цифры и символы операций, затем
вычисляется через ast (разрешены только числа, +-*/%** и sqrt), а не через eval —
произвольный код выполнить нельзя.
"""
from __future__ import annotations

import ast
import math
import re
from typing import Optional

from .nlp import _NUMWORDS

_STRIP_PREFIX = re.compile(
    r"^(сколько будет|сколько получится|чему равно|посчитай|вычисли|реши пример|"
    r"реши|посчитать|calculate)\s*", re.I)

# порядок важен: более длинные / составные фразы — раньше коротких
_OP_PHRASES = [
    (r"в\s+степени", "**"),
    (r"умножить\s+на", "*"),
    (r"разделить\s+на", "/"),
    (r"умножить", "*"),
    (r"разделить", "/"),
    (r"плюс", "+"),
    (r"минус", "-"),
    (r"степень", "**"),
]

_PERCENT_OF = re.compile(r"(-?\d+(?:[.,]\d+)?)\s*(?:процент\w*|%)\s+от\s+(-?\d+(?:[.,]\d+)?)")
_ROOT_OF = re.compile(r"корень\s+из\s+(-?\d+(?:[.,]\d+)?)")
_SQRT_WORD = re.compile(r"квадратный\s+корень\s+из\s+(-?\d+(?:[.,]\d+)?)")

_ALLOWED_CHARS = re.compile(r"^[0-9\s\.\,\+\-\*/%\(\)\^]+$")


def _words_to_digits(text: str) -> str:
    """Заменяет русские числительные (в пределах 0–999) на цифры, не трогая остальное."""
    tokens = re.split(r"(\s+)", text)         # сохраняем пробелы, чтобы потом склеить обратно
    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        if low in _NUMWORDS:
            total = 0
            j = i
            while j < len(tokens):
                cand = tokens[j].lower()
                if cand in _NUMWORDS:
                    total += _NUMWORDS[cand]
                    j += 1
                    if j < len(tokens) and tokens[j].isspace():
                        j += 1
                    continue
                break
            out.append(str(total))
            i = j
            continue
        out.append(tok)
        i += 1
    return "".join(out)


class _SafeEval(ast.NodeVisitor):
    """Считает только числа, +-*/%**, унарный минус и sqrt(...) — больше ничего."""

    def visit(self, node):                                    # noqa: D102
        if isinstance(node, ast.Expression):
            return self.visit(node.body)
        if isinstance(node, ast.BinOp):
            left, right = self.visit(node.left), self.visit(node.right)
            ops = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
                  ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
                  ast.Mod: lambda a, b: a % b, ast.Pow: lambda a, b: a ** b}
            for t, fn in ops.items():
                if isinstance(node.op, t):
                    return fn(left, right)
            raise ValueError("unsupported operator")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = self.visit(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt" \
                and len(node.args) == 1 and not node.keywords:
            return math.sqrt(self.visit(node.args[0]))
        raise ValueError("unsupported expression")


def _safe_eval(expr: str) -> float:
    tree = ast.parse(expr, mode="eval")
    return _SafeEval().visit(tree)


def calculate(text: str) -> Optional[float]:
    """Возвращает результат, если text похож на арифметику, иначе None (не наше)."""
    t = _STRIP_PREFIX.sub("", text.strip().lower()).strip(" ?.!")
    if not t:
        return None
    t = t.replace(",", ".")

    m = _SQRT_WORD.search(t) or _ROOT_OF.search(t)
    if m and len(t) < len(m.group(0)) + 6:                     # почти вся фраза — «корень из N»
        try:
            return math.sqrt(float(m.group(1)))
        except ValueError:
            return None

    m = _PERCENT_OF.search(_words_to_digits(t))
    if m:
        try:
            pct, base = float(m.group(1)), float(m.group(2))
            return base * pct / 100
        except ValueError:
            return None

    expr = _words_to_digits(t)
    for pattern, sym in _OP_PHRASES:
        expr = re.sub(pattern, f" {sym} ", expr)
    expr = expr.replace("^", "**").replace("x", "*").replace("×", "*").replace("÷", "/")
    expr = re.sub(r"\s+", " ", expr).strip()

    if not expr or not _ALLOWED_CHARS.match(expr):
        return None
    if not re.search(r"[+\-*/%]", expr) or not re.search(r"\d", expr):
        return None                                            # голое число — не запрос на счёт
    try:
        result = _safe_eval(expr)
    except (ValueError, SyntaxError, ZeroDivisionError, TypeError, OverflowError):
        return None
    if isinstance(result, complex) or result != result:        # noqa: PLR0124 (NaN)
        return None
    return float(result)


def format_result(x: float) -> str:
    if x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return f"{x:.6f}".rstrip("0").rstrip(".")
