from javalang import tree

from .expression import effective_bounds, parse_expression
from .interval_pruning import IntervalDispatch
from .loop_summary import integer, member, plain, statements, update


def _bounds(program, spec, testing):
    dispatch = IntervalDispatch(program, spec, set())
    box = {k: effective_bounds(v, spec.config) for k, v in spec.inputs.items()}
    todo = [testing]
    while todo:
        term = todo.pop()
        if isinstance(term, tree.BinaryOperation) and term.operator == "&&" and plain(term):
            todo.extend([term.operandl, term.operandr])
        elif (rule := dispatch.comparison(term)) is not None:
            n, op, v = rule
            box[n] = dispatch.restrict(box[n], op, v)
    return box, dispatch


def _excludes_guard(expr, box, dispatch):
    if not isinstance(expr, tree.BinaryOperation) or not plain(expr):
        return False
    if expr.operator == "||":
        return all(_excludes_guard(t, box, dispatch) for t in (expr.operandl, expr.operandr))
    cmp = dispatch.comparison(expr)
    if not cmp:
        return False
    key, op, val = cmp
    lo, hi = dispatch.restrict(box[key], op, val)
    return hi < lo


def _declaration(s, initial):
    if (
        isinstance(s, tree.VariableDeclaration)
        and s.type.name == "int"
        and not s.type.dimensions
        and len(s.declarators) == 1
    ):
        d = s.declarators[0]
        if not d.dimensions and integer(d.initializer) == initial:
            return d.name


def _axis(s, multiple=False):
    if not isinstance(s, tree.ForStatement) or not isinstance(s.control, tree.ForControl):
        return None
    ctrl = s.control
    cond = ctrl.condition
    if (
        not isinstance(cond, tree.BinaryOperation)
        or not plain(cond)
        or cond.operator not in ("<", "<=")
        or len(ctrl.update or []) != 1
        or not member(cond.operandr)
    ):
        return None
    start = int(cond.operator == "<=")
    index = _declaration(ctrl.init, start)
    if not index or update(ctrl.update[0]) != (index, 1) or member(cond.operandl) != index:
        return None
    body = statements(s.body)
    if body and (multiple or len(body) == 1):
        return index, start, member(cond.operandr), body if multiple else body[0]


def _weight(node, acc, i, j):
    if not isinstance(node, tree.StatementExpression):
        return None
    x = node.expression
    if update(x) == (acc, 1):
        return "unit"
    if not isinstance(x, tree.Assignment) or member(x.expressionl) != acc or x.type != "+=":
        return None
    expr = x.value
    if member(expr) == i:
        return "row"
    if member(expr) == j:
        return "column"
    if (
        isinstance(expr, tree.BinaryOperation)
        and plain(expr)
        and member(expr.operandl) == i
        and member(expr.operandr) == j
        and expr.operator in ("+", "-", "*")
    ):
        return expr.operator


def rectangular_sum(program, spec, scenario, node_ids, *, retain_rows=False):
    body = program.method.body
    if (
        len(body) not in (3, 4)
        or not isinstance(body[-2], tree.ForStatement)
        or not isinstance(body[-1], tree.ReturnStatement)
        or program.return_type != "int"
        or program.parameters != {n: v.type for n, v in spec.inputs.items()}
        or set(program.parameters.values()) != {"int"}
    ):
        return None
    acc = _declaration(body[-3], 0)
    if not acc or member(body[-1].expression) != acc:
        return None
    outer = _axis(body[-2])
    if not outer:
        return None
    i, a, n, nested = outer
    inner = _axis(nested, multiple=True)
    if not inner:
        return None
    j, b, m, step = inner
    if len({i, j, acc}) != 3 or {i, j, acc} & set(program.parameters):
        return None
    triangular = m == i
    if (
        n not in program.parameters
        or (not triangular and m not in program.parameters)
        or (triangular and not (a == b == 1))
    ):
        return None
    weight = _weight(step[0], acc, i, j) if len(step) == 1 else None
    if not weight and (
        triangular or not isinstance(step[0], (tree.IfStatement, tree.VariableDeclaration))
    ):
        return None
    from .immutable_loop import pure_syntax

    testing = parse_expression(scenario.testing_condition)
    if not pure_syntax(testing):
        return None
    box, dispatch = _bounds(program, spec, testing)
    if any(not 0 <= lo <= hi <= 32 for lo, hi in box.values()):
        return None
    if len(body) == 4:
        guard = body[0]
        if (
            not isinstance(guard, tree.IfStatement)
            or guard.else_statement is not None
            or not _excludes_guard(guard.condition, box, dispatch)
        ):
            return None
    if triangular:
        forms = {
            "unit": f"{n} * ({n} + 1) / 2",
            "row": f"{n} * ({n} + 1) * (2 * {n} + 1) / 6",
            "column": f"{n} * ({n} + 1) * ({n} + 2) / 6",
            "-": f"{n} * ({n} + 1) * ({n} - 1) / 6",
        }
    else:
        rr = f"({n} {'+' if a else '-'} 1)"
        cc = f"({m} {'+' if b else '-'} 1)"
        forms = {
            "unit": f"{n} * {m}",
            "row": f"{n} * {m} * {rr} / 2",
            "column": f"{n} * {m} * {cc} / 2",
            "+": f"{n} * {m} * ({rr} + {cc}) / 2",
            "-": f"{n} * {m} * ({rr} - {cc}) / 2",
            "*": f"({n} * {rr} / 2) * ({m} * {cc} / 2)",
        }
    if weight is None:
        from .grid_weights import filtered_sum

        value = filtered_sum(step, acc, (i, a, n), (j, b, m), testing, box)
        if value is None:
            return None
        weight = "filtered"
    elif weight in forms:
        value = forms[weight]
    else:
        return None
    from .grid_weights import zero_factor
    from .immutable_loop import necessary_conjuncts

    extents = {n} if triangular else {n, m}
    if any(zero_factor(t, extents) for t in necessary_conjuncts(testing)):
        value = "0"
    if retain_rows and weight == "filtered" and value != "0":
        from .row_sums import specialize_rows

        partial = specialize_rows(body, acc, (i, a, n), (j, b, m), step, testing, box, node_ids)
        if partial is not None:
            return partial
    result = tree.ReturnStatement(expression=parse_expression(value))
    origins = {id(x) for stmt in body[-3:] for _, x in stmt if id(x) in node_ids}
    return (
        [result],
        {id(result): origins},
        dict(
            kind="exact_grid_sum",
            weight=weight,
            shape="triangle" if triangular else "rectangle",
            bounds=box,
            expression=value,
            result="equivalent_on_scenario",
            evidence="Unit stride over extents in [0,32]. Finite sums of pure int cell updates, with additive weights interpreted modulo 2^32.",
        ),
    )
