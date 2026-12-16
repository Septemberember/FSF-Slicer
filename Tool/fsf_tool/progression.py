from javalang import tree

from .expression import parse_expression
from .immutable_loop import pure_syntax, necessary_conjuncts
from .loop_summary import integer, member, plain, statements, update
from .rectangular_sum import _axis, _bounds, _declaration


def _single(body):
    items = statements(body) if body else []
    return items[0] if len(items) == 1 else None


def _constant_rectangle(body):
    decl, loop, ret = body
    if not isinstance(decl, tree.VariableDeclaration) or len(decl.declarators) != 1:
        return None
    initial = integer(decl.declarators[0].initializer)
    acc = _declaration(decl, initial) if initial is not None else None
    if not acc or member(ret.expression) != acc:
        return None
    visits, names = 1, {acc}
    for _ in range(2):
        if not isinstance(loop, tree.ForStatement) or not isinstance(loop.control, tree.ForControl):
            return None
        ctl = loop.control
        idx = _declaration(ctl.init, 0)
        c = ctl.condition
        if (
            not idx
            or idx in names
            or len(ctl.update or []) != 1
            or update(ctl.update[0]) != (idx, 1)
            or not isinstance(c, tree.BinaryOperation)
            or c.operator != "<"
            or not plain(c)
            or member(c.operandl) != idx
            or integer(c.operandr) is None
        ):
            return None
        visits *= max(0, integer(c.operandr))
        names.add(idx)
        loop = _single(loop.body)
    change = update(loop.expression) if isinstance(loop, tree.StatementExpression) else None
    if not change or change[0] != acc:
        return None
    return str(((initial + visits * change[1] + 2**31) % 2**32) - 2**31)


def _rate(stmt, acc, index):
    if stmt is None:
        return 0
    node = _single(stmt)
    if isinstance(node, tree.StatementExpression) and isinstance(node.expression, tree.Assignment):
        e = node.expression
        if member(e.expressionl) == acc and member(e.value) == index:
            return {"+=": 1, "-=": -1}.get(e.type)
    return None


def _band(program, spec, scenario, name, cap, test, i, acc):
    boundary = member(test.condition.operandr)
    if member(test.condition.operandl) != i or boundary not in program.parameters:
        return None
    rates = []
    for block in (test.then_statement, test.else_statement):
        stmt = _single(block)
        delta = update(stmt.expression) if isinstance(stmt, tree.StatementExpression) else None
        if not delta or delta[0] != acc or abs(delta[1]) > 32767:
            return None
        rates.append(delta[1])
    yes, no = rates
    testing = parse_expression(scenario.testing_condition)
    terms = list(necessary_conjuncts(testing))
    at_least, at_most = False, False
    for t in terms:
        if pure_syntax(t):
            continue
        if (
            not isinstance(t, tree.BinaryOperation)
            or not plain(t)
            or member(t.operandl) != boundary
            or t.operator not in ("<", "<=", ">", ">=")
        ):
            return None
        rhs = t.operandr
        if (
            not isinstance(rhs, tree.MethodInvocation)
            or not plain(rhs)
            or rhs.qualifier != "Math"
            or rhs.member != "min"
            or len(rhs.arguments) != 2
            or member(rhs.arguments[0]) != name
            or integer(rhs.arguments[1]) != cap
        ):
            return None
        if t.operator in (">", ">="):
            at_least = True
        else:
            at_most = True
    box, _ = _bounds(program, spec, testing)
    low, high = box[name]
    left, right = box[boundary]
    if high <= 0:
        return "0"
    n = name if high <= cap else f"Math.min({name}, {cap})"
    if low < 0:
        n = f"Math.max(0, {n})"
    if right <= 0:
        return f"({no} * {n})"
    if at_least or left >= min(cap, high):
        return f"({yes} * {n})"
    if at_most and left >= 0:
        return f"({yes - no} * {boundary} + ({no}) * {n})"
    return None


def _capped(body, program, spec, scenario):
    decl, zero, loop, ret = body
    if not isinstance(decl, tree.VariableDeclaration) or len(decl.declarators) != 1:
        return None
    stop = decl.declarators[0]
    call = stop.initializer
    acc = _declaration(zero, 0)
    if (
        not acc
        or member(ret.expression) != acc
        or stop.dimensions
        or decl.type.dimensions
        or decl.type.name != "int"
        or not isinstance(call, tree.MethodInvocation)
        or not plain(call)
        or call.qualifier != "Math"
        or call.member != "min"
        or len(call.arguments) != 2
        or "Math" in program.parameters
        or program.class_name == "Math"
        or program.tree.imports
        or program.tree.package
        or len(program.tree.types) != 1
        or any(not isinstance(n, tree.MethodDeclaration) for n in program.class_decl.body)
    ):
        return None
    name, cap = member(call.arguments[0]), integer(call.arguments[1])
    axis = _axis(loop)
    if name not in program.parameters or cap is None or not 1 <= cap <= 1024 or not axis:
        return None
    i, start, bound, node = axis
    if (
        start != 1
        or bound != stop.name
        or len({acc, i, bound, name}) != 4
        or not isinstance(node, tree.IfStatement)
    ):
        return None
    cmp = node.condition
    if isinstance(cmp, tree.BinaryOperation) and plain(cmp) and cmp.operator == "<=":
        return _band(program, spec, scenario, name, cap, node, i, acc)
    if not isinstance(cmp, tree.BinaryOperation) or cmp.operator not in ("==", "!=") or not plain(cmp):
        return None
    mod = cmp.operandl
    if (
        integer(cmp.operandr) != 0
        or not isinstance(mod, tree.BinaryOperation)
        or mod.operator != "%"
        or not plain(mod)
        or member(mod.operandl) != i
    ):
        return None
    k = integer(mod.operandr)
    if k is None or not 1 <= k <= cap:
        return None
    yes, no = _rate(node.then_statement, acc, i), _rate(node.else_statement, acc, i)
    if yes is None or no is None:
        return None
    if cmp.operator == "!=":
        yes, no = no, yes
    t = parse_expression(scenario.testing_condition)
    if not pure_syntax(t):
        return None
    lo, hi = _bounds(program, spec, t)[0][name]
    if lo > hi:
        return None

    def total(n):
        q = n // k
        return no * (n * (n + 1) // 2) + (yes - no) * (k * q * (q + 1) // 2)

    lo, hi = [max(0, min(v, cap)) for v in (lo, hi)]
    if all(total(v) == total(lo) for v in range(lo, hi + 1)):
        return str(total(lo))
    low, high = _bounds(program, spec, t)[0][name]
    n = name if 0 <= low <= high <= cap else f"Math.max(0, Math.min({name}, {cap}))"
    q = f"({n} / {k})"
    if k == 2 and yes == 0 and no == 1:
        return f"(({n} + 1) / 2) * (({n} + 1) / 2)"
    multiple = f"({k} * {q} * ({q} + 1) / 2)"
    if not no:
        return multiple if yes == 1 else f"-{multiple}"
    return f"{no} * ({n} * ({n} + 1) / 2) + ({yes - no}) * {multiple}"


def progression(program, spec, scenario, node_ids):
    body = program.method.body
    if (
        len(body) not in (3, 4)
        or not isinstance(body[-1], tree.ReturnStatement)
        or not isinstance(body[-2], tree.ForStatement)
        or program.return_type != "int"
        or program.parameters != {k: v.type for k, v in spec.inputs.items()}
        or any(t != "int" for t in program.parameters.values())
    ):
        return None
    expression = _constant_rectangle(body) if len(body) == 3 else _capped(body, program, spec, scenario)
    if expression is None:
        return None
    ret = tree.ReturnStatement(expression=parse_expression(expression))
    origins = {id(x) for stmt in body for _, x in stmt if id(x) in node_ids}
    return (
        [ret],
        {id(ret): origins},
        dict(
            kind="progression",
            expression=expression,
            result="equivalent_on_scenario",
            evidence="Exact unit-stride iteration counts and additive contributions, modulo 2^32.",
        ),
    )
