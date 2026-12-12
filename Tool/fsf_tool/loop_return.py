from javalang import tree

from .decision_tree import GuardSpace, OutsideFragment
from .expression import cast_value, parse_expression, type_to_string
from .loop_summary import integer, member, recognize


def _value(expr, env):
    n = integer(expr)
    return n if n is not None else env.get(member(expr))


def _declare(node, env):
    if not isinstance(node, tree.VariableDeclaration) or type_to_string(node.type) != "int":
        return False
    for decl in node.declarators:
        value = _value(decl.initializer, env)
        if value is None or decl.name in env or decl.dimensions:
            return False
        env[decl.name] = value
    return True


def loop_return(program, scenario, node_ids):
    body = program.method.body or []
    if (
        len(body) < 2
        or program.return_type != "int"
        or not isinstance(body[-1], tree.ReturnStatement)
        or not isinstance(body[-2], (tree.ForStatement, tree.WhileStatement))
    ):
        return None
    node = body[-2]
    loop = recognize(node)
    out = member(body[-1].expression)
    if (
        loop is None
        or not loop.effects
        or out is None
        or any(name != out for name, _, _ in loop.effects)
    ):
        return None
    env = {n: n for n, t in program.parameters.items() if t == "int"}
    if not all(_declare(stmt, env) for stmt in body[:-2]):
        return None
    if isinstance(node, tree.ForStatement) and node.control.init:
        init = node.control.init
        if isinstance(init, list):
            if len(init) != 1 or not isinstance(init[0], tree.Assignment) or init[0].type != "=":
                return None
            name, value = member(init[0].expressionl), _value(init[0].value, env)
            if name not in env or value is None:
                return None
            env[name] = value
        elif not _declare(init, env):
            return None
    start = env.get(loop.index)
    end = loop.bound if type(loop.bound) is int else env.get(loop.bound)
    base = env.get(out)
    if start is None or end is None or base is None:
        return None
    lo, hi = (start, end) if loop.ascending else (end, start)
    if any(predicates for _, _, predicates in loop.effects):
        from .tiered_return import tiered_expression

        result = tiered_expression(loop, start, end, base, scenario)
        if result is None:
            return None
        value, proof = result
        stmt = tree.ReturnStatement(expression=parse_expression(value))
        origins = {id(n) for statement in body for _, n in statement if id(n) in node_ids}
        return [stmt], {id(stmt): origins}, {"kind": "tiered_additive_loop_return", **proof}
    rate = cast_value("int", sum(amount for _, amount, _ in loop.effects))
    count = str(hi) if lo == 0 else f"({hi} - {lo})"
    delta = count if rate == 1 else f"({rate} * {count})"
    active = delta if base == 0 else f"({base} + {delta})"
    if type(lo) is int and type(hi) is int:
        d = cast_value("int", max(0, hi - lo) * rate)
        value = str(cast_value("int", base + d)) if type(base) is int else f"({base} + {d})"
    else:
        cond = f"({lo} < {hi})"
        value = f"({cond} ? {active} : {base})"
        try:
            space = GuardSpace(program.parameters)
            region, valid = space.boolean(parse_expression(scenario.testing_condition))
            guard, defined = space.boolean(parse_expression(cond))
            if region and not (region & ~(valid & defined)):
                if not (region & ~guard):
                    value = active
                elif not (region & guard):
                    value = str(base)
        except OutsideFragment:
            pass
    stmt = tree.ReturnStatement(expression=parse_expression(value))
    origins = {id(n) for statement in body for _, n in statement if id(n) in node_ids}
    return (
        [stmt],
        {id(stmt): origins},
        {
            "kind": "exact_additive_loop_return",
            "result": "equivalent_on_scenario",
            "evidence": "Strict signed unit stride, invariant bound, constant modular int accumulator increments, pure initializers; empty range has zero updates.",
            "rate": rate,
            "expression": value,
        },
    )
