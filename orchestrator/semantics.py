"""Checking what an answer *means*, not just that it looks like an answer.

Structural verifiers (schema) and textual ones (a command, a reviewer) can pass an
answer that is wrong: the shape is right, the words are plausible, the value is
not. The functions here recompute or re-derive the value from the task payload and
compare values, never spellings, so "1,000" and "1000" and "١٠٠٠" agree and
"391" and "400" do not.

Three kinds, one per task type that needs it:

``arithmetic``
    Every arithmetic expression in the payload (or an expression the acceptance
    criteria name) is recomputed. The answer must state one of those results, and
    any equation the answer itself states must be true.

``reference``
    The task carries reference facts ({"Berlin Wall fell": "1989"}). If the answer
    states a value for one of those names, the value must be the reference value;
    a different value is a historical error, not a different opinion.

``claims``
    Every number or date the answer asserts must be supported by the payload or by
    the reference facts. This is the strict kind: an answer that derives a new
    number fails it unless that number is in the payload or the facts, which is why
    it is chosen per task type and not by default.

``none``
    The task type does not need a semantic check. Recorded as such rather than
    silently passing as if something had checked it.

Pure functions, standard library only, no model calls: a semantic verifier must
cost nothing and give the same answer twice.
"""
import re
from decimal import Decimal, InvalidOperation

# A number as it appears in prose: optional sign (ASCII or the unicode minus),
# thousands separators, optional decimal part.
_NUMBER = r"[-−–]?\d[\d,]*(?:\.\d+)?"
_NUM_RE = re.compile(_NUMBER)
_OPS = {"+": "+", "-": "-", "−": "-", "–": "-", "*": "*", "x": "*", "X": "*",
        "×": "*", "·": "*", "/": "/", "÷": "/", "\\": "/"}


def to_decimal(token):
    """A number token as a Decimal, or None when it is not a number."""
    if token is None:
        return None
    t = str(token).strip().replace(",", "").replace("−", "-").replace("–", "-")
    if not t:
        return None
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def numbers_in(text):
    """Every number in a piece of text, as Decimals, in order."""
    out = []
    for m in _NUM_RE.finditer(text or ""):
        d = to_decimal(m.group(0))
        if d is not None:
            out.append(d)
    return out


def close(a, b, tolerance=1e-9):
    """Numeric agreement, not textual: 391 == 391.0 == '391'."""
    if a is None or b is None:
        return False
    diff = abs(a - b)
    scale = max(Decimal(1), abs(a), abs(b))
    return diff <= Decimal(str(tolerance)) * scale


def _tokens(text):
    """Split text into number / operator / other tokens."""
    out, i = [], 0
    for m in re.finditer(_NUMBER + r"|[A-Za-z]+|[+\-−–*xX×·/÷\\%]|\S", text or ""):
        out.append(m.group(0))
    return out


def _percent_of(tokens, i):
    """'20 % of 50' at position i -> (Decimal('10'), next_index) or (None, i)."""
    if i + 4 >= len(tokens) + 1:
        return None, i
    if tokens[i].endswith("%") or (i + 1 < len(tokens) and tokens[i + 1] == "%"):
        pct = to_decimal(tokens[i].rstrip("%"))
        j = i + 1 if tokens[i].endswith("%") else i + 2
        if pct is not None and j + 1 < len(tokens) and tokens[j].lower() == "of":
            base = to_decimal(tokens[j + 1])
            if base is not None:
                return (pct / Decimal(100)) * base, j + 2
    return None, i


def expressions_in(text):
    """Arithmetic expressions found in text, as source strings, in order.

    Handles a single binary operation and left-to-right chains of them
    (2 + 3 * 4 is read as (2 + 3) * 4, which is stated in the reason text when it
    matters), percentages of a number, and an optional trailing '= value' which is
    kept separately by equations_in().
    """
    found = []
    tokens = _tokens(text)
    i = 0
    while i < len(tokens):
        pct_value, after = _percent_of(tokens, i)
        if pct_value is not None:
            start = i
            i = after
            # a percentage of a number may continue into a chain
            value = pct_value
            src = " ".join(tokens[start:i])
            while i + 1 < len(tokens) and tokens[i] in _OPS and to_decimal(tokens[i + 1]) is not None:
                nxt = to_decimal(tokens[i + 1])
                value = _apply(value, tokens[i], nxt)
                src += " %s %s" % (tokens[i], tokens[i + 1])
                i += 2
            found.append((src, value))
            continue
        if to_decimal(tokens[i]) is not None and i + 2 < len(tokens) + 1:
            if i + 2 < len(tokens) and tokens[i + 1] in _OPS and to_decimal(tokens[i + 2]) is not None:
                value = _apply(to_decimal(tokens[i]), tokens[i + 1], to_decimal(tokens[i + 2]))
                src = "%s %s %s" % (tokens[i], tokens[i + 1], tokens[i + 2])
                j = i + 3
                while j + 1 < len(tokens) and tokens[j] in _OPS and to_decimal(tokens[j + 1]) is not None:
                    value = _apply(value, tokens[j], to_decimal(tokens[j + 1]))
                    src += " %s %s" % (tokens[j], tokens[j + 1])
                    j += 2
                if value is not None:
                    found.append((src, value))
                i = j
                continue
        i += 1
    return found


def _apply(left, op, right):
    if left is None or right is None:
        return None
    o = _OPS.get(op)
    try:
        if o == "+":
            return left + right
        if o == "-":
            return left - right
        if o == "*":
            return left * right
        if o == "/":
            return None if right == 0 else left / right
    except (ArithmeticError, InvalidOperation):
        return None
    return None


def equations_in(text):
    """'A op B = C' claims in text as (source, computed, stated)."""
    out = []
    tokens = _tokens(text)
    for idx, tok in enumerate(tokens):
        if tok != "=":
            continue
        stated = to_decimal(tokens[idx + 1]) if idx + 1 < len(tokens) else None
        if stated is None:
            continue
        left_tokens = tokens[max(0, idx - 3):idx]
        for k in range(len(left_tokens) - 2):
            a, op, b = left_tokens[k], left_tokens[k + 1], left_tokens[k + 2]
            if to_decimal(a) is not None and op in _OPS and to_decimal(b) is not None:
                computed = _apply(to_decimal(a), op, to_decimal(b))
                if computed is not None:
                    out.append(("%s %s %s" % (a, op, b), computed, stated))
    return out


def check_arithmetic(payload, answer, expression=None, tolerance=1e-9):
    """(passed, reasons) for an arithmetic task."""
    expected = []
    if expression:
        expected = [(expression, v) for _, v in expressions_in(str(expression))]
        if not expected:
            return False, ["the acceptance expression %r contains no arithmetic to check" % (expression,)]
    else:
        expected = expressions_in(str(payload or ""))
    if not expected:
        return False, ["no arithmetic in the payload to check the answer against"]

    reasons = []
    for src, computed, stated in equations_in(answer):
        if not close(computed, stated, tolerance):
            reasons.append("the answer states %s = %s, but %s = %s"
                           % (src, _fmt(stated), src, _fmt(computed)))
    if reasons:
        return False, reasons

    stated_numbers = numbers_in(answer)
    if not stated_numbers:
        return False, ["the answer states no number, so nothing about its arithmetic can be true"]
    for value, computed in expected:
        if any(close(n, computed, tolerance) for n in stated_numbers):
            return True, ["the answer's value matches %s = %s" % (value, _fmt(computed))]
    return False, ["the answer states %s, but %s = %s"
                   % (", ".join(_fmt(n) for n in stated_numbers[:4]),
                      expected[0][0], _fmt(expected[0][1]))]


def check_reference(answer, facts, window=60, tolerance=1e-9):
    """(passed, reasons) for a task with reference facts (historical or factual)."""
    if not facts:
        return False, ["no reference facts were supplied, so nothing can be checked"]
    text = str(answer or "")
    reasons = []
    checked = 0
    for name, accepted in facts.items():
        accepted_list = accepted if isinstance(accepted, (list, tuple)) else [accepted]
        accepted_nums = [n for n in (to_decimal(a) for a in accepted_list) if n is not None]
        for m in re.finditer(re.escape(str(name)), text, re.IGNORECASE):
            near = text[max(0, m.start() - window):m.end() + window]
            stated = [n for n in numbers_in(near) if n not in accepted_nums]
            # the fact's own numbers are not claims against it
            stated = [n for n in stated if not any(close(n, a, tolerance) for a in accepted_nums)]
            if stated and accepted_nums:
                checked += 1
                reasons.append("the answer gives %s for %r, the reference says %s"
                               % (_fmt(stated[0]), name, ", ".join(_fmt(a) for a in accepted_nums)))
    if reasons:
        return False, reasons
    if checked:
        return True, ["%d reference fact(s) checked" % checked]
    return True, ["no reference fact was contradicted by the answer"]


def check_claims(answer, payload, facts=None, tolerance=1e-9):
    """(passed, reasons): every number the answer asserts must be supported."""
    supported = numbers_in(str(payload or ""))
    for accepted in (facts or {}).values():
        for a in (accepted if isinstance(accepted, (list, tuple)) else [accepted]):
            d = to_decimal(a)
            if d is not None:
                supported.append(d)
    asserted = numbers_in(answer)
    if not asserted:
        return True, ["the answer asserts no number"]
    unsupported = [n for n in asserted if not any(close(n, s, tolerance) for s in supported)]
    if unsupported:
        return False, ["the answer asserts %s, which the payload and the reference facts do not support"
                       % ", ".join(_fmt(n) for n in unsupported[:4])]
    return True, ["every number the answer asserts is supported by the payload or the facts"]


def _fmt(d):
    """A Decimal as the shortest exact-looking text: 391 not 391.00."""
    if d is None:
        return "?"
    d = d.normalize()
    if d == d.to_integral_value():
        return str(d.quantize(Decimal(1)))
    return format(d, "f").rstrip("0").rstrip(".")


KINDS = ("arithmetic", "reference", "claims", "none")
