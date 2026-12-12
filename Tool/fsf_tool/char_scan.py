from javalang import tree
from .expression import ExpressionEngine, parse_expression, effective_bounds
from .interval_pruning import integer_literal
from .loop_summary import member, update, statements, plain
from .errors import FSFToolError


def binary(expr, op):
    return isinstance(expr, tree.BinaryOperation) and expr.operator in op and plain(expr)


def cuts(expr, param, out):
    if not isinstance(expr, tree.BinaryOperation) or any(
        op != "!" for op in (getattr(expr, "prefix_operators", None) or [])
    ):
        return False
    if getattr(expr, "postfix_operators", None) or getattr(expr, "selectors", None):
        return False
    if expr.operator in ("&&", "||"):
        return all(cuts(x, param, out) for x in (expr.operandl, expr.operandr))
    if expr.operator not in ("<=", ">=", "==", "!=", "<", ">") or member(expr.operandl) != param:
        return False
    v = integer_literal(expr.operandr)
    if v is None:
        return False
    out.add(v)
    return True


def scan(program, spec, scenario, ids):
    b = program.method.body
    if (
        program.return_type != "char"
        or len(b) != 3
        or len(spec.inputs) != 1
        or not isinstance(b[1], tree.WhileStatement)
        or not isinstance(b[2], tree.ReturnStatement)
        or not isinstance(b[0], tree.LocalVariableDeclaration)
        or len(b[0].declarators) != 1
        or b[0].type.name != "char"
        or b[0].type.dimensions
    ):
        return None
    name, var = next(iter(spec.inputs.items()))
    d = b[0].declarators[0]
    k = d.name
    if (
        var.type != "char"
        or program.parameters != {name: "char"}
        or k == name
        or d.dimensions
        or member(b[2].expression) != k
    ):
        return None
    cond = b[1].condition
    if not binary(cond, ("&&",)):
        return None
    test, goal = cond.operandl, cond.operandr
    if (
        not binary(test, (">=", "<="))
        or member(test.operandl) != k
        or not binary(goal, ("!=",))
        or member(goal.operandl) != k
    ):
        return None
    ascending = test.operator == "<="
    start = integer_literal(d.initializer)
    end = integer_literal(test.operandr)
    if start is None or end is None:
        return None
    lo, hi = (start, end) if ascending else (end, start)
    target = goal.operandr
    if (
        not 0 <= lo <= hi <= 65535
        or not binary(target, ("+",))
        or not binary(target.operandl, ("-",))
        or member(target.operandl.operandl) != name
    ):
        return None
    x = integer_literal(target.operandl.operandr)
    y = integer_literal(target.operandr)
    if x is None or y is None or not (0 <= x <= 65535 and 0 <= y <= 65535):
        return None
    body = statements(b[1].body)
    if (
        len(body) != 2
        or not isinstance(body[0], tree.IfStatement)
        or body[0].else_statement is not None
        or not isinstance(body[1], tree.StatementExpression)
        or update(body[1].expression) != (k, 1 if ascending else -1)
    ):
        return None
    fail = statements(body[0].then_statement)
    if len(fail) != 1 or not isinstance(fail[0], tree.ReturnStatement):
        return None
    fallback = integer_literal(fail[0].expression)
    if fallback is None or not 0 <= fallback <= 65535:
        return None
    testing = parse_expression(scenario.testing_condition)
    reject = body[0].condition
    low, high = effective_bounds(var, spec.config)
    offset = y - x
    edges = {low, high, lo - offset, hi - offset, start - offset}
    if not cuts(testing, name, edges) or not cuts(reject, name, edges):
        return None
    evaluator = ExpressionEngine({name: "char"})
    modes = set()
    try:
        for p in {v + step for v in edges for step in (-1, 0, 1) if low <= v + step <= high}:
            if not evaluator.evaluate(testing, {name: p}):
                continue
            if p + offset == start:
                modes.add("hit")
            elif evaluator.evaluate(reject, {name: p}):
                modes.add("reject")
            elif lo <= p + offset <= hi:
                modes.add("hit")
            else:
                return None
    except (ArithmeticError, ValueError, FSFToolError):
        return None
    if len(modes) != 1:
        return None
    mode = modes.pop()
    expr = str(fallback) if mode == "reject" else f"(char)({name} + ({offset}))"
    ret = tree.ReturnStatement(expression=parse_expression(expr))
    orig = {id(z) for node in b for _, z in node if id(z) in ids}
    return (
        [ret],
        {id(ret): orig},
        dict(
            kind="exact_char_scan",
            offset=offset,
            cuts=sorted(edges),
            scan_limits=[lo, hi],
            mode=mode,
            expression=expr,
            result="equivalent_on_scenario",
        ),
    )
