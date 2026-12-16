from math import prod
from javalang import tree as jt
from .expression import parse_expression, type_to_string
from .loop_summary import integer, member, plain

MIN, MAX = -(2**31), 2**31 - 1
OPS = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
}
FLIP = {"==": "==", "!=": "!=", ">": "<", "<": ">", ">=": "<=", "<=": ">="}


class Outside(Exception):
    pass


def need(v):
    if not v:
        raise Outside()


def neg(x):
    return MIN if x == MIN else -x


def kval(n):
    x = integer(n)
    if x is not None:
        return x
    if isinstance(n, jt.MemberReference) and n.qualifier == "Integer" and plain(n):
        if n.member == "MIN_VALUE":
            return MIN
        if n.member == "MAX_VALUE":
            return MAX
    raise Outside()


def form(n, env):
    name = member(n)
    if name in env:
        return env[name]
    if isinstance(n, jt.BinaryOperation) and n.operator == "-" and plain(n):
        a, b = member(n.operandl), member(n.operandr)
        need(a in env and b in env and env[a] == (("input", a), "id") and env[b] == (("input", b), "id"))
        key = ("diff", *sorted((a, b)))
        return key, "id" if a <= b else "neg"
    if (
        isinstance(n, jt.MethodInvocation)
        and plain(n)
        and n.qualifier == "Math"
        and n.member == "abs"
        and len(n.arguments) == 1
    ):
        return form(n.arguments[0], env)[0], "abs"
    raise Outside()


def guard(n, env):
    need(
        isinstance(n, jt.BinaryOperation)
        and not getattr(n, "selectors", None)
        and not getattr(n, "postfix_operators", None)
    )
    prefix = getattr(n, "prefix_operators", None) or []
    need(all(v == "!" for v in prefix))
    if n.operator in ("&&", "||"):
        result = (n.operator, guard(n.operandl, env), guard(n.operandr, env))
    else:
        need(n.operator in OPS)
        try:
            x, op, k = form(n.operandl, env), n.operator, kval(n.operandr)
        except Outside:
            x, op, k = form(n.operandr, env), FLIP[n.operator], kval(n.operandl)
        result = ("cmp", x, op, k)
    return ("!", result) if len(prefix) % 2 else result


def one(n):
    if isinstance(n, jt.BlockStatement):
        need(len(n.statements) == 1)
        return n.statements[0]
    return n


def assignment(n):
    n = one(n)
    need(
        isinstance(n, jt.StatementExpression)
        and isinstance(n.expression, jt.Assignment)
        and n.expression.type == "="
    )
    name = member(n.expression.expressionl)
    need(name is not None)
    return name, n.expression.value


def declaration(n):
    need(
        isinstance(n, jt.LocalVariableDeclaration)
        and type_to_string(n.type) == "int"
        and len(n.declarators) == 1
        and not n.declarators[0].dimensions
    )
    d = n.declarators[0]
    return d.name, d.initializer


def clauses(n):
    if n[0] == "cmp":
        yield n
    else:
        for child in n[1:]:
            yield from clauses(child)


def decide(t, g):
    tests = set(clauses(t)) | set(clauses(g))
    axes = sorted({f[1][0] for f in tests})
    need(len(axes) <= 5)
    values = []
    for axis in axes:
        ks = {q[3] for q in tests if q[1][0] == axis}
        cuts = {MIN, 0, MAX} | ks | {neg(k) for k in ks}
        values.append(sorted({k + d for k in cuts for d in (-1, 0, 1) if MIN <= k + d <= MAX}))
    size = prod(map(len, values))
    need(size <= 32000)
    all_bits = (1 << size) - 1
    masks = {}
    for q in tests:
        _, (key, transform), op, k = q
        i = axes.index(key)
        stride = prod(map(len, values[:i]))
        pattern = 0
        for j, v in enumerate(values[i]):
            u = {
                "id": v,
                "neg": neg(v),
                "abs": v if v >= 0 else neg(v),
                "negabs": v if v <= 0 else neg(v),
            }[transform]
            if OPS[op](u, k):
                pattern |= ((1 << stride) - 1) << (j * stride)
        masks[q] = pattern * (all_bits // ((1 << (stride * len(values[i]))) - 1))

    def bits(n):
        if n[0] == "cmp":
            return masks[n]
        if n[0] == "!":
            return bits(n[1]) ^ all_bits
        a, b = bits(n[1]), bits(n[2])
        return (a & b) if n[0] == "&&" else (a | b)

    mask = bits(t)
    admit = mask & bits(g)
    need(mask and (not admit or mask == admit))
    return bool(admit), size


def signed_guard_return(program, spec, scenario, node_ids):
    if (
        program.return_type != "int"
        or not 1 <= len(program.parameters) <= 5
        or len(program.method.body or ()) < 4
        or not isinstance(program.method.body[-2], jt.IfStatement)
        or not isinstance(program.method.body[-1], jt.ReturnStatement)
    ):
        return None
    try:
        need(
            program.parameters == {n: v.type for n, v in spec.inputs.items()}
            and all(t == "int" for t in program.parameters.values())
        )
        need(
            not program.tree.imports
            and not program.tree.package
            and not program.class_decl.extends
            and len(program.tree.types) == 1
            and all(isinstance(n, jt.MethodDeclaration) for n in program.class_decl.body)
            and not any(p.varargs for p in program.method.parameters)
        )
        need(
            not (
                {"Integer", "Math"}
                & (
                    {program.class_name}
                    | set(program.parameters)
                    | {d.name for _, d in program.method.filter(jt.VariableDeclarator)}
                )
            )
        )
        env = {n: (("input", n), "id") for n in program.parameters}
        body = program.method.body
        need(
            len(body) >= 4
            and isinstance(body[-2], jt.IfStatement)
            and isinstance(body[-1], jt.ReturnStatement)
        )
        alarm, init = declaration(body[-3])
        need(member(body[-1].expression) == alarm)
        n, expr = assignment(body[-2].then_statement)
        need(n == alarm and body[-2].else_statement is None)
        yes, no = kval(expr), kval(init)
        t = guard(parse_expression(scenario.testing_condition), env)
        normalized = False
        for stmt in body[:-3]:
            if isinstance(stmt, jt.LocalVariableDeclaration):
                name, expr = declaration(stmt)
                need(name not in env)
                env[name] = form(expr, env)
                normalized |= env[name][1] == "abs"
            else:
                need(isinstance(stmt, jt.IfStatement) and stmt.else_statement is None)
                name, rhs = assignment(stmt.then_statement)
                need(
                    name in env
                    and isinstance(rhs, jt.MemberReference)
                    and not rhs.qualifier
                    and rhs.member == name
                    and rhs.prefix_operators == ["-"]
                    and not rhs.postfix_operators
                    and not rhs.selectors
                )
                cond = stmt.condition
                need(
                    isinstance(cond, jt.BinaryOperation)
                    and plain(cond)
                    and member(cond.operandl) == name
                    and cond.operator in ("<", ">", "<=", ">=")
                    and kval(cond.operandr) == 0
                )
                key, _ = env[name]
                env[name] = key, "abs" if cond.operator in ("<", "<=") else "negabs"
                normalized = True
        need(normalized and alarm not in env)
        checked, size = decide(t, guard(body[-2].condition, env))
        stmt = jt.ReturnStatement(expression=parse_expression(str(yes if checked else no)))
        origin = {id(n) for s in body for _, n in s if id(n) in node_ids}
        return (
            [stmt],
            {id(stmt): origin},
            {
                "kind": "signed_normalization_return",
                "result": "equivalent_on_scenario",
                "abstract_cells": size,
                "selected_arm": checked,
                "evidence": "T fixes this source arm on every signed threshold cell, including MIN_VALUE.",
            },
        )
    except (Outside, ValueError, KeyError):
        return None
