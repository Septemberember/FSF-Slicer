from math import isqrt
from operator import eq, ne, lt, le, gt, ge
import re
from time import perf_counter_ns

import javalang.tree as jt
import z3

from .expression import effective_bounds, parse_expression, z3_text
from .models import Judgment, PathRecord, ScenarioResult

_COMPARE = {"==": eq, "!=": ne, "<": lt, "<=": le, ">": gt, ">=": ge}


class _Outside(Exception):
    pass


def _require(value):
    if not value:
        raise _Outside


def _expr(n):
    _require(not getattr(n, "selectors", None) and not getattr(n, "postfix_operators", None))
    prefixes = getattr(n, "prefix_operators", None) or []
    if isinstance(n, jt.BinaryOperation):
        op = (n.operator, _expr(n.operandl), _expr(n.operandr))
        if prefixes == ["!"]:
            return ("!", op)
        _require(not prefixes)
        return op
    if isinstance(n, jt.Literal):
        if n.value in ("1L", "1l") and not prefixes:
            return ("long", 1)
        _require(re.fullmatch("0|[1-9][0-9]{0,9}", n.value) and int(n.value) < 2**31)
        _require(prefixes in ([], ["-"]))
        return -int(n.value) if prefixes else int(n.value)
    _require(not prefixes)
    if isinstance(n, jt.MemberReference) and not n.qualifier:
        return n.member
    if isinstance(n, jt.Cast) and n.type.name == "long" and not n.type.dimensions:
        return ("long", _expr(n.expression))
    raise _Outside


def _statements(n):
    if isinstance(n, jt.BlockStatement):
        return n.statements
    return [n]


def _declarations(nodes):
    out = []
    for node in nodes:
        _require(
            isinstance(node, jt.LocalVariableDeclaration)
            and node.type.name == "int"
            and not node.type.dimensions
        )
        for var in node.declarators:
            _require(not var.dimensions)
            out.append((var.name, _expr(var.initializer)))
    return out


def _assignments(n):
    result = []
    for stmt in _statements(n):
        _require(isinstance(stmt, jt.StatementExpression))
        a = stmt.expression
        _require(isinstance(a, jt.Assignment) and a.type == "=")
        result.append((_expr(a.expressionl), _expr(a.value)))
    return result


def _returned(n):
    nodes = _statements(n)
    _require(len(nodes) == 1 and isinstance(nodes[0], jt.ReturnStatement))
    return _expr(nodes[0].expression)


def _search(body, x):
    head = body[:-2]
    guard = None
    if isinstance(head[0], jt.IfStatement):
        check = head[0]
        _require(check.else_statement is None and _expr(check.condition) == ("<", x, 0))
        guard = _returned(check.then_statement)
        _require(type(guard) is int)
        head = head[1:]
    decl = _declarations(head)
    _require(len(decl) in (2, 3))
    (left, start), (right, end) = decl[:2]
    _require(type(start) is int and start >= 0 and end == x)
    loop = body[-2]
    _require(_expr(loop.condition) == ("<=", left, right))
    inner = _statements(loop.body)
    _require(len(inner) == 2 and isinstance(inner[1], jt.IfStatement))
    locals_ = _declarations(inner[:1])
    _require(len(locals_) == 1)
    mid, expr = locals_[0]
    _require(len({x, mid, *[v for v, _ in decl]}) == len(decl) + 2)
    _require(
        isinstance(expr, tuple) and len(expr) == 3 and isinstance(expr[2], tuple) and len(expr[2]) == 3
    )
    divisor = expr[2][2]
    _require(
        type(divisor) is int and divisor >= 1 and expr == ("+", left, ("/", ("-", right, left), divisor))
    )
    square = ("*", ("long", mid), mid)
    branch = inner[1]
    early = len(decl) == 2
    fallback = None
    if early:
        _require(_returned(body[-1]) == right)
        _require(
            _expr(branch.condition) == ("==", square, x) and _returned(branch.then_statement) == mid
        )
        other = _statements(branch.else_statement)
        _require(len(other) == 1 and isinstance(other[0], jt.IfStatement))
        branch = other[0]
        prefix = []
    else:
        answer, fallback = decl[2]
        _require(type(fallback) is int and _returned(body[-1]) == answer)
        prefix = [(answer, mid)]
    condition = _expr(branch.condition)
    _require(condition in (("<", square, x), ("<=", square, x)))
    strict = condition[0] == "<"
    _require(_assignments(branch.then_statement) == prefix + [(left, ("+", mid, 1))])
    _require(_assignments(branch.else_statement) == [(right, ("-", mid, 1))])

    def execute(v, limit):
        if guard is not None and v < 0:
            return guard, 0
        a, b, result, steps = start, v, fallback, 0
        while a <= b:
            steps += 1
            _require(steps <= limit)
            m = a + (b - a) // divisor
            s = m * m
            if early and s == v:
                return m, steps
            if s < v or (not strict and s == v):
                result = m
                a = m + 1
            else:
                b = m - 1
        return (b if early else result), steps

    return execute


def _predicate(node, x):
    _require(isinstance(node, tuple))
    if node[0] == "!":
        inner = _predicate(node[1], x)
        return lambda v: not inner(v)
    _require(len(node) == 3)
    op, a, b = node
    if op in ("&&", "||"):
        left, right = _predicate(a, x), _predicate(b, x)
        if op == "&&":
            return lambda v: left(v) and right(v)
        return lambda v: left(v) or right(v)
    _require(op in _COMPARE and a == x and type(b) is int)
    return lambda v: _COMPARE[op](v, b)


def _image(node, x, y):
    _require(isinstance(node, tuple) and len(node) == 3 and node[0] == "&&")
    lhs, upper = node[1:]
    _require(isinstance(lhs, tuple) and len(lhs) == 3 and lhs[0] == "&&")
    first, lower = lhs[1:]
    _require(isinstance(first, tuple) and len(first) == 3 and first[:2] == (">=", y))
    minimum = first[2]
    _require(type(minimum) is int and minimum >= 0)
    square = ("*", ("long", y), y)
    successor = ("+", y, ("long", 1))
    next_square = ("*", successor, successor)
    _require(lower in (("<", square, x), ("<=", square, x)))
    _require(
        upper
        in (
            (">", next_square, x),
            (">=", next_square, x),
            ("<", x, next_square),
            ("<=", x, next_square),
        )
    )
    strict = lower[0] == "<"
    inclusive = upper[0] in (">=", "<=")

    def image(v):
        floor = max(minimum, isqrt(max(0, v - inclusive)))
        ceiling = isqrt(v - strict) if v >= strict else -1
        return floor, ceiling

    return image


def verify_isqrt(verifier, scenario, started):
    body = verifier.program.method.body
    constant = (
        body
        and len(body) == 1
        and isinstance(body[0], jt.ReturnStatement)
        and isinstance(body[0].expression, jt.Literal)
    )
    if not constant and (not body or len(body) < 3 or not isinstance(body[-2], jt.WhileStatement)):
        return None
    try:
        spec = verifier.spec
        _require(len(spec.inputs) == len(spec.outputs) == 1)
        x, inp = next(iter(spec.inputs.items()))
        y, out = next(iter(spec.outputs.items()))
        _require(inp.type == out.type == verifier.program.return_type == "int")
        _require(
            verifier.program.parameters == {x: "int"}
            and not verifier.program.method.parameters[0].varargs
        )
        _require(out.source == "return" or (out.source is None and y == "return_value"))
        low, high = effective_bounds(inp, spec.config)
        _require(0 <= high - low < 4096 and high < 2**31 - 1)
        if constant:
            literal = _returned(body[0])
            _require(type(literal) is int)

            def run(v, limit):
                return literal, 0
        else:
            run = _search(body, x)
        admit = _predicate(_expr(parse_expression(scenario.testing_condition)), x)
        image = _image(_expr(parse_expression(scenario.defining_condition)), x, y)
        values = [v for v in range(low, high + 1) if admit(v)]
        _require(values)
        begin = perf_counter_ns()
        observations = [(v, *run(v, min(256, spec.config.max_loop_iterations))) for v in values]
        end = perf_counter_ns()
        reached, wanted = set(), set()
        bad = None
        regions = []
        for v, result, steps in observations:
            lo, hi = image(v)
            if out.minimum is not None:
                lo = max(lo, out.minimum)
            if out.maximum is not None:
                hi = min(hi, out.maximum)
            if not lo <= result <= hi and bad is None:
                bad = {x: v}
            wanted.update(range(lo, hi + 1))
            reached.add(result)
            if regions and regions[-1][1] == v - 1 and regions[-1][2] == result:
                regions[-1][1] = v
            else:
                regions.append([v, v, result, steps])
        _require(len(regions) <= spec.config.max_paths)
    except _Outside:
        return None
    paths = []
    symbol = verifier.input_symbols[x]
    for i, (lo, hi, result, steps) in enumerate(regions, 1):
        condition = symbol == lo if lo == hi else z3.And(symbol >= lo, symbol <= hi)
        val = z3.BitVecVal(result, 32)
        paths.append(
            PathRecord(
                i,
                {x: lo},
                condition,
                z3_text(condition),
                {y: val},
                {y: z3_text(val)},
                [f"EXACT_ISQRT_REGION: {x} in [{lo}, {hi}], witness {lo}"],
                steps,
            )
        )
    missing = wanted - reached
    sound = (
        Judgment("unsound", "The observed return violates D or its declared bounds.", bad)
        if bad
        else Judgment(
            "sound",
            f"Checked D and output bounds for all {len(values)} admitted integer inputs.",
        )
    )
    complete = (
        Judgment(
            "incomplete",
            "The complete search image omits a specified output.",
            {y: min(missing)},
        )
        if missing
        else Judgment(
            "complete",
            f"All {len(wanted)} permitted values occur in the observed return image.",
        )
    )
    elapsed = perf_counter_ns() - started
    return ScenarioResult(
        scenario.id,
        sound,
        complete,
        "complete",
        paths,
        [
            "EXACT_ISQRT_REGION: contiguous equal-return summaries from exhaustive execution. Iteration counts refer to the first input of each region."
        ],
        elapsed / 1e6,
        0,
        {
            "dynamic_execution": (end - begin) / 1e6,
            "path_derivation": (elapsed - (end - begin)) / 1e6,
            "smt_solving": 0.0,
        },
    )
